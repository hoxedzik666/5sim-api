from __future__ import annotations

import time

import pyotp
from flask import (
    Blueprint,
    current_app,
    flash,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_user, logout_user

from app.common import audit, crypto, ratelimit
from app.common.auth import (
    group_key,
    hash_password,
    mark_step,
    password_problem,
    require,
    totp_match_step,
    totp_qr_svg,
    verify_password,
)
from app.extensions import db
from app.jobs.core import now
from app.models import AuditEvent, User

bp = Blueprint("auth", __name__)
LANGS = ("pl", "en")


def _ip() -> str:
    return request.remote_addr or "unknown"


def _limit(account: str) -> str | None:
    """Count this attempt per account (strict) and per client IP (looser, since many users can share
    one address behind NAT or a proxy). Returns an error key, or None if allowed."""
    cfg = current_app.config
    try:
        allowed = all([ratelimit.hit(f"acct:{account}"),  # noqa: C419 - count every key, no short-circuit
                       ratelimit.hit(f"ip:{_ip()}", limit=cfg["LOGIN_IP_MAX_ATTEMPTS"])])
    except ratelimit.LimiterUnavailable:
        return "auth.error.unavailable"
    return None if allowed else "auth.error.locked"


def _pending_user() -> User | None:
    uid, started = session.get("pre_uid"), session.get("pre_at")
    if not isinstance(uid, int) or not isinstance(started, (int, float)):
        return None
    if not 0 <= time.time() - started <= current_app.config["MFA_STAGE_MAX_AGE"]:
        return None
    user = db.session.get(User, uid)
    return user if user is not None and user.is_active else None


def _no_users_yet() -> bool:
    from app.modules.setup import users_exist

    try:
        return not users_exist()
    except Exception:  # database down or not migrated: keep the sign-in page working
        db.session.rollback()
        return False


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("ui.overview"))
    if request.method == "GET" and _no_users_yet():
        return redirect(url_for("setup.welcome"))  # fresh install: first-run wizard (app/modules/setup.py)
    error, status, email = None, 200, ""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()[:254]
        password = request.form.get("password", "")
        error = _limit(email)
        if error:
            status = 503 if error.endswith("unavailable") else 429
        else:
            user = db.session.scalar(db.select(User).where(User.email == email)) if email else None
            if verify_password(user, password) and user is not None and user.is_active:
                session.clear()
                session["pre_uid"] = user.id
                session["pre_at"] = time.time()
                return redirect(url_for("auth.mfa"))
            audit.record("auth.login_failed", "user", user.id if user else "", {"stage": "password"},
                         actor_label=email or "unknown")
            db.session.commit()
            error, status = "auth.error.invalid", 401
    return render_template("auth/login.html", error=error, email=email), status


@bp.route("/login/mfa", methods=["GET", "POST"])
def mfa():
    if current_user.is_authenticated:
        return redirect(url_for("ui.overview"))
    user = _pending_user()
    if user is None:
        session.clear()
        return redirect(url_for("auth.login"))

    setup = not user.mfa_enabled
    if setup:
        secret = None
        if session.get("pending_mfa"):
            try:
                secret = crypto.decrypt(session["pending_mfa"])
            except crypto.InvalidToken:
                secret = None
        if not secret:
            secret = pyotp.random_base32()
            session["pending_mfa"] = crypto.encrypt(secret)
    else:
        try:
            secret = crypto.decrypt(user.mfa_secret_enc or "")
        except crypto.InvalidToken:
            return render_template("auth/mfa.html", fatal=True, error="auth.error.mfa_unreadable"), 500

    error, status = None, 200
    if request.method == "POST":
        error = _limit(user.email)
        if error:
            status = 503 if error.endswith("unavailable") else 429
        else:
            step = totp_match_step(secret, request.form.get("code", "").replace(" ", ""))
            ok = False
            if step is not None:
                if setup:
                    ok = db.session.execute(
                        db.update(User).where(User.id == user.id, User.mfa_secret_enc.is_(None))
                        .values(mfa_secret_enc=crypto.encrypt(secret), mfa_last_step=step)
                    ).rowcount == 1
                    if not ok:
                        db.session.rollback()
                        session.clear()
                        return redirect(url_for("auth.login"))
                    audit.record("auth.mfa_enrolled", "user", user.id, actor=user)
                else:
                    ok = mark_step(user, step)
            if ok:
                ratelimit.clear(f"ip:{_ip()}", f"acct:{user.email}")
                user.last_login_at = now()
                audit.record("auth.login", "user", user.id, {"mfa_setup": setup}, actor=user)
                db.session.commit()
                session.clear()
                session["sv"] = user.session_version
                session.permanent = True
                login_user(user)
                return redirect(url_for("ui.overview"))
            db.session.rollback()
            audit.record("auth.login_failed", "user", user.id, {"stage": "mfa"}, actor=user)
            db.session.commit()
            error, status = "auth.error.code", 401

    ctx = {"setup": setup, "error": error, "fatal": False}
    if setup:
        ctx.update(qr_svg=totp_qr_svg(secret, user.email), manual_key=group_key(secret))
    return render_template("auth/mfa.html", **ctx), status


@bp.route("/logout", methods=["POST"])
def logout():
    if current_user.is_authenticated:
        audit.record("auth.logout", "user", current_user.id)
        db.session.commit()
    logout_user()
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/account")
@require("view")
def account():
    logins = db.session.scalars(
        db.select(AuditEvent).where(AuditEvent.actor_id == current_user.id,
                                    AuditEvent.action.in_(["auth.login", "auth.login_failed"]))
        .order_by(AuditEvent.created_at.desc()).limit(15)
    ).all()
    return render_template("auth/account.html", logins=logins)


@bp.route("/account/password", methods=["GET", "POST"])
@require("view")
def change_password():
    errors: dict[str, str] = {}
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        if not verify_password(current_user, current):
            errors["current_password"] = "invalid_password"
        problem = password_problem(new)
        if problem:
            errors["new_password"] = problem
        elif new != confirm:
            errors["confirm_password"] = "passwords_differ"
        elif verify_password(current_user, new):
            errors["new_password"] = "password_reused"
        if not errors:
            user = db.session.get(User, current_user.id)
            assert user is not None
            user.password_hash = hash_password(new)
            user.must_change_password = False
            user.session_version += 1
            audit.record("auth.password_changed", "user", user.id)
            db.session.commit()
            session["sv"] = user.session_version
            flash("flash.password_changed", "success")
            return redirect(url_for("auth.account"))
    return render_template("auth/password.html", errors=errors), (422 if errors else 200)


@bp.route("/account/sign-out-all", methods=["POST"])
@require("view")
def sign_out_all():
    user = db.session.get(User, current_user.id)
    assert user is not None
    user.session_version += 1
    audit.record("auth.sessions_revoked", "user", user.id)
    db.session.commit()
    session["sv"] = user.session_version
    flash("flash.sessions_revoked", "success")
    return redirect(url_for("auth.account"))


THEMES = ("dark", "light", "auto")


def _back_with_cookie(name: str, value: str, allowed: tuple[str, ...]):
    target = request.referrer or ""
    if not target.startswith(request.host_url):
        target = url_for("ui.overview")
    resp = make_response(redirect(target))
    if value in allowed:
        resp.set_cookie(name, value, max_age=365 * 86400, samesite="Lax", httponly=True,
                        secure=current_app.config["SESSION_COOKIE_SECURE"])
    return resp


@bp.route("/lang/<code>")
def set_lang(code: str):
    return _back_with_cookie("lang", code, LANGS)


@bp.route("/theme/<mode>")
def set_theme(mode: str):
    return _back_with_cookie("theme", mode, THEMES)


def current_theme() -> str:
    value = request.cookies.get("theme", "dark")
    return value if value in THEMES else "dark"
