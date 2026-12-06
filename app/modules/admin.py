import csv
import io
import json
import os
import secrets as pysecrets
from datetime import datetime, timedelta, timezone
from typing import Any

from flask import Response, current_app, flash, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user

from app.common import audit
from app.common.auth import ROLES, hash_password, permissions_for, require, role
from app.common.crud import create as crud_create
from app.common.crud import iso
from app.common.errors import ApiError, not_found
from app.common.exports import csv_safe
from app.common.validation import F, validate
from app.extensions import db
from app.jobs import core as jobs
from app.models import (
    AppSetting,
    AuditEvent,
    Budget,
    Integration,
    Monitor,
    NotificationChannel,
    Project,
    Resource,
    Runbook,
    Schedule,
    User,
)
from app.modules import api, ui

SETTINGS_SCHEMA = {
    "retention.monitor_checks_days": F("int", min_value=1, max_value=3650, default=30),
    "retention.jobs_days": F("int", min_value=1, max_value=3650, default=90),
    "retention.delivered_secret_days": F("int", min_value=1, max_value=365, default=14),
    "ui.default_currency": F("currency", default="USD"),
    # Telegram accounts (ADR-011). Each key is read where it takes effect:
    # sessions.backup_files → services.delivery.store_session_backup
    # telegram.handoff_timeout_min → jobs.handlers.tg_handoff (buyer's code-relay window)
    # fivesim.default_* → the 5SIM generator form; public.support_contact → buyer pages /d/*
    "sessions.backup_files": F("bool", default=True),
    "telegram.handoff_timeout_min": F("int", min_value=3, max_value=15, default=10),
    "fivesim.default_country": F("str", max_len=40, default=""),
    "fivesim.default_operator": F("str", max_len=40, default="any"),
    "public.support_contact": F("str", max_len=200, default=""),
}


# ── Users ────────────────────────────────────────────────────────────────────
def user_json(u: User) -> dict:
    return {"id": u.id, "email": u.email, "display_name": u.display_name, "roles": sorted(u.role_names),
            "is_active": u.is_active, "mfa_enabled": u.mfa_enabled, "must_change_password": u.must_change_password,
            "last_login_at": iso(u.last_login_at), "created_at": iso(u.created_at)}


def _temp_password() -> str:
    return pysecrets.token_urlsafe(15)


def _admins_left(excluding: User) -> int:
    return sum(1 for u in db.session.scalars(db.select(User).where(User.is_active_flag.is_(True), User.id != excluding.id))
               if "admin" in u.role_names)


def _user_or_404(user_id: int) -> User:
    user = db.session.get(User, user_id)
    if user is None:
        raise not_found("user")
    return user


def create_user(payload) -> tuple[User, str]:
    data = validate(payload, {"email": F("email", required=True), "display_name": F("str", max_len=120, default=""),
                              "role": F("str", required=True, choices=ROLES)})
    if db.session.scalar(db.select(User).where(User.email == data["email"])):
        raise ApiError("validation_error", "Validation failed", 422, fields={"email": "already_exists"})
    password = _temp_password()
    user = User(email=data["email"], display_name=data["display_name"], password_hash=hash_password(password),
                must_change_password=True, is_active_flag=True, session_version=1)
    user.roles = [role(data["role"])]
    db.session.add(user)
    db.session.flush()
    audit.record("user.created", "user", user.id, {"role": data["role"]})
    db.session.commit()
    return user, password


def update_user(user: User, payload, partial: bool = False) -> User:
    data = validate(payload, {"display_name": F("str", max_len=120, default=""),
                              "role": F("str", required=not partial, choices=ROLES), "is_active": F("bool")},
                    partial=partial)
    demoting = "role" in data and data["role"] != "admin" and "admin" in user.role_names
    deactivating = data.get("is_active") is False and user.is_active
    if (demoting or deactivating) and "admin" in user.role_names and _admins_left(user) == 0:
        raise ApiError("last_admin", "At least one active admin is required", 409)
    if deactivating and user.id == current_user.id:
        raise ApiError("self_deactivation", "You cannot deactivate yourself", 409)
    if "display_name" in data:
        user.display_name = data["display_name"]
    if "role" in data:
        user.roles = [role(data["role"])]
    if "is_active" in data:
        user.is_active_flag = data["is_active"]
        if not data["is_active"]:
            user.session_version += 1
    audit.record("user.updated", "user", user.id, {"fields": sorted(data)})
    db.session.commit()
    return user


def reset_user(user: User, what: str) -> str | None:
    password = None
    if what == "mfa":
        user.mfa_secret_enc = None
        user.mfa_last_step = None
    elif what == "password":
        password = _temp_password()
        user.password_hash = hash_password(password)
        user.must_change_password = True
    else:
        raise not_found("action")
    user.session_version += 1
    if user.id == current_user.id:
        session["sv"] = user.session_version
    audit.record(f"user.{what}_reset", "user", user.id)
    db.session.commit()
    return password


@ui.route("/admin/users/")
@require("users.manage")
def users_list():
    users = db.session.scalars(db.select(User).order_by(User.email)).all()
    return render_template("admin/users.html", users=users)


@ui.route("/admin/users/new", methods=["GET", "POST"])
@require("users.manage")
def user_new():
    errors, values = {}, {}
    if request.method == "POST":
        values = request.form.to_dict()
        try:
            user, password = create_user(request.form)
            return render_template("admin/user_secret.html", user=user, password=password, created=True)
        except ApiError as exc:
            errors = exc.fields or {"_form": exc.code}
    return render_template("admin/user_form.html", user=None, values=values, errors=errors, roles=ROLES), (422 if errors else 200)


@ui.route("/admin/users/<int:user_id>/edit", methods=["GET", "POST"])
@require("users.manage")
def user_edit(user_id: int):
    user = _user_or_404(user_id)
    values = {"display_name": user.display_name, "role": next(iter(user.role_names), "viewer"), "is_active": user.is_active}
    errors = {}
    if request.method == "POST":
        payload: dict[str, object] = dict(request.form.to_dict())
        payload["is_active"] = "is_active" in request.form
        values = payload
        try:
            update_user(user, payload)
            flash("flash.saved", "success")
            return redirect(url_for("ui.users_list"))
        except ApiError as exc:
            db.session.rollback()
            errors = exc.fields or {"_form": exc.code}
    return render_template("admin/user_form.html", user=user, values=values, errors=errors, roles=ROLES), (422 if errors else 200)


@ui.route("/admin/users/<int:user_id>/reset-<what>", methods=["POST"])
@require("users.manage")
def user_reset(user_id: int, what: str):
    user = _user_or_404(user_id)
    password = reset_user(user, what)
    if password:
        return render_template("admin/user_secret.html", user=user, password=password, created=False)
    flash("flash.mfa_reset", "success")
    return redirect(url_for("ui.users_list"))


@api.route("/me")
@require("view")
def me_api():
    data = user_json(current_user)
    data["permissions"] = sorted(permissions_for(current_user))
    return jsonify(data)


@api.route("/users")
@require("users.manage")
def users_api():
    users = db.session.scalars(db.select(User).order_by(User.email)).all()
    return jsonify({"items": [user_json(u) for u in users], "total": len(users)})


@api.route("/users", methods=["POST"])
@require("users.manage")
def users_create_api():
    user, password = create_user(request.get_json(silent=True) or {})
    return jsonify({**user_json(user), "temporary_password": password}), 201


@api.route("/users/<int:user_id>", methods=["PATCH"])
@require("users.manage")
def users_update_api(user_id: int):
    return jsonify(user_json(update_user(_user_or_404(user_id), request.get_json(silent=True) or {}, partial=True)))


@api.route("/users/<int:user_id>/reset-<what>", methods=["POST"])
@require("users.manage")
def users_reset_api(user_id: int, what: str):
    password = reset_user(_user_or_404(user_id), what)
    return jsonify({"ok": True, **({"temporary_password": password} if password else {})})


# ── Audit ────────────────────────────────────────────────────────────────────
def _audit_query(args):
    query = db.select(AuditEvent).order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
    if args.get("action"):
        query = query.where(AuditEvent.action.startswith(args["action"][:60]))
    if args.get("actor"):
        query = query.where(AuditEvent.actor_label.ilike(f"%{args['actor'][:80]}%"))
    if args.get("target_type"):
        query = query.where(AuditEvent.target_type == args["target_type"][:40])
    for key, op in (("from", "ge"), ("to", "lt")):
        if args.get(key):
            try:
                value = datetime.fromisoformat(args[key]).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            query = query.where(AuditEvent.created_at >= value if op == "ge" else AuditEvent.created_at < value + timedelta(days=1))
    return query


def audit_json(e: AuditEvent) -> dict:
    return {"id": e.id, "created_at": iso(e.created_at), "actor": e.actor_label, "actor_id": e.actor_id,
            "action": e.action, "target_type": e.target_type, "target_id": e.target_id, "ip": e.ip,
            "request_id": e.request_id, "details": e.details}


@ui.route("/audit/")
@require("view")
def audit_list():
    from app.common.crud import paginate

    args = {k: v for k, v in request.args.items() if v}
    page = int(args["page"]) if args.get("page", "").isdigit() else 1
    items, total = paginate(_audit_query(args), page)
    return render_template("admin/audit.html", items=items, total=total, page=page, args=args)


@ui.route("/audit/export")
@require("audit.export")
def audit_export():
    args = {k: v for k, v in request.args.items() if v}
    rows = [audit_json(e) for e in db.session.scalars(_audit_query(args).limit(100000))]
    audit.record("audit.exported", "audit", "", {"rows": len(rows), "format": args.get("format", "csv")})
    db.session.commit()
    if args.get("format") == "json":
        return Response(json.dumps(rows, indent=1), mimetype="application/json",
                        headers={"Content-Disposition": "attachment; filename=audit.json"})
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()) if rows else ["id"])
    writer.writeheader()
    for row in rows:
        writer.writerow({k: csv_safe(json.dumps(v) if isinstance(v, dict) else v) for k, v in row.items()})
    return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=audit.csv"})


@api.route("/audit")
@require("view")
def audit_api():
    args = {k: v for k, v in request.args.items() if v}
    limit = min(500, int(args["limit"])) if args.get("limit", "").isdigit() else 100
    offset = int(args["offset"]) if args.get("offset", "").isdigit() else 0
    rows = db.session.scalars(_audit_query(args).limit(limit).offset(offset)).all()
    return jsonify({"items": [audit_json(e) for e in rows], "limit": limit, "offset": offset})


# ── Settings, backups, config export/import ──────────────────────────────────
def get_settings() -> dict:
    stored = {s.key: s.value for s in db.session.scalars(db.select(AppSetting))}
    return {k: stored.get(k, spec.default) for k, spec in SETTINGS_SCHEMA.items()}


def save_settings(payload) -> dict:
    data = validate(payload, SETTINGS_SCHEMA)
    for key, value in data.items():
        row = db.session.get(AppSetting, key)
        if row is None:
            db.session.add(AppSetting(key=key, value=value))
        else:
            row.value = value
    audit.record("settings.updated", "settings", "", {"fields": sorted(data)})
    db.session.commit()
    return get_settings()


def _backups() -> list[dict]:
    directory = current_app.config["BACKUP_DIR"]
    if not os.path.isdir(directory):
        return []
    files = []
    for name in sorted(os.listdir(directory), reverse=True):
        path = os.path.join(directory, name)
        if os.path.isfile(path) and name.endswith((".dump", ".sql")):
            stat = os.stat(path)
            files.append({"name": name, "size": stat.st_size,
                          "modified": datetime.fromtimestamp(stat.st_mtime, timezone.utc)})
    return files[:50]


def settings_form_payload(form) -> dict:
    """Current settings overlaid with the keys this form actually posted.

    The settings page may split keys across several forms, so a key that is not in the post keeps
    its stored value (it is not reset to the default). A checkbox is posted together with a hidden
    `<input type="hidden" name="<key>" value="0">` placed before it: unticked → only "0" arrives,
    ticked → "0" and "1" (the last value wins). A form with no field for a key leaves it alone.
    """
    payload = dict(get_settings())
    for key in SETTINGS_SCHEMA:
        posted = form.getlist(key)
        if posted:
            payload[key] = posted[-1]
    return payload


def platform_status() -> list[dict]:
    """Readiness of the Telegram-account features: booleans only, never a value or a server path."""
    from app.services import tg_sessions

    cfg = current_app.config
    try:
        sessions_ok = os.access(tg_sessions.sessions_dir(cfg), os.W_OK)
    except Exception:
        sessions_ok = False
    return [
        {"key": "sessions_dir_writable", "ok": bool(sessions_ok)},
        {"key": "encryption_key_set", "ok": bool(cfg.get("APP_ENCRYPTION_KEY"))},
        {"key": "fivesim_key_set", "ok": bool(cfg.get("FIVESIM_API_KEY"))},
        {"key": "telegram_api_set", "ok": bool(cfg.get("TELEGRAM_API_ID") and cfg.get("TELEGRAM_API_HASH"))},
        {"key": "public_base_url_set", "ok": bool(cfg.get("PUBLIC_BASE_URL"))},
    ]


@ui.route("/settings/", methods=["GET", "POST"])
@require("settings.manage")
def settings_page():
    errors = {}
    values = get_settings()
    if request.method == "POST":
        payload = settings_form_payload(request.form)
        try:
            save_settings(payload)
            flash("flash.saved", "success")
            return redirect(url_for("ui.settings_page"))
        except ApiError as exc:
            db.session.rollback()
            errors, values = exc.fields, payload
    jobs_recent = db.session.scalars(db.select(jobs.Job).where(jobs.Job.type == "backup.create")
                                     .order_by(jobs.Job.id.desc()).limit(5)).all()
    return render_template("admin/settings.html", values=values, errors=errors, backups=_backups(),
                           backup_jobs=jobs_recent, platform=platform_status()), (422 if errors else 200)


@ui.route("/settings/backup", methods=["POST"])
@require("settings.manage")
def backup_now():
    job, _ = jobs.enqueue("backup.create", {}, owner_id=current_user.id)
    audit.record("backup.requested", "backup", "", {"job_id": job.id})
    db.session.commit()
    flash("flash.job_queued", "success")
    return redirect(url_for("ui.job_detail", job_id=job.id))


@api.route("/settings")
@require("settings.manage")
def settings_api():
    return jsonify(get_settings())


@api.route("/settings", methods=["PATCH"])
@require("settings.manage")
def settings_update_api():
    current = get_settings()
    current.update(request.get_json(silent=True) or {})
    return jsonify(save_settings(current))


EXPORT_VERSION = 1


def export_config() -> dict:
    from app.modules.catalog import project_json, resource_json, runbook_json
    from app.modules.finance import budget_json
    from app.modules.integrations import integration_json
    from app.modules.operations import channel_json, monitor_json, schedule_json

    def strip(d: dict, *keys: str) -> dict:
        return {k: v for k, v in d.items() if k not in keys}

    return {
        "format": "operations-hub-config", "version": EXPORT_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "projects": [strip(project_json(p), "created_at", "updated_at") for p in db.session.scalars(db.select(Project))],
        "resources": [strip(resource_json(r), "created_at", "updated_at") for r in db.session.scalars(db.select(Resource))],
        "integrations": [strip(integration_json(i), "created_at", "updated_at", "last_test")
                         for i in db.session.scalars(db.select(Integration))],
        "monitors": [strip(monitor_json(m), "last_status", "last_checked_at", "consecutive_failures")
                     for m in db.session.scalars(db.select(Monitor))],
        "schedules": [strip(schedule_json(s), "next_run_at", "last_job_id", "created_at")
                      for s in db.session.scalars(db.select(Schedule))],
        "runbooks": [strip(runbook_json(r), "created_at", "updated_at") for r in db.session.scalars(db.select(Runbook))],
        "channels": [channel_json(c) for c in db.session.scalars(db.select(NotificationChannel))],
        "budgets": [strip(budget_json(b), "current_spend", "used_pct") for b in db.session.scalars(db.select(Budget))],
        "settings": get_settings(),
    }


IMPORT_SECTIONS = {"projects": 1000, "resources": 5000, "runbooks": 2000}


def _import_rows(data: dict, section: str) -> list[dict]:
    rows = data.get(section, [])
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ApiError("validation_error", "Validation failed", 422, fields={"file": "invalid_format"})
    if len(rows) > IMPORT_SECTIONS[section]:
        raise ApiError("validation_error", "Validation failed", 422, fields={"file": "too_large"})
    return rows


def import_config(data: dict) -> dict:
    """Insert projects, resources and runbooks that do not exist yet, in one transaction: either every
    row is imported or none is. Other sections of an export (integrations, monitors, schedules,
    channels, budgets, settings) are not imported, and secrets are never part of an export."""
    from app.modules.catalog import projects_spec, resources_spec, runbooks_spec

    if not isinstance(data, dict) or data.get("format") != "operations-hub-config":
        raise ApiError("invalid_format", "Not an Operations Hub config export", 422)
    sections = {name: _import_rows(data, name) for name in IMPORT_SECTIONS}
    created = {"projects": 0, "resources": 0, "runbooks": 0, "skipped": 0}
    slug_to_id: dict[str, int] = {}
    old_project_ids: dict[Any, str | None] = {}

    def map_project(old_id):
        slug = old_project_ids.get(old_id)
        return slug_to_id.get(slug) if slug else None

    section, index = "projects", 0
    try:
        for index, p in enumerate(sections["projects"]):  # noqa: B007 - read in the except handler
            old_project_ids[p.get("id")] = p.get("slug")
            existing = db.session.scalar(db.select(Project).where(Project.slug == p.get("slug")))
            if existing:
                slug_to_id[existing.slug] = existing.id
                created["skipped"] += 1
                continue
            obj = crud_create(projects_spec, {k: p.get(k) for k in ("name", "slug", "description", "status", "tags")},
                              commit=False)
            slug_to_id[obj.slug] = obj.id
            created["projects"] += 1
        section = "resources"
        for index, r in enumerate(sections["resources"]):  # noqa: B007 - read in the except handler
            if db.session.scalar(db.select(Resource).where(Resource.name == r.get("name"), Resource.kind == r.get("kind"))):
                created["skipped"] += 1
                continue
            payload = {k: r.get(k) for k in ("name", "kind", "environment", "status", "url", "tags", "notes")}
            payload["project_id"] = map_project(r.get("project_id"))
            crud_create(resources_spec, payload, commit=False)
            created["resources"] += 1
        section = "runbooks"
        for index, rb in enumerate(sections["runbooks"]):  # noqa: B007 - read in the except handler
            if db.session.scalar(db.select(Runbook).where(Runbook.title == rb.get("title"))):
                created["skipped"] += 1
                continue
            crud_create(runbooks_spec, {"title": rb.get("title"), "body": rb.get("body"), "tags": rb.get("tags"),
                                        "project_id": map_project(rb.get("project_id"))}, commit=False)
            created["runbooks"] += 1
    except ApiError as exc:
        db.session.rollback()
        raise ApiError(exc.code, f"Import failed at {section}[{index}]: nothing was imported", exc.status,
                       fields={f"{section}[{index}].{k}": v for k, v in (exc.fields or {}).items()} or None) from None
    audit.record("config.imported", "settings", "", created)
    db.session.commit()
    return created


@ui.route("/settings/export")
@require("export.config")
def config_export():
    audit.record("config.exported", "settings", "")
    db.session.commit()
    return Response(json.dumps(export_config(), indent=1, default=str), mimetype="application/json",
                    headers={"Content-Disposition": "attachment; filename=operations-hub-config.json"})


@ui.route("/settings/import", methods=["POST"])
@require("import.config")
def config_import():
    upload = request.files.get("file")
    if upload is None:
        raise ApiError("validation_error", "Validation failed", 422, fields={"file": "required"})
    raw = upload.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ApiError("validation_error", "Validation failed", 422, fields={"file": "too_large"})
    try:
        data = json.loads(raw)
    except ValueError:
        raise ApiError("validation_error", "Validation failed", 422, fields={"file": "invalid_json"}) from None
    result = import_config(data)
    flash("flash.imported", "success")
    session["import_result"] = result
    return redirect(url_for("ui.settings_page"))


@api.route("/config/export")
@require("export.config")
def config_export_api():
    return jsonify(export_config())
