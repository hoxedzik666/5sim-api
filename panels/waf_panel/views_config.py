"""Config-editing pages: Apps, Rules, Anti-DDoS, Config (versions and publishing).

Every POST builds a mutation of the newest config document and hands it to `drafts.propose`, which
validates it, classifies it (weakening -> owner + step-up), stores a new version and optionally a
publish request, and writes the audit event.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

import sqlalchemy as sa
from flask import abort, flash, redirect, render_template, request, url_for

from panels.common.auth import require
from panels.common.extensions import db
from panels.waf_panel import configdoc
from panels.waf_panel.drafts import (
    DraftError,
    current_doc,
    pending_request,
    preview_publish,
    propose,
    request_publish,
)
from panels.waf_panel.models import ConfigVersion, Event, PublishedSnapshot, PublishRequest
from panels.waf_panel.views import bp, flash_draft_error, utcnow

_RULE_ID = re.compile(r"^WAF-\d{4}$")
_REVIEWER = re.compile(r"^[\w .@-]{2,64}$")


def _lines(name: str, limit: int = 300) -> list[str]:
    raw = request.form.get(name, "")
    return [ln.strip() for ln in raw.splitlines() if ln.strip()][:limit]


def _opt_int(name: str) -> int | None | str:
    raw = request.form.get(name, "").strip()
    if raw == "":
        return None
    try:
        return int(raw)
    except ValueError:
        return "invalid"


def _save(mutate: Any, action: str, back: str, comment: str = "", always_stepup: bool = False) -> Any:
    try:
        res = propose(mutate, action, comment=comment, publish=request.form.get("publish") == "1",
                      always_stepup=always_stepup, stepup_code=request.form.get("stepup_code"))
    except DraftError as exc:
        db.session.rollback()
        flash_draft_error(exc)
        return redirect(back)
    db.session.commit()
    flash("flash.publish_requested" if res.publish_request else "flash.draft_saved", "success")
    if res.classification.weakening:
        flash("flash.weakening_saved", "warning")
    return redirect(back)


def _limits_from_form(app: dict[str, Any]) -> None:
    limits = dict(app.get("limits") or {})
    for key in configdoc.LIMITS:
        value = _opt_int(f"limit_{key}")
        if value == "invalid":
            raise DraftError("config.error.number")
        if value is None:
            limits.pop(key, None)
        else:
            limits[key] = value
    if limits:
        app["limits"] = limits
    else:
        app.pop("limits", None)


# ── Apps ─────────────────────────────────────────────────────────────────────────────────────────
@bp.route("/apps")
@require("viewer")
def apps() -> Any:
    doc = current_doc()
    return render_template("waf/apps.html", apps=doc["apps"]["apps"])


@bp.route("/apps/<app_id>", methods=["GET", "POST"])
@require("viewer")
def app_edit(app_id: str) -> Any:
    doc = current_doc()
    is_new = app_id == "new"
    app = {} if is_new else configdoc.find_app(doc, app_id)
    if app is None:
        abort(404)
    if request.method == "GET":
        return render_template("waf/app_edit.html", app=app, is_new=is_new, modes=configdoc.MODES,
                               planes=configdoc.PLANES,
                               profiles=configdoc.DECEPTION_PROFILES, rl_profiles=configdoc.RATELIMIT_PROFILES,
                               limits=configdoc.LIMITS)
    if not _has("operator"):
        abort(403)
    new_id = request.form.get("id", "").strip() if is_new else app_id
    back = url_for("waf.apps") if is_new else url_for("waf.app_edit", app_id=app_id)

    def mutate(d: dict[str, Any]) -> None:
        target: dict[str, Any] | None = {"id": new_id} if is_new else configdoc.find_app(d, app_id)
        if target is None:
            raise DraftError("config.error.invalid")
        if is_new:
            if new_id == "new" or configdoc.find_app(d, new_id):
                raise DraftError("apps.error.exists")
            d["apps"]["apps"].append(target)
        target["hosts"] = [h.lower() for h in _lines("hosts", 64)]
        target["upstream"] = request.form.get("upstream", "").strip()
        plane = request.form.get("plane", "")
        if plane and plane != "public":
            target["plane"] = plane       # validated by configdoc; any change is classified weakening
        else:
            target.pop("plane", None)     # absent = public (ADR-018)
        mode = request.form.get("mode", "")
        if mode:
            target["mode"] = mode
        else:
            target.pop("mode", None)
        for field in configdoc.PATH_FIELDS:
            values = _lines(field, configdoc.MAX_PATHS)
            if values:
                target[field] = values
            else:
                target.pop(field, None)
        for field in ("deception_profile", "ratelimit_profile"):
            value = request.form.get(field, "")
            if value:
                target[field] = value
            else:
                target.pop(field, None)
        target["llm"] = request.form.get("llm") == "1"
        target["fake_passwd"] = False  # D8
        allow = _lines("allowlist", configdoc.MAX_ALLOWLIST)
        if allow:
            target["allowlist"] = allow
        else:
            target.pop("allowlist", None)
        _limits_from_form(target)

    return _save(mutate, "apps.created" if is_new else "apps.updated", back, comment=f"app {new_id}")


def _has(role: str) -> bool:
    from panels.common.auth import has_role

    return has_role(role)


# ── Rules ────────────────────────────────────────────────────────────────────────────────────────
@bp.route("/rules")
@require("viewer")
def rules() -> Any:
    doc = current_doc()
    ev = Event.__table__
    week = utcnow().replace(microsecond=0)
    rule = sa.func.unnest(ev.c.rule_ids).label("rule")
    sub = sa.select(rule).where(ev.c.ts >= week - timedelta(days=7)).subquery()
    hits: dict[Any, int] = dict(db.session.execute(sa.select(sub.c.rule, sa.func.count()).group_by(sub.c.rule)).all())
    ruleset = doc.get("rules")
    return render_template("waf/rules.html", ruleset=ruleset, hits=hits, stages=configdoc.RULE_STAGES)


@bp.route("/rules/<rule_id>/stage", methods=["POST"])
@require("operator")
def rule_stage(rule_id: str) -> Any:
    stage = request.form.get("stage", "")
    if stage not in configdoc.RULE_STAGES or not _RULE_ID.match(rule_id):
        abort(400)
    reviewer = request.form.get("reviewed_by", "").strip()
    promote = stage == "validated"
    if promote and not _REVIEWER.match(reviewer):
        flash("rules.error.reviewer", "danger")
        return redirect(url_for("waf.rules"))

    def mutate(d: dict[str, Any]) -> None:
        r = configdoc.find_rule(d, rule_id)
        if r is None:
            raise DraftError("rules.error.unknown")
        if r.get("stage") == stage:
            raise DraftError("config.no_changes")
        r["stage"] = stage
        if promote:
            r["reviewed_by"] = reviewer

    # INFRA_V2 7.1: promotion needs reviewed_by and owner + step-up; demote/disable is weakening.
    return _save(mutate, f"rules.{stage}", url_for("waf.rules"), comment=f"{rule_id} -> {stage}", always_stepup=promote)


@bp.route("/rules/new", methods=["GET", "POST"])
@require("operator")
def rule_new() -> Any:
    doc = current_doc()
    if doc.get("rules") is None:
        flash("rules.error.no_ruleset", "danger")
        return redirect(url_for("waf.rules"))
    if request.method == "GET":
        return render_template("waf/rule_new.html", categories=configdoc.RULE_CATEGORIES, targets=configdoc.RULE_TARGETS,
                               operators=configdoc.RULE_OPERATORS, transforms=configdoc.RULE_TRANSFORMS,
                               prefill={"category": request.args.get("category", ""),
                                        "note": request.args.get("from", "")[:16]})
    rid = request.form.get("id", "").strip().upper()
    operator = request.form.get("operator", "")
    values = _lines("values", 100)
    score = _opt_int("score")

    def mutate(d: dict[str, Any]) -> None:
        if not _RULE_ID.match(rid) or configdoc.find_rule(d, rid):
            raise DraftError("rules.error.id")
        if not isinstance(score, int):
            raise DraftError("config.error.number")
        rule: dict[str, Any] = {
            "id": rid, "version": 1, "stage": "experimental", "category": request.form.get("category", ""),
            "description": request.form.get("description", "").strip()[:300],
            "targets": request.form.getlist("targets")[:8], "transforms": request.form.getlist("transforms")[:8],
            "operator": operator, "score": score,
        }
        if operator == "contains_any":
            rule["values"] = values
        else:
            rule["value"] = values[0] if values else ""
        d["rules"]["rules"].append(rule)

    return _save(mutate, "rules.created", url_for("waf.rules"), comment=f"new rule {rid}")


# ── Anti-DDoS ────────────────────────────────────────────────────────────────────────────────────
@bp.route("/ddos")
@require("viewer")
def ddos() -> Any:
    doc = current_doc()
    return render_template("waf/ddos.html", apps=doc["apps"]["apps"], settings=doc["settings"],
                           limits=configdoc.LIMITS, rl_profiles=configdoc.RATELIMIT_PROFILES)


@bp.route("/ddos/apps/<app_id>", methods=["POST"])
@require("operator")
def ddos_app(app_id: str) -> Any:
    def mutate(d: dict[str, Any]) -> None:
        app = configdoc.find_app(d, app_id)
        if app is None:
            raise DraftError("config.error.invalid")
        _limits_from_form(app)
        profile = request.form.get("ratelimit_profile", "")
        if profile:
            app["ratelimit_profile"] = profile

    return _save(mutate, "ddos.app_limits", url_for("waf.ddos"), comment=f"limits {app_id}")


@bp.route("/ddos/global", methods=["POST"])
@require("operator")
def ddos_global() -> Any:
    limit, window = _opt_int("grl_limit"), _opt_int("grl_window")

    def mutate(d: dict[str, Any]) -> None:
        s = d["settings"]
        s["under_attack"] = request.form.get("under_attack") == "1"
        s["tarpit"] = request.form.get("tarpit") == "1"
        if limit is None and window is None:
            s["global_ratelimit"] = None
        elif isinstance(limit, int) and isinstance(window, int):
            s["global_ratelimit"] = {"limit": limit, "window": window}
        else:
            raise DraftError("config.error.number")

    return _save(mutate, "ddos.global", url_for("waf.ddos"), comment="global anti-DDoS")


# ── Config versions and publishing ───────────────────────────────────────────────────────────────
@bp.route("/config")
@require("viewer")
def config() -> Any:
    latest, published, cls = preview_publish()
    versions = db.session.scalars(sa.select(ConfigVersion).order_by(ConfigVersion.id.desc()).limit(20)).all()
    requests_ = db.session.scalars(sa.select(PublishRequest).order_by(PublishRequest.id.desc()).limit(20)).all()
    snaps = db.session.scalars(sa.select(PublishedSnapshot).order_by(PublishedSnapshot.serial.desc()).limit(10)).all()
    return render_template("waf/config.html", latest=latest, published=published, cls=cls, versions=versions,
                           requests=requests_, snaps=snaps, pending=pending_request())


@bp.route("/config/publish", methods=["POST"])
@require("operator")
def config_publish() -> Any:
    try:
        request_publish(request.form.get("stepup_code"))
    except DraftError as exc:
        db.session.rollback()
        flash_draft_error(exc)
        return redirect(url_for("waf.config"))
    db.session.commit()
    flash("flash.publish_requested", "success")
    return redirect(url_for("waf.config"))
