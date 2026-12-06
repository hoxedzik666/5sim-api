import logging
import re

from flask import current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import or_

from app.common import audit, crypto
from app.common.auth import require
from app.common.crud import Column, CrudSpec, Filter, FormField, ensure_exists, get_or_404, iso, money, register
from app.common.errors import ApiError
from app.common.validation import F, validate
from app.extensions import db
from app.jobs.core import enqueue, now
from app.jobs.core import serialize as job_json
from app.models import Integration, Job, NotificationChannel, Product, ProductAction, Project, SecretRef
from app.modules import api, options, ui
from app.services import providers

DIAGNOSTIC_JOB_TYPES = ("integration.test", "integration.send_test")


def secret_json(ref: SecretRef | None) -> dict:
    if ref is None:
        return {"set": False}
    return {"set": True, "hint": ref.hint, "version": ref.version, "rotated_at": iso(ref.rotated_at)}


def integration_json(i: Integration) -> dict:
    return {
        "id": i.id, "name": i.name, "provider": i.provider, "base_url": i.base_url, "health_path": i.health_path,
        "auth_type": i.auth_type, "auth_header": i.auth_header, "project_id": i.project_id, "status": i.status,
        "rate_limit_per_min": i.rate_limit_per_min, "cost_per_call": money(i.cost_per_call),
        "currency": i.currency, "notes": i.notes, "attributes": i.attributes or {},
        "secret": secret_json(i.secret),
        "last_test": {"at": iso(i.last_tested_at), "ok": i.last_test_ok, "message": i.last_test_message},
        "created_at": iso(i.created_at), "updated_at": iso(i.updated_at),
    }


def _store_secret(integration: Integration, value: str) -> None:
    ref = integration.secret
    if ref is None:
        ref = SecretRef(name=f"integration:{integration.name}"[:120], ciphertext=crypto.encrypt(value),
                        hint=crypto.hint(value, reveal_tail=integration.auth_type != "basic"), version=1,
                        created_by=current_user.id if current_user.is_authenticated else None)
        db.session.add(ref)
        db.session.flush()
        integration.secret_ref_id = ref.id
        integration.secret = ref
    else:
        ref.ciphertext = crypto.encrypt(value)
        ref.hint = crypto.hint(value, reveal_tail=integration.auth_type != "basic")
        ref.version += 1
        ref.rotated_at = now()


TARGET_FIELDS = ("provider", "base_url", "auth_type", "auth_header")


def _before_save(obj: Integration, data: dict, is_new: bool) -> None:
    ensure_exists(Project, data.get("project_id"), "project_id")
    provider = data.get("provider", obj.provider)
    # One save path for the panel form and for POST /api/v1/integrations, so the per-provider cap is
    # enforced for both. Existing rows above the cap keep working: only creating more is refused.
    if is_new and providers.get(provider) is not None:
        existing = int(db.session.scalar(
            db.select(db.func.count()).select_from(Integration).where(Integration.provider == provider)) or 0)
        if existing >= providers.MAX_PER_PROVIDER:
            raise ApiError("provider_limit", f"At most {providers.MAX_PER_PROVIDER} configurations per provider",
                           409, fields={"provider": "provider_limit"})
    meta = providers.get(provider)
    if meta is not None:
        # Fixed endpoints come from the catalog, not from the form: the owner cannot mistype them.
        for key, value in meta.defaults.items():
            data[key] = value
    errors = {}
    if provider == "generic_rest":
        if data.get("auth_type") == "telegram_bot":
            errors["auth_type"] = "invalid_choice"
        if not (data.get("base_url") or obj.base_url):
            errors["base_url"] = "required"
        if data.get("auth_type") == "header" and not (data.get("auth_header") or obj.auth_header):
            errors["auth_header"] = "required"
    secret = data.pop("secret", None)
    needs_secret = data.get("auth_type", obj.auth_type) not in (None, "none")
    if is_new and needs_secret and not secret:
        errors["secret"] = "required"
    if not is_new and obj.secret_ref_id is not None and not secret:
        # Never send a stored secret to a new destination: changing where or how it is sent
        # requires entering the secret again (prevents exfiltration by editing base_url).
        for key in TARGET_FIELDS:
            if key in data and (data[key] or None) != (getattr(obj, key) or None):
                errors["secret"] = "required_on_target_change"
                break
    if errors:
        raise ApiError("validation_error", "Validation failed", 422, fields=errors)
    obj._pending_secret = secret  # type: ignore[attr-defined]


def _after_save(obj: Integration, data: dict, is_new: bool) -> None:
    secret = getattr(obj, "_pending_secret", None)
    if secret:
        _store_secret(obj, secret)
        if not is_new:
            audit.record("integration.secret_rotated", "integration", obj.id, {"version": obj.secret.version if obj.secret else 1})


def _filters(query, args):
    if args.get("q"):
        term = f"%{args['q'][:80]}%"
        query = query.where(or_(Integration.name.ilike(term), Integration.base_url.ilike(term)))
    for key, col in (("provider", Integration.provider), ("status", Integration.status)):
        if args.get(key):
            query = query.where(col == args[key])
    if args.get("project_id", "").isdigit():
        query = query.where(Integration.project_id == int(args["project_id"]))
    return query


def _before_delete(obj: Integration) -> None:
    if obj.secret is not None:
        db.session.delete(obj.secret)


def _detail(i: Integration) -> dict:
    """Detail context: diagnostics, the catalog entry and everything that depends on this row.

    "Used in" answers the question the owner actually has before editing or deleting a connection.
    """
    return {
        "jobs": db.session.scalars(db.select(Job).where(Job.type.in_(DIAGNOSTIC_JOB_TYPES),
                                                        Job.params["integration_id"].astext == str(i.id))
                                   .order_by(Job.id.desc()).limit(10)).all(),
        "provider_meta": providers.get(i.provider),
        "used_by_actions": db.session.scalars(
            db.select(ProductAction).where(ProductAction.integration_id == i.id)
            .order_by(ProductAction.product_id, ProductAction.position)).all(),
        "used_by_channels": db.session.scalars(
            db.select(NotificationChannel).where(NotificationChannel.integration_id == i.id)
            .order_by(NotificationChannel.name)).all(),
    }


integrations_spec = CrudSpec(
    name="integrations", model=Integration, write_perm="integrations.write",
    schema={
        "name": F("str", required=True, max_len=120),
        "provider": F("str", required=True, choices=options.PROVIDERS),
        "base_url": F("url", default=""),
        "health_path": F("path", default=""),
        "auth_type": F("str", choices=options.AUTH_TYPES, default="none"),
        "auth_header": F("header", default=""),
        "secret": F("str", max_len=4000),
        "project_id": F("id"),
        "status": F("str", choices=options.STATUSES, default="active"),
        "rate_limit_per_min": F("int", min_value=1, max_value=100000),
        "cost_per_call": F("decimal", min_value=0, max_value=1000),
        "currency": F("currency", default="USD"),
        "notes": F("text", max_len=4000, default=""),
    },
    form=[FormField("name"), FormField("provider", "select", options.enum(options.PROVIDERS, "provider"), translate_options=True),
          FormField("base_url", "url", help=True), FormField("health_path", help=True),
          FormField("auth_type", "select", options.enum(options.AUTH_TYPES, "auth"), translate_options=True),
          FormField("auth_header", help=True), FormField("secret", "password", help=True),
          FormField("project_id", "select", options.projects),
          FormField("status", "select", options.enum(options.STATUSES, "status"), translate_options=True),
          FormField("rate_limit_per_min", "number"), FormField("cost_per_call", "number", help=True),
          FormField("currency"), FormField("notes", "textarea")],
    columns=[Column("name", "link"), Column("provider", "enum:provider"), Column("project", "ref"),
             Column("status", "status"), Column("last_test_ok", "test"), Column("last_tested_at", "datetime")],
    filters=[Filter("q"), Filter("provider", options.enum(options.PROVIDERS, "provider"), True),
             Filter("status", options.enum(options.STATUSES, "status"), True), Filter("project_id", options.projects)],
    apply_filters=_filters, order_by=Integration.name, serialize=integration_json,
    before_save=_before_save, after_save=_after_save, before_delete=_before_delete,
    detail_template="integrations/detail.html", detail_context=_detail,
)
register(ui, api, integrations_spec)


def _queue_test(integration: Integration, job_type: str = "integration.test"):
    job, _ = enqueue(job_type, {"integration_id": integration.id}, owner_id=current_user.id)
    audit.record(f"{job_type}.requested", "integration", integration.id, {"job_id": job.id})
    db.session.commit()
    return job


@ui.route("/integrations/<int:obj_id>/test", methods=["POST"])
@require("integrations.test")
def integration_test_page(obj_id: int):
    job = _queue_test(get_or_404(integrations_spec, obj_id))
    flash("flash.job_queued", "success")
    return redirect(url_for("ui.job_detail", job_id=job.id))


@api.route("/integrations/<int:obj_id>/test", methods=["POST"])
@require("integrations.test")
def integration_test_api(obj_id: int):
    job = _queue_test(get_or_404(integrations_spec, obj_id))
    return jsonify(job_json(job)), 202


SEND_TEST_SCHEMA = {"chat_id": F("str", max_len=64, default=""), "path": F("path", default="")}


def _queue_send_test(integration: Integration, payload: dict) -> Job:
    """Queue `integration.send_test`: a real Telegram message, or a signed `test.ping` webhook."""
    data = validate({k: payload.get(k) for k in SEND_TEST_SCHEMA if payload.get(k) is not None}, SEND_TEST_SCHEMA)
    params: dict = {"integration_id": integration.id}
    if integration.provider == "telegram_bot":
        chat_id = data.get("chat_id") or str((integration.attributes or {}).get("default_chat_id") or "").strip()
        if not chat_id:
            raise ApiError("validation_error", "Validation failed", 422, fields={"chat_id": "required"})
        params["chat_id"] = chat_id
    elif integration.provider == "generic_rest":
        params["path"] = data.get("path") or ""
    else:
        raise ApiError("not_supported", "This integration cannot send a test message", 409)
    job, _ = enqueue("integration.send_test", params, owner_id=current_user.id)
    audit.record("integration.send_test.requested", "integration", integration.id, {"job_id": job.id})
    db.session.commit()
    return job


@ui.route("/integrations/<int:obj_id>/send-test", methods=["POST"])
@require("integrations.test")
def integration_send_test_page(obj_id: int):
    integration = get_or_404(integrations_spec, obj_id)
    try:
        job = _queue_send_test(integration, request.form.to_dict())
    except ApiError as exc:
        if exc.status not in (409, 422):
            raise
        db.session.rollback()
        if exc.status == 409:
            flash(f"flash.{exc.code}", "error")
        else:
            flash("flash.send_test_chat_required" if "chat_id" in exc.fields else "flash.validation_failed", "error")
        return redirect(url_for("ui.integrations_detail", obj_id=obj_id))
    flash("flash.job_queued", "success")
    return redirect(url_for("ui.job_detail", job_id=job.id))


@api.route("/integrations/<int:obj_id>/send-test", methods=["POST"])
@require("integrations.test")
def integration_send_test_api(obj_id: int):
    body = request.get_json(silent=True)
    job = _queue_send_test(get_or_404(integrations_spec, obj_id), body if isinstance(body, dict) else {})
    return jsonify(job_json(job)), 202


def _rotate(integration: Integration, payload: dict) -> None:
    data = validate(payload, {"secret": F("str", required=True, max_len=4000)})
    _store_secret(integration, data["secret"])
    audit.record("integration.secret_rotated", "integration", integration.id,
                 {"version": integration.secret.version if integration.secret else 1})
    db.session.commit()


@ui.route("/integrations/<int:obj_id>/rotate", methods=["GET", "POST"])
@require("integrations.write")
def integration_rotate_page(obj_id: int):
    integration = get_or_404(integrations_spec, obj_id)
    errors = {}
    if request.method == "POST":
        try:
            _rotate(integration, request.form)
            flash("flash.secret_rotated", "success")
            return redirect(url_for("ui.integrations_detail", obj_id=obj_id))
        except ApiError as exc:
            errors = exc.fields
    return render_template("integrations/rotate.html", obj=integration, errors=errors), (422 if errors else 200)


@api.route("/integrations/<int:obj_id>/rotate-secret", methods=["POST"])
@require("integrations.write")
def integration_rotate_api(obj_id: int):
    integration = get_or_404(integrations_spec, obj_id)
    _rotate(integration, request.get_json(silent=True) or {})
    return jsonify(integration_json(integration))


# ── One configuration surface: /settings/integrations ────────────────────────
# Composition only. Providers, connections, actions, tools and diagnostics all keep their own
# routes and CRUD specs; this page gathers them so the operator has one place to look.

#: Environment-backed settings. A masked key is reported as set / not set only: its value is a
#: credential or a server path and never reaches the browser.
CONFIG_KEYS = (
    ("PUBLIC_BASE_URL", False),
    ("OUTBOUND_TIMEOUT_SEC", False),
    ("SESSIONS_DIR", True),
    ("APP_ENCRYPTION_KEY", True),
    ("FIVESIM_API_KEY", True),
    ("TELEGRAM_API_ID", True),
    ("TELEGRAM_API_HASH", True),
)


def integration_settings_context() -> dict:
    """Context for the consolidated page: no new storage and no duplicated business logic."""
    connections = db.session.scalars(db.select(Integration).order_by(Integration.name)).all()
    actions = db.session.scalars(
        db.select(ProductAction).order_by(ProductAction.product_id, ProductAction.position, ProductAction.id)).all()
    config = [{"key": key, "masked": masked,
               "set": bool(current_app.config.get(key)),
               "value": "" if masked else str(current_app.config.get(key) or "")}
              for key, masked in CONFIG_KEYS]
    return {
        "providers": providers.grid(),
        "over_limit": providers.over_limit(),
        "max_per_provider": providers.MAX_PER_PROVIDER,
        "connections": connections,
        "actions": actions,
        "products": db.session.scalars(db.select(Product).order_by(Product.name)).all(),
        "config": config,
        "diagnostics": db.session.scalars(db.select(Job).where(Job.type.in_(DIAGNOSTIC_JOB_TYPES))
                                          .order_by(Job.id.desc()).limit(10)).all(),
    }


@ui.route("/settings/integrations")
@require("integrations.write")
def integration_settings_page():
    return render_template("integrations/settings.html", **integration_settings_context())


# ── Projects: the scope an integration is bound to ───────────────────────────
# Deliberately minimal (name, slug, status, description). The Operations Hub project module with
# resources, runbooks and budgets is gone (migration 0007); what remains is the binding target the
# owner needs when one hub serves more than one shop.

DEFAULT_PROJECT_SLUG = "5sim-api"


def project_json(p: Project) -> dict:
    return {"id": p.id, "name": p.name, "slug": p.slug, "status": p.status,
            "description": p.description,
            "created_at": iso(p.created_at), "updated_at": iso(p.updated_at)}


def _project_filters(query, args):
    if args.get("q"):
        term = f"%{args['q'][:80]}%"
        query = query.where(or_(Project.name.ilike(term), Project.slug.ilike(term)))
    if args.get("status"):
        query = query.where(Project.status == args["status"])
    return query


def _project_before_delete(obj: Project) -> None:
    """A project in use is not deleted silently: the owner moves the integrations first."""
    used = db.session.scalar(db.select(db.func.count()).select_from(Integration)
                             .where(Integration.project_id == obj.id)) or 0
    if used:
        raise ApiError("project_in_use", "Move or delete the integrations in this project first", 409,
                       fields={"_form": "project_in_use"})


def _project_detail(p: Project) -> dict:
    return {"connections": db.session.scalars(
        db.select(Integration).where(Integration.project_id == p.id).order_by(Integration.name)).all()}


projects_spec = CrudSpec(
    name="projects", model=Project, write_perm="projects.write",
    schema={
        "name": F("str", required=True, max_len=120),
        "slug": F("slug", required=True, max_len=80),
        "description": F("text", max_len=2000, default=""),
        "status": F("str", choices=options.STATUSES, default="active"),
    },
    form=[FormField("name"), FormField("slug", help=True),
          FormField("status", "select", options.enum(options.STATUSES, "status"), translate_options=True),
          FormField("description", "textarea")],
    columns=[Column("name", "link"), Column("slug"), Column("status", "status"),
             Column("created_at", "datetime")],
    filters=[Filter("q"), Filter("status", options.enum(options.STATUSES, "status"), True)],
    apply_filters=_project_filters, order_by=Project.name, serialize=project_json,
    before_delete=_project_before_delete,
    detail_template="integrations/project_detail.html", detail_context=_project_detail,
)
register(ui, api, projects_spec)


# ── 5SIM catalog: countries and operators browser ────────────────────────────

_catalog_log = logging.getLogger(__name__ + ".catalog")

_COUNTRY_SLUG_RE = re.compile(r"^[a-z]{2,40}$")


def _catalog_countries() -> tuple[list[dict], str | None]:
    """Fetch and sort the 5SIM country list. Returns (countries, error_key)."""
    from app.services import fivesim
    try:
        raw = fivesim.guest_countries()
    except Exception as exc:
        _catalog_log.warning("5sim guest/countries failed: %s", exc)
        return [], "fivesim.catalog.error.countries"
    countries = sorted(
        [
            {"slug": slug, "name": data.get("text_en") or slug.replace("_", " ").title(),
             "prefix": data.get("prefix") or "", "iso": data.get("iso") or ""}
            for slug, data in raw.items()
            if isinstance(data, dict)
        ],
        key=lambda c: c["name"],
    )
    return countries, None


def _catalog_operators(country: str) -> tuple[list[dict], str | None]:
    """Fetch operators + products for *country*. Returns (operators, error_key)."""
    from app.services import fivesim
    try:
        raw = fivesim.guest_operators(country)
    except Exception as exc:
        _catalog_log.warning("5sim guest/operators/%s failed: %s", country, exc)
        return [], "fivesim.catalog.error.operators"
    if not isinstance(raw, dict):
        return [], "fivesim.catalog.error.operators"
    operators = []
    for op_slug, op_data in sorted(raw.items()):
        if not isinstance(op_data, dict):
            continue
        products_raw = op_data.get("products") or {}
        products = sorted(
            [
                {"name": p_name, "qty": int(p.get("Qty") or 0), "price": float(p.get("Price") or 0)}
                for p_name, p in products_raw.items()
                if isinstance(p, dict)
            ],
            key=lambda p: p["name"],
        )
        operators.append({"slug": op_slug, "products": products})
    return operators, None


@ui.route("/settings/integrations/fivesim/catalog")
@require("integrations.write")
def fivesim_catalog_page():
    countries, countries_error = _catalog_countries()
    country = request.args.get("country", "").strip().lower()
    if country and not _COUNTRY_SLUG_RE.match(country):
        country = ""
    operators: list[dict] = []
    operators_error: str | None = None
    country_name = country
    if country:
        operators, operators_error = _catalog_operators(country)
        for c in countries:
            if c["slug"] == country:
                country_name = c["name"]
                break
    return render_template(
        "integrations/fivesim_catalog.html",
        countries=countries, country=country, country_name=country_name,
        operators=operators,
        error=countries_error or operators_error,
    )


@api.route("/fivesim/operators/<country>")
@require("integrations.write")
def fivesim_operators_api(country: str):
    if not _COUNTRY_SLUG_RE.match(country):
        return jsonify({"error": "invalid_country"}), 400
    operators, error = _catalog_operators(country)
    if error:
        return jsonify({"error": error}), 502
    return jsonify({"operators": operators})
