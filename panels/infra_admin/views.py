"""Infra admin pages (INFRA_V2 7.2): Services (+ restart, D2), Resources, Networks, WireGuard,
Backups, Certificates. Onboarding pages are in `views_apps.py` on the same blueprint.

Data comes only from infra-status (`client.py`); when it is unreachable or answers with an error the
page renders with a generic banner and no data (never a 500). Values from containers and host files
are rendered as escaped text through the `inert` filter.
"""

from __future__ import annotations

import logging
from typing import Any

from flask import Blueprint, current_app, flash, g, redirect, render_template, request, url_for
from flask_login import current_user

from panels.common import audit, runtime
from panels.common.auth import consume_stepup, require
from panels.common.extensions import db
from panels.infra_admin import design, status
from panels.infra_admin.client import SERVICE_RE, Fetch, InfraStatusClient
from panels.infra_admin.onboarding import expected_networks

log = logging.getLogger("panels.infra_admin")
bp = Blueprint("infra", __name__)

#: infra-status refusal codes with their own message; anything else shows the generic one.
RESTART_ERRORS = frozenset({
    "restarts_disabled", "service_not_allowed", "unknown_service", "ambiguous_service", "docker_unavailable",
    "invalid_body", "invalid_service", "unauthorized", "unreachable", "timeout", "not_configured",
})


def client() -> InfraStatusClient:
    ext = current_app.extensions
    if "infra_status_client" not in ext:
        cfg = runtime.config()
        ext["infra_status_client"] = InfraStatusClient(cfg.infra_status_url, cfg.infra_status_token)
    return ext["infra_status_client"]


def fetch(path: str) -> Fetch:
    return client().get(path)


def _page(template: str, result: Fetch, **ctx: Any) -> Any:
    return render_template(template, status_error=result.error, **ctx)


# ── Services ─────────────────────────────────────────────────────────────────────────────────────
@bp.route("/")
@require("viewer")
def services() -> Any:
    result = fetch("/v1/containers")
    rows = status.containers(result.data) if result.ok else None
    if result.ok and rows is None:
        result = Fetch(error="invalid_response")
    groups = status.group_by_plane(rows or [])
    return _page("infra/services.html", result, groups=groups, now=status.now_ts(), restartable=design.RESTART_ALLOW,
                 total=len(rows or []))


@bp.route("/services/<service>/restart", methods=["POST"])
@require("owner")
def restart(service: str) -> Any:
    if not SERVICE_RE.match(service) or service not in design.RESTART_ALLOW:
        flash("infra.restart.not_allowed", "danger")
        return redirect(url_for("infra.services"))
    if request.form.get("confirm") != service:
        flash("infra.restart.confirm_required", "danger")
        return redirect(url_for("infra.services"))
    code = request.form.get("stepup_code", "").strip()
    # D2: the fresh code must be typed into this form; an open /stepup window is not enough.
    if not code or not consume_stepup("infra.restart", code):
        db.session.rollback()
        audit.record("infra.restart", f"service:{service}", None, {"service": service, "outcome": "stepup_failed"})
        db.session.commit()
        flash("stepup.required", "danger")
        return redirect(url_for("infra.services"))
    request_id = str(g.get("request_id", ""))
    # The consumed step-up and the attempt are committed before the call: a crash or timeout after
    # this point can never leave a restart without an audit row, and the code cannot be replayed.
    audit.record("infra.restart_requested", f"service:{service}", None, {"service": service})
    db.session.commit()
    actor = str(current_user.email)
    result = client().restart(service, actor=actor, request_id=request_id)
    audit.record("infra.restart", f"service:{service}", None,
                 {"service": service, "outcome": result.outcome, "http_status": result.status})
    db.session.commit()
    if result.ok:
        flash("infra.restart.done", "success")
    else:
        flash(f"infra.restart.error.{result.outcome}" if result.outcome in RESTART_ERRORS else "infra.restart.error.other",
              "danger")
        flash(f"{result.outcome} ({result.status or '—'})", "detail")
    return redirect(url_for("infra.services"))


# ── Resources ────────────────────────────────────────────────────────────────────────────────────
@bp.route("/resources")
@require("viewer")
def resources() -> Any:
    result = fetch("/v1/stats")
    rows = status.stats(result.data) if result.ok else None
    if result.ok and rows is None:
        result = Fetch(error="invalid_response")
    return _page("infra/resources.html", result, rows=rows or [], fmt_bytes=status.fmt_bytes)


# ── Networks ─────────────────────────────────────────────────────────────────────────────────────
@bp.route("/networks")
@require("viewer")
def networks() -> Any:
    result = fetch("/v1/networks")
    rows = status.networks(result.data) if result.ok else None
    if result.ok and rows is None:
        result = Fetch(error="invalid_response")
    project = runtime.config().compose_project
    views = design.drift(rows, expected_networks(), project) if rows is not None else []
    return _page("infra/networks.html", result, views=views, drift_count=sum(1 for v in views if v.drift))


# ── host status pages (/v1/host) ─────────────────────────────────────────────────────────────────
def _host(kind: str) -> tuple[Fetch, dict[str, Any] | None]:
    result = fetch("/v1/host")
    if result.ok and not isinstance(result.data, dict):
        return Fetch(error="invalid_response"), None
    return result, status.host_section(result.data, kind) if result.ok else None


@bp.route("/wireguard")
@require("viewer")
def wireguard() -> Any:
    result, section = _host("wireguard")
    now = status.now_ts()
    return _page("infra/wireguard.html", result, section=section, peers=status.wireguard(section, now),
                 stale=section is not None and status.stale(section, now), fmt_bytes=status.fmt_bytes,
                 fmt_duration=status.fmt_duration)


@bp.route("/backups")
@require("viewer")
def backups() -> Any:
    result, section = _host("backups")
    now = status.now_ts()
    view = status.backups(section, now)
    return _page("infra/backups.html", result, section=section, view=view, offsite=status.offsite(section, now),
                 stale=section is not None and status.stale(section, now), fmt_bytes=status.fmt_bytes,
                 fmt_duration=status.fmt_duration)


@bp.route("/certificates")
@require("viewer")
def certificates() -> Any:
    result, section = _host("certs")
    now = status.now_ts()
    return _page("infra/certs.html", result, section=section, certs=status.certs(section, now),
                 stale=section is not None and status.stale(section, now))


from panels.infra_admin import views_apps  # noqa: E402,F401 - registers the onboarding routes on bp
