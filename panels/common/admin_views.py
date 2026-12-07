"""Users (owner only, every change needs step-up) and Audit (operator+) pages, shared by the panels."""

from __future__ import annotations

import re
from typing import Any

import sqlalchemy as sa
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user

from panels.common import audit, runtime
from panels.common.auth import consume_stepup, hash_password, password_problem, require
from panels.common.extensions import db
from panels.common.models import ROLES

bp = Blueprint("admin", __name__)
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,189}$")
_CN = re.compile(r"^[A-Za-z0-9 ._@-]{1,128}$")
AUDIT_PAGE = 100


def _user_view(user: Any) -> dict[str, Any]:
    return {"email": user.email, "role": user.role, "enabled": bool(user.is_enabled),
            "client_cert_cn": user.client_cert_cn or None, "totp": bool(user.totp_secret_enc)}


def _owners_left(excluding_id: int) -> int:
    User = runtime.User()
    return int(db.session.scalar(
        sa.select(sa.func.count()).select_from(User)
        .where(User.role == "owner", User.is_enabled.is_(True), User.id != excluding_id)
    ) or 0)


@bp.route("/users")
@require("owner")
def users() -> Any:
    User = runtime.User()
    rows = db.session.scalars(sa.select(User).order_by(User.email)).all()
    return render_template("admin/users.html", users=rows, roles=ROLES)


@bp.route("/users/new", methods=["POST"])
@require("owner")
def user_create() -> Any:
    User = runtime.User()
    email = request.form.get("email", "").strip().lower()[:254]
    role = request.form.get("role", "viewer")
    password = request.form.get("password", "")
    problem = None
    if not _EMAIL.match(email):
        problem = "users.error.email"
    elif role not in ROLES:
        problem = "users.error.role"
    elif db.session.scalar(sa.select(User.id).where(User.email == email)):
        problem = "users.error.exists"
    else:
        problem = password_problem(password)
    if problem:
        flash(problem, "danger")
        return redirect(url_for("admin.users"))
    if not consume_stepup("users.create", request.form.get("stepup_code")):
        db.session.rollback()
        flash("stepup.required", "danger")
        return redirect(url_for("admin.users"))
    user = User(email=email, role=role, password_hash=hash_password(password), must_change_password=True)
    db.session.add(user)
    db.session.flush()
    audit.record("users.created", f"user:{user.id}", None, _user_view(user))
    db.session.commit()
    flash("flash.user_created", "success")
    return redirect(url_for("admin.users"))


@bp.route("/users/<int:user_id>", methods=["POST"])
@require("owner")
def user_update(user_id: int) -> Any:
    User = runtime.User()
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)
    before = _user_view(user)
    action = request.form.get("action", "")
    if action == "update":
        role = request.form.get("role", user.role)
        enabled = request.form.get("enabled") == "1"
        cn = request.form.get("client_cert_cn", "").strip()
        if role not in ROLES or (cn and not _CN.match(cn)):
            flash("users.error.invalid", "danger")
            return redirect(url_for("admin.users"))
        demoting_owner = user.role == "owner" and (role != "owner" or not enabled)
        if demoting_owner and _owners_left(user.id) == 0:
            flash("users.error.last_owner", "danger")
            return redirect(url_for("admin.users"))
        changes = {"role": role, "is_enabled": enabled, "client_cert_cn": cn or None}
    elif action == "reset_totp":
        changes = {"totp_secret_enc": None, "totp_last_step": None}
    else:
        abort(400)
    if not consume_stepup(f"users.{action}", request.form.get("stepup_code")):
        db.session.rollback()
        flash("stepup.required", "danger")
        return redirect(url_for("admin.users"))
    for key, value in changes.items():
        setattr(user, key, value)
    user.session_version += 1  # any change signs the account out everywhere
    audit.record(f"users.{action}", f"user:{user.id}", before, _user_view(user))
    db.session.commit()
    if user.id == current_user.id:
        from flask import session

        session["sv"] = user.session_version
    flash("flash.user_updated", "success")
    return redirect(url_for("admin.users"))


@bp.route("/audit")
@require("operator")
def audit_log() -> Any:
    Audit = runtime.models().AuditEvent
    q = sa.select(Audit).order_by(Audit.id.desc())
    action = request.args.get("action", "").strip()[:64]
    actor = request.args.get("actor", "").strip()[:254]
    if action:
        q = q.where(Audit.action.startswith(action, autoescape=True))
    if actor:
        q = q.where(Audit.actor_label == actor)
    before_id = request.args.get("before", type=int)
    if before_id:
        q = q.where(Audit.id < before_id)
    rows = db.session.scalars(q.limit(AUDIT_PAGE)).all()
    next_before = rows[-1].id if len(rows) == AUDIT_PAGE else None
    return render_template("admin/audit.html", rows=rows, action=action, actor=actor, next_before=next_before)
