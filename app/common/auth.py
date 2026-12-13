from __future__ import annotations

import hmac
import logging
import re
import time
from collections.abc import Callable
from functools import wraps

import pyotp
import qrcode
import qrcode.image.svg
from flask import abort, redirect, request, session, url_for
from flask_login import current_user
from werkzeug.security import check_password_hash, generate_password_hash

from app.common import audit, crypto, ratelimit
from app.common.errors import ApiError
from app.extensions import db, login_manager
from app.models import AuditEvent, Role, User

log = logging.getLogger(__name__)

TOTP_STEP = 30
TOTP_ISSUER = "Delivery Hub"
ROLES = ("admin", "operator", "viewer")

_READ = {"view", "payments.view"}
_OPERATE = _READ | {
    "projects.write", "integrations.write", "integrations.test", "jobs.run", "jobs.cancel",
    "schedules.write", "alerts.manage", "audit.export", "export.config",
    "products.write", "stock.write", "links.write",
    # Site builder (ADR-019): edit pages and drafts. Publishing (what the public sees) is admin only.
    "site.manage",
    # XMR payments (docs/superpowers/specs/xmr/01 §5.1): day-to-day order work, refund requests, the bot.
    "payments.manage", "refunds.request", "bot.manage",
}
ROLE_PERMISSIONS: dict[str, set[str]] = {
    "viewer": _READ,
    "operator": _OPERATE,
    # `stock.reveal` and `links.reveal` decrypt live secrets (a bundle, a buyer URL): admin only.
    # `payments.settle` / `refunds.approve` / `payments.configure` move or commit money: admin only, and
    # every route behind them also needs a fresh TOTP step (STEP_UP_PERMISSIONS, verify_step_up).
    "admin": _OPERATE | {"users.manage", "settings.manage", "channels.write", "import.config",
                         "stock.reveal", "links.reveal", "api_tokens.manage", "site.publish",
                         "payments.settle", "refunds.approve", "payments.configure"},
}

#: Every route guarded by one of these MUST call verify_step_up (a form page) or be wrapped in
#: require_fresh_totp (an /api/v1 route). To be checked by route introspection
#: (tests/test_step_up.py::test_step_up_routes_complete, plan task 8.4).
STEP_UP_PERMISSIONS = frozenset({"payments.settle", "refunds.approve", "payments.configure"})

DUMMY_HASH = generate_password_hash("not-a-real-password-placeholder")


def hash_password(password: str) -> str:
    return generate_password_hash(password)


def verify_password(user: User | None, password: str) -> bool:
    if user is None:
        check_password_hash(DUMMY_HASH, password)  # same cost for unknown users
        return False
    return check_password_hash(user.password_hash, password)


def password_problem(password: str) -> str | None:
    if len(password) < 12:
        return "password_too_short"
    if len(password) > 256:
        return "password_too_long"
    if len(set(password)) < 5:
        return "password_too_simple"
    return None


def permissions_for(user) -> set[str]:
    if not getattr(user, "is_authenticated", False):
        return set()
    perms: set[str] = set()
    for name in user.role_names:
        perms |= ROLE_PERMISSIONS.get(name, set())
    return perms


def can(permission: str) -> bool:
    return permission in permissions_for(current_user)


@login_manager.user_loader
def _load_user(user_id: str):
    user = db.session.get(User, int(user_id))
    if user is None or not user.is_active:
        return None
    if session.get("sv") != user.session_version:
        return None
    return user


@login_manager.unauthorized_handler
def _unauthorized():
    if request.path.startswith("/api/"):
        raise ApiError("unauthorized", "Login required", 401)
    return redirect(url_for("auth.login"))


def require(permission: str = "view") -> Callable:
    """Page/API guard: logged in (with MFA, by construction of login) + permission."""

    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                return login_manager.unauthorized()
            if current_user.must_change_password and request.endpoint not in {
                "auth.change_password", "auth.logout"
            }:
                if request.path.startswith("/api/"):
                    raise ApiError("password_change_required", "Change your password first", 403)
                return redirect(url_for("auth.change_password"))
            if permission not in permissions_for(current_user):
                if request.path.startswith("/api/"):
                    raise ApiError("forbidden", "Missing permission", 403)
                abort(403)
            return fn(*args, **kwargs)

        wrapper.required_permission = permission  # type: ignore[attr-defined]  # for route introspection
        return wrapper

    return deco


# ── MFA ──────────────────────────────────────────────────────────────────────
def totp_match_step(secret: str, code: str) -> int | None:
    if not re.fullmatch(r"\d{6}", code or ""):
        return None
    totp = pyotp.TOTP(secret, interval=TOTP_STEP)
    now_step = int(time.time()) // TOTP_STEP
    for step in (now_step - 1, now_step, now_step + 1):
        if hmac.compare_digest(totp.at(step * TOTP_STEP), code):
            return step
    return None


def totp_qr_svg(secret: str, account: str) -> str:
    uri = pyotp.TOTP(secret, interval=TOTP_STEP).provisioning_uri(name=account, issuer_name=TOTP_ISSUER)
    img = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    return img.to_string(encoding="unicode")


def group_key(secret: str) -> str:
    return " ".join(secret[i:i + 4] for i in range(0, len(secret), 4))


def mark_step(user: User, step: int) -> bool:
    """Atomically accept a TOTP step once per user (replay protection)."""
    result = db.session.execute(
        db.update(User)
        .where(User.id == user.id)
        .where((User.mfa_last_step.is_(None)) | (User.mfa_last_step < step))
        .values(mfa_last_step=step)
    )
    return result.rowcount == 1  # type: ignore[attr-defined]


def ensure_roles() -> None:
    existing = {r.name for r in db.session.scalars(db.select(Role))}
    for name in ROLES:
        if name not in existing:
            db.session.add(Role(name=name, description=f"{name} role"))
    db.session.flush()


def role(name: str) -> Role:
    found = db.session.scalar(db.select(Role).where(Role.name == name))
    if found is None:
        ensure_roles()
        found = db.session.scalar(db.select(Role).where(Role.name == name))
    assert found is not None
    return found


# ── Step-up MFA (docs/superpowers/specs/xmr/01 §5.2) ─────────────────────────
STEP_UP_FIELD = "step_up_code"
STEP_UP_MAX_ATTEMPTS = 5  # verifications per account per window, counted before checking (fail closed)
STEP_UP_WINDOW_SEC = 900


def _step_up_failed(user: User, action: str, reason: str, code: str, status: int, message: str) -> ApiError:
    """Audit a refused step-up (never the code), commit that record and build the error to raise."""
    audit.record("auth.step_up_failed", "user", user.id, {"action": action, "reason": reason}, actor=user)
    db.session.commit()
    return ApiError(code, message, status)


def verify_step_up(user: User, code: str, *, action: str, target: str = "") -> None:
    """Consume ONE fresh TOTP step of `user` for ONE action, and commit that before returning.

    Returns None when the action may go ahead. Otherwise raises ApiError:
    `step_up_locked` (429), `step_up_unavailable` (503 when the rate limiter is down, 403 when the
    account has no authenticator), `step_up_invalid` (403), `step_up_replayed` (403: the step was
    already used, by sign-in or by an earlier action), `mfa_unreadable` (500).

    Caller contract: call it after the rest of the form validated (a typo elsewhere must not burn the
    code) and before the action's own transaction; the session must hold no pending changes, because
    this function commits (and rolls back on replay). The step stays consumed whatever the action does
    next. `action` and `target` go into the audit log, so they must not carry secrets.
    Pending changes in the session are refused (RuntimeError): committing them here would apply a
    caller's edits even when the code is wrong.
    """
    if db.session.new or db.session.dirty or db.session.deleted:
        raise RuntimeError("verify_step_up called with pending session changes")
    try:
        allowed = ratelimit.hit(f"stepup:{user.id}", limit=STEP_UP_MAX_ATTEMPTS, window=STEP_UP_WINDOW_SEC)
    except ratelimit.LimiterUnavailable:
        raise ApiError("step_up_unavailable", "Rate limiter unavailable", 503) from None
    if not allowed:
        log.warning("step-up locked user_id=%s action=%s", user.id, action)
        raise ApiError("step_up_locked", "Too many step-up attempts", 429)
    if user.mfa_secret_enc is None:
        raise ApiError("step_up_unavailable", "No authenticator on this account", 403)
    try:
        secret = crypto.decrypt(user.mfa_secret_enc)
    except crypto.InvalidToken:
        log.error("step-up: MFA secret unreadable user_id=%s", user.id)
        raise _step_up_failed(user, action, "unreadable", "mfa_unreadable", 500,
                              "Authenticator setup unreadable") from None
    step = totp_match_step(secret, (code or "").replace(" ", "").strip())
    if step is None:
        raise _step_up_failed(user, action, "invalid", "step_up_invalid", 403, "Wrong or expired code")
    if not mark_step(user, step):
        db.session.rollback()
        raise _step_up_failed(user, action, "replayed", "step_up_replayed", 403, "Code already used")
    audit.record("auth.step_up", "user", user.id, {"action": action, "target": str(target)}, actor=user)
    db.session.commit()  # the consumed step stays consumed whatever the action does next


def require_fresh_totp(action: str, *, target_arg: str | None = None) -> Callable:
    """Step-up for /api/v1 (JSON) routes; apply it BELOW @require(...).

    Reads STEP_UP_FIELD from the request body (JSON object, else form), never from the URL or a
    header, and calls verify_step_up for the current user before the view runs. The audit target is
    the route argument `target_arg`, or the only route argument when there is exactly one.
    Sets `wrapper.step_up_action` (copied onto the outer @require wrapper by functools.wraps).
    """

    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            body = request.get_json(silent=True)
            code = body.get(STEP_UP_FIELD) if isinstance(body, dict) else request.form.get(STEP_UP_FIELD)
            if target_arg is not None:
                target = kwargs.get(target_arg, "")
            else:
                target = next(iter(kwargs.values())) if len(kwargs) == 1 else ""
            user = db.session.get(User, current_user.id)
            if user is None:
                raise ApiError("unauthorized", "Login required", 401)
            verify_step_up(user, code if isinstance(code, str) else "", action=action, target=str(target))
            return fn(*args, **kwargs)

        wrapper.step_up_action = action  # type: ignore[attr-defined]
        return wrapper

    return deco


def created_by_chain(user_id: int, *, depth: int = 5) -> set[int]:
    """Ids of the user who created `user_id`, that user's creator, and so on (at most `depth` levels).

    Read from the append-only audit log (`user.created` events; there is no users.created_by column).
    An account from the setup wizard has no actor, so its chain is empty; a deleted creator has its
    actor_id set to NULL, which also ends the chain.
    """
    chain: set[int] = set()
    frontier = {user_id}
    for _ in range(max(depth, 0)):
        creators = set(db.session.scalars(
            db.select(AuditEvent.actor_id).where(
                AuditEvent.action == "user.created",
                AuditEvent.target_type == "user",
                AuditEvent.target_id.in_([str(uid) for uid in frontier]),
                AuditEvent.actor_id.is_not(None),
            )
        ))
        frontier = {int(uid) for uid in creators if uid is not None} - chain - {user_id}
        if not frontier:
            break
        chain |= frontier
    return chain
