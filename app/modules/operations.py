from datetime import timedelta

from flask import abort, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user

from app.common import audit
from app.common.auth import can, require
from app.common.crud import Column, CrudSpec, FormField, ensure_exists, get_or_404, iso, paginate, register
from app.common.errors import ApiError, not_found
from app.common.validation import F, validate
from app.extensions import db
from app.jobs import core as jobs
from app.jobs.handlers import open_alert  # noqa: F401  (handlers register on import)
from app.models import Alert, Integration, Job, Monitor, MonitorCheck, NotificationChannel, Project, Schedule
from app.modules import api, options, ui

JOB_STATUSES = ("queued", "running", "succeeded", "failed", "cancelled")
MANUAL_PARAMS = {"integration.test": "integration_id", "bot.sync": "integration_id", "monitor.check": "monitor_id"}


# ── Jobs ─────────────────────────────────────────────────────────────────────
def _job_query(args):
    query = db.select(Job).order_by(Job.id.desc())
    if args.get("status") in JOB_STATUSES:
        query = query.where(Job.status == args["status"])
    if args.get("type") in jobs.HANDLERS:
        query = query.where(Job.type == args["type"])
    return query


def _job_or_404(job_id: int) -> Job:
    job = db.session.get(Job, job_id)
    if job is None:
        raise not_found("job")
    return job


@ui.route("/jobs/")
@require("view")
def jobs_list():
    args = {k: v for k, v in request.args.items() if v}
    page = max(1, int(args.get("page", "1"))) if args.get("page", "1").isdigit() else 1
    items, total = paginate(_job_query(args), page)
    manual = sorted(h.type for h in jobs.HANDLERS.values() if h.manual and can(h.permission))
    return render_template("operations/jobs.html", items=items, total=total, page=page, args=args,
                           statuses=JOB_STATUSES, types=sorted(jobs.HANDLERS), manual=manual)


@ui.route("/jobs/<int:job_id>")
@require("view")
def job_detail(job_id: int):
    job = _job_or_404(job_id)
    awaiting_code = awaiting_2fa = False
    if job.type == "tg_manual_login" and job.status == "running":
        from contextlib import suppress

        from app.extensions import get_redis
        from app.services import tg_login_state as tg_state
        with suppress(Exception):
            awaiting = tg_state.awaiting(tg_state.read(get_redis(), job_id))
            awaiting_code = awaiting == "code"
            awaiting_2fa = awaiting == "password"
    return render_template("operations/job_detail.html", job=job,
                           awaiting_code=awaiting_code, awaiting_2fa=awaiting_2fa)


def _cancel(job: Job) -> Job:
    if not jobs.cancel(job):
        raise ApiError("not_cancellable", "Only queued or running jobs can be cancelled", 409)
    audit.record("job.cancelled", "job", job.id, {"type": job.type})
    db.session.commit()
    return job


def _require_handler_permission(job_type: str) -> None:
    """Retrying a job or running a schedule must not bypass the permission its job type needs."""
    handler = jobs.HANDLERS.get(job_type)
    if handler is None or not can(handler.permission):
        raise ApiError("forbidden", "You are not allowed to run this job type", 403)


def _retry(job: Job) -> Job:
    if job.status not in {"failed", "cancelled"}:
        raise ApiError("not_retryable", "Only failed or cancelled jobs can be retried", 409)
    _require_handler_permission(job.type)
    new, _ = jobs.enqueue(job.type, job.params, owner_id=current_user.id)
    audit.record("job.retried", "job", new.id, {"from_job": job.id, "type": job.type})
    db.session.commit()
    return new


def _run_manual(payload) -> Job:
    data = validate(payload, {"type": F("str", required=True, choices=list(jobs.HANDLERS)),
                              "target_id": F("id"), "idempotency_key": F("str", max_len=160)})
    handler = jobs.HANDLERS[data["type"]]
    if not handler.manual or not can(handler.permission):
        raise ApiError("forbidden", "This job type cannot be started manually", 403)
    params = {}
    if data["type"] in MANUAL_PARAMS:
        if data.get("target_id") is None:
            raise ApiError("validation_error", "Validation failed", 422, fields={"target_id": "required"})
        params[MANUAL_PARAMS[data["type"]]] = data["target_id"]
    # User keys get their own namespace so they can never pre-claim the scheduler's "system:" keys.
    key = data.get("idempotency_key")
    job, created = jobs.enqueue(data["type"], params, owner_id=current_user.id,
                                idempotency_key=f"user:{current_user.id}:{key}" if key else None)
    if not created:
        raise ApiError("duplicate", "A job with this idempotency key already exists", 409)
    audit.record("job.started", "job", job.id, {"type": job.type})
    db.session.commit()
    return job


@ui.route("/jobs/run", methods=["POST"])
@require("jobs.run")
def job_run_page():
    job = _run_manual(request.form)
    flash("flash.job_queued", "success")
    return redirect(url_for("ui.job_detail", job_id=job.id))


@ui.route("/jobs/<int:job_id>/cancel", methods=["POST"])
@require("jobs.cancel")
def job_cancel_page(job_id: int):
    _cancel(_job_or_404(job_id))
    flash("flash.job_cancelled", "success")
    return redirect(url_for("ui.job_detail", job_id=job_id))


@ui.route("/jobs/<int:job_id>/retry", methods=["POST"])
@require("jobs.run")
def job_retry_page(job_id: int):
    new = _retry(_job_or_404(job_id))
    flash("flash.job_queued", "success")
    return redirect(url_for("ui.job_detail", job_id=new.id))


@api.route("/jobs")
@require("view")
def jobs_api():
    args = {k: v for k, v in request.args.items() if v}
    limit = min(200, int(args.get("limit", 50))) if str(args.get("limit", "50")).isdigit() else 50
    offset = int(args.get("offset", 0)) if str(args.get("offset", "0")).isdigit() else 0
    query = _job_query(args)
    total = db.session.scalar(db.select(db.func.count()).select_from(query.order_by(None).subquery()))
    items = db.session.scalars(query.limit(limit).offset(offset))
    return jsonify({"items": [jobs.serialize(j) for j in items], "total": total, "limit": limit, "offset": offset})


@api.route("/jobs", methods=["POST"])
@require("jobs.run")
def jobs_create_api():
    return jsonify(jobs.serialize(_run_manual(request.get_json(silent=True) or {}))), 202


@api.route("/jobs/<int:job_id>")
@require("view")
def job_api(job_id: int):
    return jsonify(jobs.serialize(_job_or_404(job_id)))


@api.route("/jobs/<int:job_id>/cancel", methods=["POST"])
@require("jobs.cancel")
def job_cancel_api(job_id: int):
    return jsonify(jobs.serialize(_cancel(_job_or_404(job_id))))


@api.route("/jobs/<int:job_id>/retry", methods=["POST"])
@require("jobs.run")
def job_retry_api(job_id: int):
    return jsonify(jobs.serialize(_retry(_job_or_404(job_id)))), 202


# ── Schedules ────────────────────────────────────────────────────────────────
def _schedule_save(obj: Schedule, data: dict, is_new: bool) -> None:
    job_type = data.get("job_type", obj.job_type)
    handler = jobs.HANDLERS.get(job_type)
    if handler is None or not can(handler.permission):
        raise ApiError("validation_error", "Validation failed", 422, fields={"job_type": "invalid_choice"})
    target = data.pop("target_id", None)
    interval_min = data.pop("interval_min", None)
    if job_type in MANUAL_PARAMS:
        if target is None and is_new:
            raise ApiError("validation_error", "Validation failed", 422, fields={"target_id": "required"})
        if target is not None:
            data["params"] = {MANUAL_PARAMS[job_type]: target}
    else:
        data["params"] = {}
    if interval_min is not None:
        data["interval_s"] = interval_min * 60
    run_at = data.get("run_at", obj.run_at)
    if not (data.get("interval_s") or obj.interval_s or run_at):
        raise ApiError("validation_error", "Validation failed", 422, fields={"interval_min": "required"})
    enabled = data.get("enabled", obj.enabled if not is_new else True)
    interval_s = data.get("interval_s", obj.interval_s)
    timing_changed = is_new or interval_s != obj.interval_s or run_at != obj.run_at or (enabled and not obj.enabled)
    if enabled and timing_changed:  # renaming or re-saving an unchanged form keeps the current next run
        if not interval_s and run_at is not None and run_at <= jobs.now():
            # a one-shot schedule needs a future time, otherwise it would never run again
            raise ApiError("validation_error", "Validation failed", 422, fields={"run_at": "in_past"})
        data["next_run_at"] = run_at or (jobs.now() + timedelta(seconds=interval_s or 60))
    if is_new:
        data["owner_id"] = current_user.id


def schedule_json(s: Schedule) -> dict:
    return {"id": s.id, "name": s.name, "job_type": s.job_type, "params": s.params, "interval_s": s.interval_s,
            "run_at": iso(s.run_at), "enabled": s.enabled, "next_run_at": iso(s.next_run_at),
            "last_job_id": s.last_job_id, "owner_id": s.owner_id, "created_at": iso(s.created_at)}


schedules_spec = CrudSpec(
    name="schedules", model=Schedule, write_perm="schedules.write",
    schema={
        "name": F("str", required=True, max_len=120),
        "job_type": F("str", required=True, choices=[t for t, h in jobs.HANDLERS.items() if h.manual] or ["integration.test"]),
        "target_id": F("id"),
        "interval_min": F("int", min_value=1, max_value=60 * 24 * 31),
        "run_at": F("datetime"),
        "enabled": F("bool"),
    },
    form=[FormField("name"),
          FormField("job_type", "select", lambda: [(t, f"jobtype.{t}") for t, h in sorted(jobs.HANDLERS.items()) if h.manual],
                    translate_options=True),
          FormField("target_id", "number", help=True), FormField("interval_min", "number", help=True),
          FormField("run_at", "datetime", help=True), FormField("enabled", "checkbox")],
    columns=[Column("name", "link"), Column("job_type", "enum:jobtype"), Column("interval_s", "interval"),
             Column("enabled", "bool"), Column("next_run_at", "datetime")],
    order_by=Schedule.name, serialize=schedule_json, before_save=_schedule_save,
)
register(ui, api, schedules_spec)


@ui.route("/schedules/<int:obj_id>/run", methods=["POST"])
@require("jobs.run")
def schedule_run_now(obj_id: int):
    sched = get_or_404(schedules_spec, obj_id)
    _require_handler_permission(sched.job_type)
    job, _ = jobs.enqueue(sched.job_type, sched.params, owner_id=current_user.id, schedule_id=sched.id)
    audit.record("schedule.run_now", "schedule", sched.id, {"job_id": job.id})
    db.session.commit()
    flash("flash.job_queued", "success")
    return redirect(url_for("ui.job_detail", job_id=job.id))


# ── Monitors ─────────────────────────────────────────────────────────────────
def _monitor_save(obj: Monitor, data: dict, is_new: bool) -> None:
    ensure_exists(Integration, data.get("integration_id"), "integration_id")
    ensure_exists(Project, data.get("project_id"), "project_id")
    kind = data.get("kind", obj.kind)
    if kind == "http" and not (data.get("target") or obj.target):
        raise ApiError("validation_error", "Validation failed", 422, fields={"target": "required"})
    if kind == "integration" and not (data.get("integration_id") or obj.integration_id):
        raise ApiError("validation_error", "Validation failed", 422, fields={"integration_id": "required"})


def monitor_json(m: Monitor) -> dict:
    return {"id": m.id, "name": m.name, "kind": m.kind, "target": m.target, "integration_id": m.integration_id,
            "project_id": m.project_id, "interval_s": m.interval_s, "timeout_s": m.timeout_s,
            "expected_status": m.expected_status, "failure_threshold": m.failure_threshold, "enabled": m.enabled,
            "last_status": m.last_status, "last_checked_at": iso(m.last_checked_at),
            "consecutive_failures": m.consecutive_failures}


def _monitor_detail(m: Monitor) -> dict:
    checks = db.session.scalars(db.select(MonitorCheck).where(MonitorCheck.monitor_id == m.id)
                                .order_by(MonitorCheck.checked_at.desc()).limit(50)).all()
    ok = sum(1 for c in checks if c.ok)
    latencies = [c.latency_ms for c in checks if c.latency_ms is not None]
    return {"checks": checks, "uptime_pct": round(ok * 100 / len(checks), 1) if checks else None,
            "avg_latency": int(sum(latencies) / len(latencies)) if latencies else None,
            "alerts": db.session.scalars(db.select(Alert).where(Alert.source_type == "monitor", Alert.source_id == m.id)
                                         .order_by(Alert.opened_at.desc()).limit(10)).all()}


monitors_spec = CrudSpec(
    name="monitors", model=Monitor, write_perm="monitors.write",
    schema={
        "name": F("str", required=True, max_len=120),
        "kind": F("str", required=True, choices=options.MONITOR_KINDS),
        "target": F("url", default=""),
        "integration_id": F("id"),
        "project_id": F("id"),
        "interval_s": F("int", min_value=30, max_value=86400, default=300),
        "timeout_s": F("int", min_value=1, max_value=60, default=10),
        "expected_status": F("int", min_value=100, max_value=599, default=200),
        "failure_threshold": F("int", min_value=1, max_value=20, default=2),
        "enabled": F("bool"),
    },
    form=[FormField("name"), FormField("kind", "select", options.enum(options.MONITOR_KINDS, "monitorkind"), translate_options=True),
          FormField("target", "url", help=True), FormField("integration_id", "select", options.integrations()),
          FormField("project_id", "select", options.projects), FormField("interval_s", "number"),
          FormField("timeout_s", "number"), FormField("expected_status", "number"),
          FormField("failure_threshold", "number", help=True), FormField("enabled", "checkbox")],
    columns=[Column("name", "link"), Column("kind", "enum:monitorkind"), Column("last_status", "status"),
             Column("last_checked_at", "datetime"), Column("enabled", "bool")],
    order_by=Monitor.name, serialize=monitor_json, before_save=_monitor_save,
    detail_template="operations/monitor_detail.html", detail_context=_monitor_detail,
)
register(ui, api, monitors_spec)


@ui.route("/monitors/<int:obj_id>/check", methods=["POST"])
@require("monitors.write")
def monitor_check_now(obj_id: int):
    mon = get_or_404(monitors_spec, obj_id)
    job, _ = jobs.enqueue("monitor.check", {"monitor_id": mon.id}, owner_id=current_user.id)
    audit.record("monitor.check_requested", "monitor", mon.id, {"job_id": job.id})
    db.session.commit()
    flash("flash.job_queued", "success")
    return redirect(url_for("ui.job_detail", job_id=job.id))


@api.route("/monitors/<int:obj_id>/checks")
@require("view")
def monitor_checks_api(obj_id: int):
    get_or_404(monitors_spec, obj_id)
    checks = db.session.scalars(db.select(MonitorCheck).where(MonitorCheck.monitor_id == obj_id)
                                .order_by(MonitorCheck.checked_at.desc()).limit(200)).all()
    return jsonify({"items": [{"ok": c.ok, "status_code": c.status_code, "latency_ms": c.latency_ms,
                               "message": c.message, "checked_at": iso(c.checked_at)} for c in checks]})


# ── Alerts ───────────────────────────────────────────────────────────────────
def alert_json(a: Alert) -> dict:
    return {"id": a.id, "source_type": a.source_type, "source_id": a.source_id, "severity": a.severity,
            "title": a.title, "message": a.message, "status": a.status, "opened_at": iso(a.opened_at),
            "acknowledged_by": a.acknowledged_by, "resolved_at": iso(a.resolved_at)}


def _alert_query(args):
    query = db.select(Alert).order_by(Alert.opened_at.desc())
    status = args.get("status", "active")
    if status == "active":
        query = query.where(Alert.status != "resolved")
    elif status in {"open", "acknowledged", "resolved"}:
        query = query.where(Alert.status == status)
    if args.get("severity") in options.SEVERITIES:
        query = query.where(Alert.severity == args["severity"])
    return query


def _alert_action(alert_id: int, action: str) -> Alert:
    alert = db.session.get(Alert, alert_id)
    if alert is None:
        raise not_found("alert")
    if action == "acknowledge":
        if alert.status != "open":
            raise ApiError("invalid_state", "Only open alerts can be acknowledged", 409)
        alert.status = "acknowledged"
        alert.acknowledged_by = current_user.id
    elif action == "resolve":
        if alert.status == "resolved":
            raise ApiError("invalid_state", "Alert already resolved", 409)
        alert.status = "resolved"
        alert.resolved_at = jobs.now()
    else:
        abort(404)
    audit.record(f"alert.{action}d" if action == "resolve" else "alert.acknowledged", "alert", alert.id)
    db.session.commit()
    return alert


@ui.route("/alerts/")
@require("view")
def alerts_list():
    args = {k: v for k, v in request.args.items() if v}
    page = int(args["page"]) if args.get("page", "").isdigit() else 1
    items, total = paginate(_alert_query(args), page)
    return render_template("operations/alerts.html", items=items, total=total, page=page, args=args)


@ui.route("/alerts/<int:alert_id>/<action>", methods=["POST"])
@require("alerts.manage")
def alert_action_page(alert_id: int, action: str):
    _alert_action(alert_id, action)
    flash("flash.saved", "success")
    return redirect(request.referrer if (request.referrer or "").startswith(request.host_url) else url_for("ui.alerts_list"))


@api.route("/alerts")
@require("view")
def alerts_api():
    args = {k: v for k, v in request.args.items() if v}
    items = db.session.scalars(_alert_query(args).limit(200)).all()
    return jsonify({"items": [alert_json(a) for a in items], "total": len(items)})


@api.route("/alerts/<int:alert_id>/<action>", methods=["POST"])
@require("alerts.manage")
def alert_action_api(alert_id: int, action: str):
    return jsonify(alert_json(_alert_action(alert_id, action)))


# ── Notification channels ────────────────────────────────────────────────────
def _channel_save(obj: NotificationChannel, data: dict, is_new: bool) -> None:
    kind = data.get("kind", obj.kind)
    if kind == "email":
        validate({"target": data.get("target", obj.target)}, {"target": F("email", required=True)})
        data["integration_id"] = None
    else:
        integration_id = data.get("integration_id", obj.integration_id)
        bot = db.session.get(Integration, integration_id) if integration_id else None
        if bot is None or bot.provider != "telegram_bot":
            raise ApiError("validation_error", "Validation failed", 422, fields={"integration_id": "bot_required"})


def channel_json(c: NotificationChannel) -> dict:
    return {"id": c.id, "name": c.name, "kind": c.kind, "target": c.target, "integration_id": c.integration_id,
            "min_severity": c.min_severity, "enabled": c.enabled}


channels_spec = CrudSpec(
    name="channels", model=NotificationChannel, write_perm="channels.write",
    schema={
        "name": F("str", required=True, max_len=120),
        "kind": F("str", required=True, choices=options.CHANNEL_KINDS),
        "target": F("str", required=True, max_len=254),
        "integration_id": F("id"),
        "min_severity": F("str", choices=options.SEVERITIES, default="warning"),
        "enabled": F("bool"),
    },
    form=[FormField("name"), FormField("kind", "select", options.enum(options.CHANNEL_KINDS, "channelkind"), translate_options=True),
          FormField("target", help=True), FormField("integration_id", "select", options.integrations("telegram_bot")),
          FormField("min_severity", "select", options.enum(options.SEVERITIES, "severity"), translate_options=True),
          FormField("enabled", "checkbox")],
    columns=[Column("name", "link"), Column("kind", "enum:channelkind"), Column("target"),
             Column("min_severity", "enum:severity"), Column("enabled", "bool")],
    order_by=NotificationChannel.name, serialize=channel_json, before_save=_channel_save, sets_created_by=False,
)
register(ui, api, channels_spec)


@ui.route("/channels/<int:obj_id>/test", methods=["POST"])
@require("channels.write")
def channel_test(obj_id: int):
    channel = get_or_404(channels_spec, obj_id)
    alert = Alert(source_type="channel_test", source_id=channel.id, severity="critical", status="resolved",
                  title=f"Test notification: {channel.name}", message="This is a test from Operations Hub.",
                  resolved_at=jobs.now())
    db.session.add(alert)
    db.session.flush()
    audit.record("channel.tested", "channel", channel.id)
    db.session.commit()
    job, _ = jobs.enqueue("alert.notify", {"alert_id": alert.id, "channel_id": channel.id}, owner_id=current_user.id)
    flash("flash.job_queued", "success")
    return redirect(url_for("ui.job_detail", job_id=job.id))
