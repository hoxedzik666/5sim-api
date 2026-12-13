from datetime import timedelta

from flask import flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user

from app.common import audit
from app.common.auth import can, require
from app.common.crud import Column, CrudSpec, FormField, get_or_404, iso, paginate, register
from app.common.errors import ApiError, not_found
from app.common.i18n import t, t_or
from app.common.validation import F, validate
from app.extensions import db
from app.jobs import core as jobs
from app.jobs.handlers import open_alert  # noqa: F401  (handlers register on import)
from app.models import Job, Schedule
from app.modules import api, ui
from app.services import job_summary

JOB_STATUSES = ("queued", "running", "succeeded", "failed", "cancelled")
MANUAL_PARAMS = {"integration.test": "integration_id"}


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


def _ui_job_query(args):
    """The page list: `_job_query` plus the type group filter and system jobs hidden by default.

    The JSON API keeps the plain `_job_query` (no hidden rows). System jobs show when asked for
    (`system=1`), when the group is "system" or when one system type is picked explicitly.
    """
    query = _job_query(args)
    group = args.get("group")
    if group in job_summary.GROUPS and args.get("type") not in jobs.HANDLERS:
        query = query.where(Job.type.in_(job_summary.types_in(group, jobs.HANDLERS)))
    if _hides_system(args):
        query = query.where(Job.type.not_in(job_summary.SYSTEM_TYPES))
    return query


def _hides_system(args) -> bool:
    return (args.get("system") != "1" and args.get("group") != "system"
            and args.get("type") not in job_summary.SYSTEM_TYPES)


def _hidden_system_count(args) -> int:
    """System jobs the current filters would show if they were not hidden (status, type, search apply)."""
    if not _hides_system(args) or args.get("group") in job_summary.GROUPS:  # another group has none
        return 0
    hidden = _job_query(args).where(Job.type.in_(job_summary.SYSTEM_TYPES)).order_by(None).subquery()
    return int(db.session.scalar(db.select(db.func.count()).select_from(hidden)) or 0)


@ui.route("/jobs/")
@require("view")
def jobs_list():
    args = {k: v for k, v in request.args.items() if v}
    page = max(1, int(args.get("page", "1"))) if args.get("page", "1").isdigit() else 1
    items, total = paginate(_ui_job_query(args), page)
    manual = sorted(h.type for h in jobs.HANDLERS.values() if h.manual and can(h.permission))
    hidden_system = _hidden_system_count(args)
    return render_template("operations/jobs.html", items=items, total=total, page=page, args=args,
                           statuses=JOB_STATUSES, groups=list(job_summary.GROUPS), manual=manual,
                           descriptions=job_summary.describe_many(list(items)), hidden_system=hidden_system)


def _summary_rows(job: Job) -> list[tuple[str, object]]:
    """The result summary as (label, value) rows; labels from `jobsum.<key>`, booleans as yes/no."""
    rows: list[tuple[str, object]] = []
    for key, value in job_summary.summarize(job):
        shown = t("bool.true") if value is True else t("bool.false") if value is False else value
        rows.append((t_or(f"jobsum.{key}", key), shown))
    return rows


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
    description = job_summary.describe_many([job])[job.id]
    duration = (job.finished_at - job.started_at).total_seconds() if job.started_at and job.finished_at else None
    return render_template("operations/job_detail.html", job=job, description=description, duration=duration,
                           summary=_summary_rows(job), error_family=job_summary.error_family(job.error),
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
