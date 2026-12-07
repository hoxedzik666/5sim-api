"""Login (e-mail + password, then TOTP; enrolment at first login), logout, step-up and account pages."""

from __future__ import annotations

import time
from typing import Any

import sqlalchemy as sa
from flask import Blueprint, current_app, flash, make_response, redirect, render_template, request, session, url_for
from flask_login import current_user, login_user, logout_user

from panels.common import audit, crypto, ratelimit, runtime
from panels.common.auth import (
    STEPUP_MAX_AGE_S,
    grant_stepup,
    group_key,
    hash_password,
    mark_step,
    new_totp_secret,
    password_problem,
    require,
    stepup_window_open,
    totp_match_step,
    totp_qr_svg,
    verify_password,
)
from panels.common.extensions import db
from panels.common.i18n import LANGS
from panels.common.models import utcnow
from panels.common.security import cert_matches

bp = Blueprint("auth", __name__)
PENDING_MAX_AGE_S = 300


def _ip() -> str:
    return request.remote_addr or "unknown"


def _home() -> str:
    return url_for(runtime.spec().home_endpoint)


def _safe_next(target: str | None) -> str:
    """Only local absolute paths ("/x"), never "//host" or a scheme."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return _home()


def _pending_user() -> Any:
    uid, started = session.get("pre_uid"), session.get("pre_at")
    if not isinstance(uid, int) or not isinstance(started, (int, float)):
        return None
    if not 0 <= time.time() - started <= PENDING_MAX_AGE_S:
        return None
    user = db.session.get(runtime.User(), uid)
    return user if user is not None and user.is_active else None


def _limited(account: str) -> bool:
    return not ratelimit.login_allowed(account, _ip())


@bp.route("/login", methods=["GET", "POST"])
def login() -> Any:
    if current_user.is_authenticated:
        return redirect(_home())
    error, status, email = None, 200, ""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()[:254]
        password = request.form.get("password", "")[:512]
        if _limited(email):
            error, status = "auth.error.locked", 429
        else:
            User = runtime.User()
            user = db.session.scalar(sa.select(User).where(User.email == email)) if email else None
            if verify_password(user, password) and user is not None and user.is_active and cert_matches(user):
                session.clear()
                session["pre_uid"] = int(user.id)
                session["pre_at"] = time.time()
                return redirect(url_for("auth.totp"))
            audit.record("auth.login_failed", f"user:{user.id}" if user else "", after={"stage": "password"},
                         actor_label=email or "unknown")
            db.session.commit()
            error, status = "auth.error.invalid", 401
    return render_template("auth/login.html", error=error, email=email), status


@bp.route("/login/totp", methods=["GET", "POST"])
def totp() -> Any:
    if current_user.is_authenticated:
        return redirect(_home())
    user = _pending_user()
    if user is None:
        session.clear()
        return redirect(url_for("auth.login"))

    enrol = not user.mfa_enrolled
    if enrol:
        secret = None
        if session.get("pending_totp"):
            try:
                secret = crypto.decrypt(session["pending_totp"])
            except crypto.InvalidToken:
                secret = None
        if not secret:
            secret = new_totp_secret()
            session["pending_totp"] = crypto.encrypt(secret)
    else:
        try:
            secret = crypto.decrypt(user.totp_secret_enc or "")
        except crypto.InvalidToken:
            return render_template("auth/totp.html", enrol=False, error="auth.error.totp_unreadable"), 500

    error, status = None, 200
    if request.method == "POST":
        if _limited(user.email):
            error, status = "auth.error.locked", 429
        else:
            step = totp_match_step(secret, request.form.get("code", ""))
            ok = False
            User = runtime.User()
            if step is not None:
                if enrol:
                    result = db.session.execute(
                        sa.update(User).where(User.id == user.id, User.totp_secret_enc.is_(None))
                        .values(totp_secret_enc=crypto.encrypt(secret), totp_last_step=step)
                    )
                    ok = getattr(result, "rowcount", 0) == 1
                    if not ok:  # enrolled concurrently in another tab: start over
                        db.session.rollback()
                        session.clear()
                        return redirect(url_for("auth.login"))
                    audit.record("auth.totp_enrolled", f"user:{user.id}", actor=user)
                else:
                    ok = mark_step(user.id, step)
            if ok:
                ratelimit.clear(f"ip:{_ip()}", f"acct:{user.email}")
                user.last_login_at = utcnow()
                audit.record("auth.login", f"user:{user.id}", after={"enrolled": enrol}, actor=user)
                db.session.commit()
                db.session.refresh(user)
                session.clear()
                session["sv"] = user.session_version
                session.permanent = True
                login_user(user)
                return redirect(_home())
            db.session.rollback()
            audit.record("auth.login_failed", f"user:{user.id}", after={"stage": "totp"}, actor=user)
            db.session.commit()
            error, status = "auth.error.code", 401

    ctx: dict[str, Any] = {"enrol": enrol, "error": error}
    if enrol:
        ctx.update(qr_svg=totp_qr_svg(secret, user.email, runtime.spec().totp_issuer), manual_key=group_key(secret))
    return render_template("auth/totp.html", **ctx), status


@bp.route("/logout", methods=["POST"])
def logout() -> Any:
    if current_user.is_authenticated:
        audit.record("auth.logout", f"user:{current_user.id}")
        db.session.commit()
    logout_user()
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/stepup", methods=["GET", "POST"])
@require("viewer")
def stepup() -> Any:
    target = _safe_next(request.values.get("next"))
    error, status = None, 200
    if request.method == "POST":
        if _limited(f"stepup:{current_user.id}"):
            error, status = "auth.error.locked", 429
        elif grant_stepup(current_user, request.form.get("code", "")):
            audit.record("auth.stepup", f"user:{current_user.id}")
            db.session.commit()
            flash("flash.stepup_ok", "success")
            return redirect(target)
        else:
            audit.record("auth.stepup_failed", f"user:{current_user.id}")
            db.session.commit()
            error, status = "auth.error.code", 401
    return render_template("auth/stepup.html", target=target, error=error, window=STEPUP_MAX_AGE_S // 60,
                           open=stepup_window_open()), status


@bp.route("/account", methods=["GET", "POST"])
@require("viewer")
def account() -> Any:
    errors: dict[str, str] = {}
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        if not verify_password(current_user, current):
            errors["current_password"] = "auth.error.invalid_password"
        problem = password_problem(new)
        if problem:
            errors["new_password"] = problem
        elif new != confirm:
            errors["confirm_password"] = "auth.password.differ"
        if not errors:
            user = db.session.get(runtime.User(), current_user.id)
            assert user is not None
            user.password_hash = hash_password(new)
            user.must_change_password = False
            user.session_version += 1
            audit.record("auth.password_changed", f"user:{user.id}")
            db.session.commit()
            session["sv"] = user.session_version
            flash("flash.password_changed", "success")
            return redirect(url_for("auth.account"))
    return render_template("auth/account.html", errors=errors), (422 if errors else 200)


@bp.route("/account/sign-out-all", methods=["POST"])
@require("viewer")
def sign_out_all() -> Any:
    user = db.session.get(runtime.User(), current_user.id)
    assert user is not None
    user.session_version += 1
    audit.record("auth.sessions_revoked", f"user:{user.id}")
    db.session.commit()
    logout_user()
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/lang/<code>")
def set_lang(code: str) -> Any:
    target = _safe_next(request.args.get("next"))
    resp = make_response(redirect(target))
    if code in LANGS:
        resp.set_cookie("lang", code, max_age=365 * 86400, samesite="Lax", httponly=True,
                        secure=bool(current_app.config.get("SESSION_COOKIE_SECURE")))
    return resp
