"""First-run onboarding checklist (ADR-019 §2): shop identity, site, infrastructure, then finish.

State lives in the setting `platform.onboarding` = {"shop", "site", "infra", "completed_at"} (ISO times
or null). No row means "pending": migration 0012 writes a completed state for databases that already
had users, so only new installs (and a platform reset, which empties `app_settings`) see the checklist.

While it is pending, a signed-in user with `settings.manage` is redirected here from every HTML GET
page of the panel (`ui` blueprint); `/onboarding/*`, sign-in, setup, static, health, the JSON API and
the language switch are never redirected (they are other blueprints). Everyone else only gets
`onboarding_pending` in the template context for a banner. Panel process only: the shop process does
not register this blueprint.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import text

from app.common import audit
from app.common.auth import permissions_for, require
from app.common.errors import ApiError
from app.extensions import db
from app.models import AppSetting, SitePage
from app.modules import api, ui
from app.services import site

log = logging.getLogger(__name__)

bp = Blueprint("onboarding", __name__, url_prefix="/onboarding")

STATE_KEY = "platform.onboarding"
STEPS = ("shop", "site", "infra")
STATE_KEYS = (*STEPS, "completed_at")
SHOP_KEYS = ("shop.title", "shop.intro", "shop.contact_links", "shop.pgp_public_key", "ui.default_currency")
INFRA_CONFIRMATIONS = ("confirm_waf", "confirm_owners", "confirm_backups")
STEP_ENDPOINTS = {"shop": "onboarding.shop", "site": "onboarding.site_step", "infra": "onboarding.infra"}


# ── State ───────────────────────────────────────────────────────────────────
def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _normalise(value: Any) -> dict[str, str | None]:
    raw = value if isinstance(value, dict) else {}
    return {key: (raw.get(key) if isinstance(raw.get(key), str) else None) for key in STATE_KEYS}


def get_state() -> dict[str, str | None]:
    row = db.session.get(AppSetting, STATE_KEY)
    return _normalise(row.value if row is not None else None)


def is_pending() -> bool:
    return get_state()["completed_at"] is None


def _locked_state() -> tuple[AppSetting, dict[str, str | None]]:
    """The state row, locked for this transaction (created pending when missing)."""
    db.session.execute(text("INSERT INTO app_settings (key, value, updated_at) VALUES (:k, CAST(:v AS jsonb), now()) "
                            "ON CONFLICT (key) DO NOTHING"),
                       {"k": STATE_KEY, "v": '{"shop": null, "site": null, "infra": null, "completed_at": null}'})
    row = db.session.scalar(db.select(AppSetting).where(AppSetting.key == STATE_KEY).with_for_update()
                            .execution_options(populate_existing=True))
    assert row is not None
    return row, _normalise(row.value)


def complete_step(step: str) -> None:
    """Mark one step done (first completion time kept) and audit it. The caller commits."""
    row, state = _locked_state()
    if state[step] is None:
        state[step] = _now()
        row.value = state
        row.updated_at = datetime.now(timezone.utc)
    audit.record("onboarding.step_completed", "onboarding", step, {"step": step})


def complete_site_step_if_published() -> None:
    """Complete the site step only after at least one page has been published."""
    state = get_state()
    if state["completed_at"] is not None or state["site"] is not None:
        return
    published_page_id = db.session.scalar(db.select(SitePage.id).where(
        SitePage.published_at.is_not(None), SitePage.published_blocks.is_not(None)).limit(1))
    if published_page_id is not None:
        complete_step("site")


def steps_view(state: dict[str, str | None]) -> list[dict[str, Any]]:
    return [{"key": key, "done": state[key] is not None, "at": state[key], "url": url_for(STEP_ENDPOINTS[key]),
             "label_key": f"onboarding.step.{key}"} for key in STEPS]


# ── Redirect gate and banner ────────────────────────────────────────────────
@ui.before_request
def _onboarding_gate():
    """Panel HTML GET pages → /onboarding/ while it is pending, for users who can complete it."""
    if request.method != "GET" or not getattr(current_user, "is_authenticated", False):
        return None
    if current_user.must_change_password or "settings.manage" not in permissions_for(current_user):
        return None
    # The site step deliberately hands the owner into draft editing before they finish the rest of
    # onboarding. Keep the editor and its separate-tab preview available while the checklist is
    # pending; publishing remains an explicit, permission-checked POST in the site module.
    if request.endpoint in {"ui.site_builder", "ui.site_preview", "ui.site_pages_detail", "ui.site_theme"}:
        return None
    if request.accept_mimetypes and not request.accept_mimetypes.accept_html:
        return None  # a client that asked for something else than HTML (no Accept header counts as HTML)
    try:
        pending = is_pending()
    except Exception:  # the gate never takes the panel down (e.g. database not migrated yet)
        db.session.rollback()
        log.warning("onboarding: state unavailable, not redirecting")
        return None
    return redirect(url_for("onboarding.index")) if pending else None


@bp.app_context_processor
def _onboarding_banner():
    if not getattr(current_user, "is_authenticated", False) or request.path.startswith("/api/"):
        return {}

    def onboarding_pending() -> bool:
        try:
            return is_pending()
        except Exception:
            db.session.rollback()
            return False

    return {"onboarding_pending": onboarding_pending}


# ── Pages ───────────────────────────────────────────────────────────────────
def _checks() -> list[dict[str, str]]:
    from app.modules.setup import run_checks

    return run_checks()


@bp.route("/")
@require("settings.manage")
def index():
    state = get_state()
    checks = _checks()
    readiness_blocked = any(check.get("state") == "error" for check in checks)
    return render_template("onboarding/index.html", state=state, steps=steps_view(state), checks=checks,
                           can_finish=all(state[s] for s in STEPS) and not readiness_blocked,
                           readiness_blocked=readiness_blocked)


@bp.route("/shop", methods=["GET", "POST"])
@require("settings.manage")
def shop():
    from app.modules.admin import get_settings, save_settings, settings_form_payload

    current = get_settings()
    values = {key: current[key] for key in SHOP_KEYS}
    errors: dict[str, str] = {}
    if request.method == "POST":
        posted = {key: request.form.get(key, "") for key in SHOP_KEYS}
        # A title is the minimum shop identity needed before the public catalogue can be used.
        # Keep the value in the form, but do not persist or mark the step complete when it is blank.
        if not posted["shop.title"].strip():
            errors["shop.title"] = "required"
            values = posted
            return render_template("onboarding/shop.html", values=values, errors=errors,
                                   state=get_state()), 422
        try:
            save_settings(settings_form_payload(_Form(posted)))
            complete_step("shop")
            db.session.commit()
            flash("flash.onboarding_step_done", "success")
            return redirect(url_for("onboarding.index"))
        except ApiError as exc:
            db.session.rollback()
            errors, values = exc.fields, posted
            if errors.get("shop.pgp_public_key") == "pgp_private_key":
                values["shop.pgp_public_key"] = ""  # never echo a secret key back into the page
    return render_template("onboarding/shop.html", values=values, errors=errors, state=get_state()), \
        (422 if errors else 200)


class _Form:
    def __init__(self, data: dict[str, str]):
        self._data = data

    def getlist(self, key: str) -> list[str]:
        return [self._data[key]] if key in self._data else []


@bp.route("/site", methods=["GET", "POST"])
@require("settings.manage")
def site_step():
    from app.models import SitePage

    errors: dict[str, str] = {}
    values = {"template": request.form.get("template", "landing")}
    if request.method == "POST":
        template = values["template"]
        try:
            if not site.pages_exist():
                if template not in site.STARTER_TEMPLATES:
                    raise site.SiteError("site_unknown_template", 422)
                site.apply_starter(template, current_user.id)
            page = db.session.scalar(db.select(SitePage).order_by(
                SitePage.is_home.desc(), SitePage.nav_order, SitePage.id).limit(1))
            if page is None:
                raise site.SiteError("site_page_missing", 409)
            complete_site_step_if_published()
            db.session.commit()
            flash("flash.onboarding_site_opened", "success")
            return redirect(url_for("ui.site_builder", page_id=page.id))
        except site.SiteError as exc:
            db.session.rollback()
            errors = {"template": exc.code}
    pages = db.session.scalars(db.select(SitePage).order_by(SitePage.nav_order, SitePage.id)).all()
    return render_template("onboarding/site.html", values=values, errors=errors, pages=pages,
                           templates=site.STARTER_TEMPLATES, state=get_state()), (422 if errors else 200)


@bp.route("/infra", methods=["GET", "POST"])
@require("settings.manage")
def infra():
    errors: dict[str, str] = {}
    checks = _checks()
    if request.method == "POST":
        errors = {key: "required" for key in INFRA_CONFIRMATIONS if not request.form.get(key)}
        # These checks are re-run on submission; a stale page cannot mark the Hub ready after its
        # database, Redis, session key or encryption key has become unhealthy. WAF publication,
        # panel owners and backup/restore remain explicit operator attestations below.
        if any(check.get("state") == "error" for check in checks):
            errors["_form"] = "setup.security.blocking"
        if not errors:
            complete_step("infra")
            db.session.commit()
            flash("flash.onboarding_step_done", "success")
            return redirect(url_for("onboarding.index"))
    return render_template("onboarding/infra.html", checks=checks, errors=errors,
                           confirmations=INFRA_CONFIRMATIONS, values=request.form, state=get_state()), \
        (422 if errors else 200)


@bp.route("/finish", methods=["POST"])
@require("settings.manage")
def finish():
    row, state = _locked_state()
    missing = [s for s in STEPS if state[s] is None]
    if any(check.get("state") == "error" for check in _checks()):
        missing.append("infra")
    if missing:
        db.session.rollback()
        flash("flash.onboarding_incomplete", "error")
        return redirect(url_for("onboarding.index"))
    if state["completed_at"] is None:
        state["completed_at"] = _now()
        row.value = state
        row.updated_at = datetime.now(timezone.utc)
        audit.record("onboarding.completed", "onboarding", "", {})
    db.session.commit()
    flash("flash.onboarding_completed", "success")
    return redirect(url_for("ui.overview"))


# ── API ─────────────────────────────────────────────────────────────────────
@api.route("/onboarding")
@require("settings.manage")
def onboarding_api():
    state = get_state()
    return jsonify({**state, "pending": state["completed_at"] is None})
