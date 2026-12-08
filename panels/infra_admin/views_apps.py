"""Apps / onboarding pages (owner addition to INFRA_V2 7.2, within D1).

The owner records an onboarding request (owner + step-up), approves it (owner + step-up: the bundle
is rendered and frozen), downloads the reviewed bundle, deploys it outside the panel, and marks the
request applied. The panel never creates, starts or changes a container.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from flask import Response, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user

from panels.common import audit
from panels.common.auth import consume_stepup, require
from panels.common.extensions import db
from panels.common.models import utcnow
from panels.infra_admin import onboarding
from panels.infra_admin.models import OnboardingRequest
from panels.infra_admin.views import bp

FORM_DEFAULTS = {"app_id": "", "image": "", "port": "8000", "health_path": "/healthz", "hosts": "", "public_paths": "/",
                 "cpus": "0.50", "memory_mb": "256", "pids": "128", "needs_egress": "", "needs_database": ""}
FORM_FIELDS = tuple(FORM_DEFAULTS)


def _get(row_id: int) -> OnboardingRequest:
    row = db.session.get(OnboardingRequest, row_id)
    if row is None:
        abort(404)
    return row


def _list_page(form: dict[str, str], errors: dict[str, str], status: int = 200) -> Any:
    rows = db.session.scalars(sa.select(OnboardingRequest).order_by(OnboardingRequest.id.desc()).limit(200)).all()
    return render_template("infra/apps.html", rows=rows, form=form, errors=errors), status


@bp.route("/apps")
@require("viewer")
def apps() -> Any:
    return _list_page(dict(FORM_DEFAULTS), {})


@bp.route("/apps/new", methods=["POST"])
@require("owner")
def apps_create() -> Any:
    form = {k: str(request.form.get(k, ""))[:1024] for k in FORM_FIELDS}
    spec, errors = onboarding.validate(request.form)
    if spec is not None:
        errors = onboarding.conflicts(spec)
    slot = onboarding.free_slot() if not errors else None
    if not errors and slot is None:
        errors = {"app_id": "onboard.error.no_subnet"}
    if errors or spec is None or slot is None:
        return _list_page(form, errors, 422)
    if not consume_stepup("infra.onboard_create", request.form.get("stepup_code", "").strip() or None):
        db.session.rollback()
        flash("stepup.required", "danger")
        return _list_page(form, {}, 403)
    row = OnboardingRequest(
        created_by_id=current_user.id, created_by_label=str(current_user.email)[:254], app_id=spec.app_id,
        image=spec.image, port=spec.port, health_path=spec.health_path, hosts=list(spec.hosts),
        public_paths=list(spec.public_paths),
        needs_egress=spec.needs_egress, needs_database=spec.needs_database, cpu_milli=spec.cpu_milli,
        memory_mb=spec.memory_mb, pids=spec.pids, subnet_slot=slot, status="draft",
    )
    db.session.add(row)
    try:
        db.session.flush()
    except sa.exc.IntegrityError:  # a concurrent request took the id or the subnet block
        db.session.rollback()
        flash("onboard.error.conflict", "danger")
        return redirect(url_for("infra.apps"))
    audit.record("infra.onboard_created", f"onboarding:{row.id}", None, onboarding.view(row))
    db.session.commit()
    flash("onboard.flash.created", "success")
    return redirect(url_for("infra.apps_detail", row_id=row.id))


@bp.route("/apps/<int:row_id>")
@require("viewer")
def apps_detail(row_id: int) -> Any:
    row = _get(row_id)
    if row.bundle:
        files, frozen = dict(row.bundle), True
    else:  # draft (or cancelled draft): preview with the current generator
        files = onboarding.render_bundle(onboarding.Spec.of(row), row.subnet_slot, row.id, "(not approved yet)", "-")
        frozen = False
    nets = onboarding.app_networks(onboarding.Spec.of(row), row.subnet_slot)
    return render_template("infra/app_detail.html", row=row, files=files, frozen=frozen, nets=nets,
                           cpus=f"{row.cpu_milli / 1000:.2f}")


@bp.route("/apps/<int:row_id>/approve", methods=["POST"])
@require("owner")
def apps_approve(row_id: int) -> Any:
    row = _get(row_id)
    if row.status != "draft":
        flash("onboard.error.state", "danger")
        return redirect(url_for("infra.apps_detail", row_id=row.id))
    if not consume_stepup("infra.onboard_approve", request.form.get("stepup_code", "").strip() or None):
        db.session.rollback()
        flash("stepup.required", "danger")
        return redirect(url_for("infra.apps_detail", row_id=row.id))
    now = utcnow()
    who = str(current_user.email)[:254]
    files = onboarding.render_bundle(onboarding.Spec.of(row), row.subnet_slot, row.id, who,
                                     now.strftime("%Y-%m-%d %H:%M UTC"))
    digest = onboarding.bundle_digest(files)
    before = onboarding.view(row)
    if not onboarding.transition(row.id, ("draft",), {"status": "approved", "approved_at": now,
                                                      "approved_by_label": who, "bundle": files,
                                                      "bundle_sha256": digest}):
        db.session.rollback()
        flash("onboard.error.state", "danger")
        return redirect(url_for("infra.apps_detail", row_id=row.id))
    audit.record("infra.onboard_approved", f"onboarding:{row.id}", before,
                 {**before, "status": "approved", "bundle_sha256": digest})
    db.session.commit()
    flash("onboard.flash.approved", "success")
    return redirect(url_for("infra.apps_detail", row_id=row.id))


@bp.route("/apps/<int:row_id>/applied", methods=["POST"])
@require("owner")
def apps_applied(row_id: int) -> Any:
    row = _get(row_id)
    if request.form.get("confirm") != row.app_id:
        flash("onboard.error.confirm", "danger")
        return redirect(url_for("infra.apps_detail", row_id=row.id))
    before = onboarding.view(row)
    if not onboarding.transition(row.id, ("approved",), {"status": "applied", "applied_at": utcnow(),
                                                         "applied_by_label": str(current_user.email)[:254]}):
        db.session.rollback()
        flash("onboard.error.state", "danger")
        return redirect(url_for("infra.apps_detail", row_id=row.id))
    audit.record("infra.onboard_applied", f"onboarding:{row.id}", before,
                 {**before, "status": "applied", "bundle_sha256": row.bundle_sha256})
    db.session.commit()
    flash("onboard.flash.applied", "success")
    return redirect(url_for("infra.apps_detail", row_id=row.id))


@bp.route("/apps/<int:row_id>/cancel", methods=["POST"])
@require("owner")
def apps_cancel(row_id: int) -> Any:
    row = _get(row_id)
    before = onboarding.view(row)
    if not onboarding.transition(row.id, ("draft", "approved"), {"status": "cancelled", "cancelled_at": utcnow(),
                                                                 "cancelled_by_label": str(current_user.email)[:254]}):
        db.session.rollback()
        flash("onboard.error.state", "danger")
        return redirect(url_for("infra.apps_detail", row_id=row.id))
    audit.record("infra.onboard_cancelled", f"onboarding:{row.id}", before, {**before, "status": "cancelled"})
    db.session.commit()
    flash("onboard.flash.cancelled", "success")
    return redirect(url_for("infra.apps_detail", row_id=row.id))


@bp.route("/apps/<int:row_id>/bundle.zip")
@require("operator")
def apps_bundle(row_id: int) -> Any:
    row = _get(row_id)
    if row.status not in ("approved", "applied") or not row.bundle:
        abort(404)
    files = dict(row.bundle)
    if onboarding.bundle_digest(files) != row.bundle_sha256:  # stored bundle altered after approval
        abort(409)
    name = f"onboarding-{row.app_id}-{row.id}"
    body = onboarding.bundle_zip(files, name)
    resp = Response(body, mimetype="application/zip")
    resp.headers["Content-Disposition"] = f'attachment; filename="{name}.zip"'
    resp.headers["X-Bundle-SHA256"] = row.bundle_sha256 or ""
    return resp
