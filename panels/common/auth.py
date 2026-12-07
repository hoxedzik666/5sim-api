"""Panel authentication and authorisation (INFRA_V2_CONTRACTS section 7).

- Passwords: Werkzeug scrypt hashes; unknown accounts cost the same as known ones.
- TOTP: 30 s steps, +-1 step window; a time step is accepted at most once per user, for login and
  step-up alike (`mark_step` is a compare-and-set on `users.totp_last_step`).
- Roles: owner > operator > viewer; `require(role)` guards every page.
- Step-up: a fresh TOTP within the last 5 minutes, consumed by exactly one dangerous action
  (`consume_stepup`). Either the code is typed into the action's own form (`stepup_code`), or it was
  typed on /stepup, which stores an unconsumed grant row (expires after 5 minutes) whose id is kept
  in the session; the first action that uses it marks it consumed (compare-and-set), so neither a
  replayed cookie nor a replayed code can authorise a second action.
"""

from __future__ import annotations

import hmac
import re
import time
from collections.abc import Callable
from datetime import timedelta
from functools import wraps
from typing import Any

import pyotp
import qrcode
import sqlalchemy as sa
from flask import abort, redirect, request, session, url_for
from flask_login import current_user
from markupsafe import Markup
from werkzeug.security import check_password_hash, generate_password_hash

from panels.common import runtime
from panels.common.extensions import db, login_manager
from panels.common.models import ROLE_RANK, ROLES, utcnow

TOTP_STEP = 30
_now = time.time  # replaced in tests to pin the TOTP time step
STEPUP_MAX_AGE_S = 300
PASSWORD_METHOD = "scrypt"
_DUMMY_HASH = generate_password_hash("not-a-real-password-placeholder", method=PASSWORD_METHOD)

__all__ = [
    "ROLES",
    "STEPUP_MAX_AGE_S",
    "consume_stepup",
    "grant_stepup",
    "hash_password",
    "mark_step",
    "password_problem",
    "require",
    "totp_match_step",
    "totp_qr_svg",
    "verify_password",
]


# ── passwords ────────────────────────────────────────────────────────────────────────────────────
def hash_password(password: str) -> str:
    return generate_password_hash(password, method=PASSWORD_METHOD)


def verify_password(user: Any, password: str) -> bool:
    if user is None:
        check_password_hash(_DUMMY_HASH, password)  # same cost for unknown accounts
        return False
    return check_password_hash(user.password_hash, password)


def password_problem(password: str) -> str | None:
    """i18n key of the first problem, or None."""
    if len(password) < 12:
        return "auth.password.too_short"
    if len(password) > 256:
        return "auth.password.too_long"
    if len(set(password)) < 5:
        return "auth.password.too_simple"
    return None


# ── TOTP ─────────────────────────────────────────────────────────────────────────────────────────
def new_totp_secret() -> str:
    return pyotp.random_base32()


def totp_match_step(secret: str, code: str, now: float | None = None) -> int | None:
    """The matching time step for a 6-digit code (window +-1 step), or None."""
    code = (code or "").replace(" ", "")
    if not re.fullmatch(r"\d{6}", code):
        return None
    totp = pyotp.TOTP(secret, interval=TOTP_STEP)
    now_step = int(_now() if now is None else now) // TOTP_STEP
    for step in (now_step - 1, now_step, now_step + 1):
        if hmac.compare_digest(totp.at(step * TOTP_STEP), code):
            return step
    return None


def totp_qr_svg(secret: str, account: str, issuer: str) -> Markup:
    """Inline SVG of the provisioning QR code, built from the module matrix only.

    The markup contains numbers and fixed tags, nothing taken from user input, so it is safe to
    render without escaping and satisfies the CSP (no style attributes, no data: URLs).
    """
    uri = pyotp.TOTP(secret, interval=TOTP_STEP).provisioning_uri(name=account, issuer_name=issuer)
    qr = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(uri)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    size = len(matrix)
    parts = []
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            if dark:
                parts.append(f"M{x} {y}h1v1h-1z")
    svg = (
        f'<svg class="qr" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
        f'role="img" aria-label="QR" shape-rendering="crispEdges">'
        f'<rect class="qr-bg" width="{size}" height="{size}"/>'
        f'<path class="qr-fg" d="{"".join(parts)}"/></svg>'
    )
    return Markup(svg)  # noqa: S704 - built from integers only (see docstring)  # nosec B704


def group_key(secret: str) -> str:
    return " ".join(secret[i:i + 4] for i in range(0, len(secret), 4))


def mark_step(user_id: int, step: int) -> bool:
    """Accept TOTP `step` once per user (compare-and-set). Caller commits."""
    User = runtime.User()
    result = db.session.execute(
        sa.update(User)
        .where(User.id == user_id)
        .where(sa.or_(User.totp_last_step.is_(None), User.totp_last_step < step))
        .values(totp_last_step=step)
    )
    return getattr(result, "rowcount", 0) == 1


# ── session loading and role guard ──────────────────────────────────────────────────────────────
@login_manager.user_loader
def _load_user(user_id: str) -> Any:
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return None
    user = db.session.get(runtime.User(), uid)
    if user is None or not user.is_active or not user.mfa_enrolled:
        return None
    if session.get("sv") != user.session_version:
        return None
    return user


@login_manager.unauthorized_handler
def _unauthorized() -> Any:
    return redirect(url_for("auth.login"))


def has_role(minimum: str) -> bool:
    return bool(getattr(current_user, "is_authenticated", False)) and current_user.has_role(minimum)


def require(minimum: str = "viewer") -> Callable:
    """Page guard: signed in (password + TOTP, by construction of the login) and at least `minimum`."""
    if minimum not in ROLE_RANK:
        raise ValueError(f"unknown role {minimum!r}")

    def deco(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if not current_user.is_authenticated:
                return login_manager.unauthorized()
            if current_user.must_change_password and request.endpoint not in {"auth.account", "auth.logout"}:
                return redirect(url_for("auth.account"))
            if not current_user.has_role(minimum):
                abort(403)
            return fn(*args, **kwargs)

        wrapper.required_role = minimum  # type: ignore[attr-defined]  # read by the RBAC route test
        return wrapper

    return deco


# ── step-up ──────────────────────────────────────────────────────────────────────────────────────
def _user_secret(user: Any) -> str | None:
    from panels.common import crypto

    try:
        return crypto.decrypt(user.totp_secret_enc or "")
    except crypto.InvalidToken:
        return None


def verify_fresh_totp(user: Any, code: str) -> int | None:
    """Verify `code` for `user` and consume its time step. Returns the step or None. Caller commits."""
    secret = _user_secret(user)
    if not secret:
        return None
    step = totp_match_step(secret, code)
    if step is None or not mark_step(user.id, step):
        return None
    return step


def grant_stepup(user: Any, code: str) -> bool:
    """/stepup page: on a fresh code, store an unconsumed grant valid for STEPUP_MAX_AGE_S."""
    step = verify_fresh_totp(user, code)
    if step is None:
        db.session.rollback()
        return False
    Grant = runtime.models().StepUpGrant
    grant = Grant(user_id=user.id, totp_step=step, expires_at=utcnow() + timedelta(seconds=STEPUP_MAX_AGE_S))
    db.session.add(grant)
    db.session.flush()
    session["stepup_grant"] = int(grant.id)
    db.session.commit()
    return True


def stepup_window_open() -> bool:
    gid = session.get("stepup_grant")
    if not isinstance(gid, int) or not getattr(current_user, "is_authenticated", False):
        return False
    Grant = runtime.models().StepUpGrant
    row = db.session.get(Grant, gid)
    return bool(row and row.user_id == current_user.id and row.consumed_at is None and row.expires_at > utcnow())


def consume_stepup(purpose: str, code: str | None = None) -> bool:
    """Authorise one dangerous action. Caller commits together with the action.

    `code` (the form's `stepup_code`) is checked first; otherwise the session's grant is consumed.
    Returns False when neither is valid; nothing is consumed in that case.
    """
    if not getattr(current_user, "is_authenticated", False):
        return False
    Grant = runtime.models().StepUpGrant
    if code:
        step = verify_fresh_totp(current_user, code)
        if step is None:
            return False
        now = utcnow()
        db.session.add(Grant(user_id=current_user.id, totp_step=step, expires_at=now,
                             consumed_at=now, consumed_for=purpose[:64]))
        return True
    gid = session.get("stepup_grant")
    if not isinstance(gid, int):
        return False
    now = utcnow()
    result = db.session.execute(
        sa.update(Grant)
        .where(Grant.id == gid, Grant.user_id == current_user.id, Grant.consumed_at.is_(None), Grant.expires_at > now)
        .values(consumed_at=now, consumed_for=purpose[:64])
    )
    session.pop("stepup_grant", None)
    return getattr(result, "rowcount", 0) == 1
