from __future__ import annotations

import hmac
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

from app.common.errors import ApiError
from app.extensions import db, login_manager
from app.models import Role, User

TOTP_STEP = 30
TOTP_ISSUER = "Delivery Hub"
ROLES = ("admin", "operator", "viewer")

_READ = {"view"}
_OPERATE = _READ | {
    "projects.write", "integrations.write", "integrations.test", "jobs.run", "jobs.cancel",
    "schedules.write", "alerts.manage", "audit.export", "export.config",
    "products.write", "stock.write", "links.write",
    # Site builder (ADR-019): edit pages and drafts. Publishing (what the public sees) is admin only.
    "site.manage",
}
ROLE_PERMISSIONS: dict[str, set[str]] = {
    "viewer": _READ,
    "operator": _OPERATE,
    # `stock.reveal` and `links.reveal` decrypt live secrets (a bundle, a buyer URL): admin only.
    "admin": _OPERATE | {"users.manage", "settings.manage", "channels.write", "import.config",
                         "stock.reveal", "links.reveal", "api_tokens.manage", "site.publish"},
}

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
