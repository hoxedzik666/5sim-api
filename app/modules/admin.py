import csv
import io
import json
import os
import secrets as pysecrets
from datetime import datetime, timedelta, timezone

from flask import Response, current_app, flash, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user, logout_user

from app.common import audit, crypto, ratelimit
from app.common.auth import ROLES, hash_password, mark_step, permissions_for, require, role, totp_match_step, verify_password
from app.common.crud import iso
from app.common.errors import ApiError, not_found
from app.common.exports import csv_safe
from app.common.validation import F, validate
from app.extensions import db
from app.jobs import core as jobs
from app.models import AppSetting, AuditEvent, Integration, Project, Schedule, User
from app.modules import api, ui
from app.services.site import DEFAULT_THEME as SITE_DEFAULT_THEME
from app.services.site import THEME_PRESETS as SITE_THEME_PRESETS

SETTINGS_SCHEMA = {
    "retention.jobs_days": F("int", min_value=1, max_value=3650, default=90),
    "retention.delivered_secret_days": F("int", min_value=1, max_value=365, default=14),
    # Resolved notifications are pruned by `maintenance.prune`; open ones are always kept.
    "retention.alerts_days": F("int", min_value=1, max_value=3650, default=30),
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
    # Client Hub (stage 7) → app/services/shop.py. Public texts only: the PGP field takes a PUBLIC
    # key (save_settings refuses a private one); none of these is a secret.
    "shop.title": F("str", max_len=80, default=""),
    "shop.intro": F("text", max_len=1000, default=""),
    "shop.contact_links": F("text", max_len=2000, default=""),
    "shop.pgp_public_key": F("text", max_len=20000, default=""),
    # Site builder (ADR-019) → app/services/site.py public_settings(); edited on /site/theme. The theme
    # is a CSS class preset (no owner CSS: CSP style-src 'self').
    "site.theme": F("str", choices=SITE_THEME_PRESETS, default=SITE_DEFAULT_THEME),
    "site.brand_name": F("str", max_len=60, default=""),
    "site.footer_text": F("text", max_len=500, default=""),
}
# Settings kept in `app_settings` but outside SETTINGS_SCHEMA (not in get_settings(), so
# save_settings() never overwrites them): `platform.onboarding` belongs to app/modules/onboarding.py,
# the XMR rate to the `price.refresh` job.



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
    if "shop.pgp_public_key" in data:
        from app.services import shop

        key = shop.normalize_key(data["shop.pgp_public_key"])
        if key:
            try:
                shop.pgp_public_key_info(key)
            except ValueError as exc:
                raise ApiError("validation_error", "Validation failed", 422,
                               fields={"shop.pgp_public_key": str(exc)}) from None
        data["shop.pgp_public_key"] = key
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
    from app.services import fivesim, tg_sessions

    cfg = current_app.config
    try:
        sessions_ok = os.access(tg_sessions.sessions_dir(cfg), os.W_OK)
    except Exception:
        sessions_ok = False
    return [
        {"key": "sessions_dir_writable", "ok": bool(sessions_ok)},
        {"key": "encryption_key_set", "ok": bool(cfg.get("APP_ENCRYPTION_KEY"))},
        # Either source counts: a `fivesim` integration in Settings, or the FIVESIM_API_KEY variable.
        {"key": "fivesim_key_set", "ok": bool(fivesim.resolve_api_key())},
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
            errors, values = exc.fields, dict(payload)
            if errors.get("shop.pgp_public_key") == "pgp_private_key":
                values["shop.pgp_public_key"] = ""  # never echo a secret key back into the page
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


# ── Platform reset (stage 8, ADR-013) ───────────────────────────────────────
RESET_MAX_ATTEMPTS = 5  # form posts per account per window, counted before checking (fail closed)
RESET_WINDOW_SEC = 900


def _reset_checks(form, user: User) -> dict[str, str]:
    """Every condition of the reset form; field → i18n error code. Empty means all passed.

    The TOTP step is only consumed (replay protection) once everything else matched, so a typo in the
    phrase does not burn the owner's current code.
    """
    from app.services import platform_reset

    errors: dict[str, str] = {}
    if not verify_password(user, form.get("password", "")):
        errors["password"] = "reset_wrong_password"
    if (form.get("phrase") or "").strip() != platform_reset.installation_name():
        errors["phrase"] = "reset_phrase_mismatch"
    if form.get("understand") != "1":
        errors["understand"] = "required"
    step = None
    try:
        secret = crypto.decrypt(user.mfa_secret_enc or "") if user.mfa_secret_enc else ""
    except crypto.InvalidToken:
        secret = ""
    if secret:
        step = totp_match_step(secret, (form.get("code") or "").replace(" ", ""))
    if step is None:
        errors["code"] = "reset_wrong_code"
    if not errors and step is not None and not mark_step(user, step):
        errors["code"] = "reset_code_used"
    return errors


@ui.route("/settings/reset", methods=["GET", "POST"])
@require("settings.manage")
def platform_reset_page():
    """Danger zone: wipe the hub's data, keep only the signed-in account (with a backup first)."""
    from app.services import platform_reset

    user = db.session.get(User, current_user.id)
    assert user is not None
    errors: dict[str, str] = {}
    status = 200
    busy = platform_reset.busy_reason()
    if request.method == "POST":
        try:
            allowed = ratelimit.hit(f"reset:{user.id}", limit=RESET_MAX_ATTEMPTS, window=RESET_WINDOW_SEC)
        except ratelimit.LimiterUnavailable:
            allowed, errors["form"], status = False, "reset_unavailable", 503
        if allowed and not errors:
            if busy:
                errors["form"], status = busy, 409
            else:
                errors = _reset_checks(request.form, user)
                status = 422 if errors else 200
                if errors:  # field names only, never what was typed
                    audit.record("platform.reset_denied", "platform", "", {"failed": sorted(errors)})
                    db.session.commit()
        elif not errors:
            errors["form"], status = "reset_locked", 429
        if not errors:
            expected = platform_reset.preview(user)  # what the backup is about to contain
            db.session.commit()  # the consumed TOTP step stays consumed whatever happens next
            job, _ = jobs.create_job("backup.create", {"reason": "platform_reset"}, owner_id=user.id)
            db.session.commit()
            jobs.run_job(job.id)  # synchronously: no backup, no reset
            db.session.expire_all()
            backup = db.session.get(jobs.Job, job.id)
            if backup is None or backup.status != "succeeded":
                audit.record("platform.reset_aborted", "platform", "", {"reason": "backup_failed", "job_id": job.id})
                db.session.commit()
                errors["form"], status = "reset_backup_failed", 500
            else:
                backup_file = str((backup.result or {}).get("file", ""))
                user = db.session.get(User, current_user.id)
                assert user is not None
                try:
                    counts = platform_reset.reset_platform(user, backup_file, expected)
                    audit.record("platform.reset", "platform", "", platform_reset.audit_details(backup_file, counts),
                                 actor=user)
                    db.session.commit()
                except platform_reset.ResetBusy as exc:  # work started or data changed during the backup
                    db.session.rollback()
                    audit.record("platform.reset_aborted", "platform", "", {"reason": exc.reason, "backup": backup_file})
                    db.session.commit()
                    errors["form"], status = exc.reason, 409
                except Exception:
                    db.session.rollback()
                    raise
                if not errors:
                    ratelimit.clear(f"reset:{user.id}")
                    logout_user()
                    session.clear()
                    flash("flash.platform_reset", "success")
                    return redirect(url_for("auth.login"))
        busy = platform_reset.busy_reason()
    last = db.session.get(AppSetting, platform_reset.LAST_RESET_KEY)
    return render_template("admin/reset.html", counts=platform_reset.preview(user), errors=errors, busy=busy,
                           phrase=platform_reset.installation_name(), last_reset=last.value if last else None,
                           has_mfa=bool(user.mfa_secret_enc)), status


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


def project_json(p: Project) -> dict:
    return {"id": p.id, "name": p.name, "slug": p.slug, "description": p.description, "status": p.status,
            "tags": list(p.tags or []), "owner_id": p.owner_id}


def export_config() -> dict:
    """Configuration of the surviving modules; secrets are never part of an export."""
    from app.modules.integrations import integration_json
    from app.modules.operations import schedule_json

    def strip(d: dict, *keys: str) -> dict:
        return {k: v for k, v in d.items() if k not in keys}

    return {
        "format": "delivery-hub-config", "version": EXPORT_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "projects": [project_json(p) for p in db.session.scalars(db.select(Project))],
        "integrations": [strip(integration_json(i), "created_at", "updated_at", "last_test")
                         for i in db.session.scalars(db.select(Integration))],
        "schedules": [strip(schedule_json(s), "next_run_at", "last_job_id", "created_at")
                      for s in db.session.scalars(db.select(Schedule))],
        "settings": get_settings(),
    }


MAX_IMPORT_PROJECTS = 1000
PROJECT_IMPORT_SCHEMA = {
    "name": F("str", required=True, max_len=120),
    "slug": F("slug", required=True),
    "description": F("text", max_len=4000, default=""),
    "status": F("str", choices=("active", "paused", "deprecated", "archived"), default="active"),
    "tags": F("tags"),
}


def _import_rows(data: dict) -> list[dict]:
    rows = data.get("projects", [])
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ApiError("validation_error", "Validation failed", 422, fields={"file": "invalid_format"})
    if len(rows) > MAX_IMPORT_PROJECTS:
        raise ApiError("validation_error", "Validation failed", 422, fields={"file": "too_large"})
    return rows


def import_config(data: dict) -> dict:
    """Insert the projects that do not exist yet, in one transaction: either every row is imported or
    none is. The other sections of an export (integrations, schedules, settings) are not imported."""
    if not isinstance(data, dict) or data.get("format") not in ("delivery-hub-config", "operations-hub-config"):
        raise ApiError("invalid_format", "Not a Delivery Hub config export", 422)
    rows = _import_rows(data)
    created = {"projects": 0, "skipped": 0}
    index = 0
    try:
        for index, row in enumerate(rows):  # noqa: B007 - read in the except handler
            clean = validate(row, PROJECT_IMPORT_SCHEMA)
            if db.session.scalar(db.select(Project).where(Project.slug == clean["slug"])):
                created["skipped"] += 1
                continue
            db.session.add(Project(created_by=current_user.id, **clean))
            db.session.flush()
            created["projects"] += 1
    except ApiError as exc:
        db.session.rollback()
        raise ApiError(exc.code, f"Import failed at projects[{index}]: nothing was imported", exc.status,
                       fields={f"projects[{index}].{k}": v for k, v in (exc.fields or {}).items()} or None) from None
    audit.record("config.imported", "settings", "", created)
    db.session.commit()
    return created


@ui.route("/settings/export")
@require("export.config")
def config_export():
    audit.record("config.exported", "settings", "")
    db.session.commit()
    return Response(json.dumps(export_config(), indent=1, default=str), mimetype="application/json",
                    headers={"Content-Disposition": "attachment; filename=delivery-hub-config.json"})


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
