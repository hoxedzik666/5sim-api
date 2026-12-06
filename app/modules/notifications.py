"""Notifications: the feed of alerts, and the channels that carry them outside the panel.

The storage was already in place (`alerts`, `notification_channels`) and so was the delivery job
(`alert.notify`). This module adds what was missing: the screens, the acknowledge and resolve
actions, and a test send that proves a channel works. Events are raised in
`app/services/notify.py`, never here.
"""
from flask import flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user

from app.common import audit
from app.common.auth import require
from app.common.crud import Column, CrudSpec, Filter, FormField, ensure_exists, iso, paginate, register
from app.common.errors import ApiError, not_found
from app.common.validation import F
from app.extensions import db
from app.jobs.core import enqueue, now
from app.jobs.core import serialize as job_json
from app.models import Alert, Integration, Job, NotificationChannel
from app.modules import api, options, ui
from app.services import notify

ALERT_STATUSES = ("open", "acknowledged", "resolved")


# ── Channels: where an alert goes ────────────────────────────────────────────
def channel_json(c: NotificationChannel) -> dict:
    return {"id": c.id, "name": c.name, "kind": c.kind, "target": c.target,
            "integration_id": c.integration_id, "min_severity": c.min_severity, "enabled": c.enabled,
            "created_at": iso(c.created_at), "updated_at": iso(c.updated_at)}


def _channel_before_save(obj: NotificationChannel, data: dict, is_new: bool) -> None:
    """A Telegram channel is useless without a bot connection; an e-mail one must not claim to have
    a connection at all. Catching this here means the owner learns it on the form, not from a job
    that silently sends nothing."""
    ensure_exists(Integration, data.get("integration_id"), "integration_id")
    kind = data.get("kind", obj.kind)
    integration_id = data.get("integration_id", obj.integration_id)
    errors: dict[str, str] = {}
    if kind == "telegram_bot":
        if not integration_id:
            errors["integration_id"] = "required"
        else:
            integration = db.session.get(Integration, int(integration_id))
            if integration is not None and integration.provider != "telegram_bot":
                errors["integration_id"] = "invalid_choice"
    elif kind == "email":
        data["integration_id"] = None
        if "@" not in str(data.get("target", obj.target) or ""):
            errors["target"] = "invalid_email"
    if errors:
        raise ApiError("validation_error", "Validation failed", 422, fields=errors)


def _channel_detail(c: NotificationChannel) -> dict:
    return {"jobs": db.session.scalars(
        db.select(Job).where(Job.type == "channel.test", Job.params["channel_id"].astext == str(c.id))
        .order_by(Job.id.desc()).limit(5)).all()}


channels_spec = CrudSpec(
    name="channels", model=NotificationChannel, write_perm="channels.write",
    schema={
        "name": F("str", required=True, max_len=120),
        "kind": F("str", required=True, choices=options.CHANNEL_KINDS),
        "target": F("str", required=True, max_len=254),
        "integration_id": F("id"),
        "min_severity": F("str", choices=options.SEVERITIES, default="warning"),
        "enabled": F("bool", default=True),
    },
    form=[FormField("name"),
          FormField("kind", "select", options.enum(options.CHANNEL_KINDS, "channelkind"),
                    translate_options=True, help=True),
          FormField("target", help=True),
          FormField("integration_id", "select", options.integrations("telegram_bot"), help=True),
          FormField("min_severity", "select", options.enum(options.SEVERITIES, "severity"),
                    translate_options=True, help=True),
          FormField("enabled", "checkbox")],
    columns=[Column("name", "link"), Column("kind", "enum:channelkind"), Column("target"),
             Column("min_severity", "enum:severity"), Column("enabled", "bool")],
    filters=[Filter("kind", options.enum(options.CHANNEL_KINDS, "channelkind"), True)],
    order_by=NotificationChannel.name, serialize=channel_json,
    before_save=_channel_before_save,
    detail_template="notifications/channel_detail.html", detail_context=_channel_detail,
)
register(ui, api, channels_spec)


def _channel_or_404(channel_id: int) -> NotificationChannel:
    channel = db.session.get(NotificationChannel, channel_id)
    if channel is None:
        raise not_found("channel")
    return channel


def _queue_channel_test(channel: NotificationChannel) -> Job:
    job, _ = enqueue("channel.test", {"channel_id": channel.id}, owner_id=current_user.id)
    audit.record("channel.test.requested", "notification_channel", channel.id, {"job_id": job.id})
    db.session.commit()
    return job


@ui.route("/channels/<int:channel_id>/test", methods=["POST"])
@require("channels.write")
def channel_test_page(channel_id: int):
    job = _queue_channel_test(_channel_or_404(channel_id))
    flash("flash.job_queued", "success")
    return redirect(url_for("ui.job_detail", job_id=job.id))


@api.route("/channels/<int:channel_id>/test", methods=["POST"])
@require("channels.write")
def channel_test_api(channel_id: int):
    return jsonify(job_json(_queue_channel_test(_channel_or_404(channel_id)))), 202


# ── The feed ─────────────────────────────────────────────────────────────────
def alert_json(a: Alert) -> dict:
    return {"id": a.id, "source_type": a.source_type, "source_id": a.source_id,
            "severity": a.severity, "title": a.title, "message": a.message, "status": a.status,
            "opened_at": iso(a.opened_at), "resolved_at": iso(a.resolved_at)}


def _alert_query(args: dict[str, str]):
    query = db.select(Alert).order_by(Alert.opened_at.desc(), Alert.id.desc())
    if args.get("severity") in options.SEVERITIES:
        query = query.where(Alert.severity == args["severity"])
    if args.get("status") in ALERT_STATUSES:
        query = query.where(Alert.status == args["status"])
    if args.get("source_type"):
        query = query.where(Alert.source_type == args["source_type"][:30])
    return query


def recent_alerts(limit: int = 10) -> list[Alert]:
    """The newest unresolved alerts, for the bell in the top bar."""
    return list(db.session.scalars(
        db.select(Alert).where(Alert.status != "resolved")
        .order_by(Alert.opened_at.desc(), Alert.id.desc()).limit(limit)).all())


@ui.route("/notifications/")
@require("view")
def notifications_list():
    args = {k: v for k, v in request.args.items() if v}
    page = max(1, int(args.get("page", "1"))) if args.get("page", "1").isdigit() else 1
    items, total = paginate(_alert_query(args), page)
    counts = {str(status): int(total) for status, total in db.session.execute(
        db.select(Alert.status, db.func.count()).group_by(Alert.status)).all()}
    return render_template("notifications/list.html", items=items, total=total, page=page, args=args,
                           statuses=ALERT_STATUSES, severities=options.SEVERITIES,
                           counts=counts,
                           channels=db.session.scalars(
                               db.select(NotificationChannel).order_by(NotificationChannel.name)).all())


def _alert_or_404(alert_id: int) -> Alert:
    alert = db.session.get(Alert, alert_id)
    if alert is None:
        raise not_found("alert")
    return alert


def _set_alert_status(alert: Alert, status: str) -> Alert:
    """Acknowledge = seen, I am on it. Resolve = over. Neither is reversible from the panel: a new
    occurrence of the same source opens a fresh alert instead."""
    if status == "acknowledged" and alert.status != "open":
        raise ApiError("not_acknowledgeable", "Only an open notification can be acknowledged", 409)
    if status == "resolved" and alert.status == "resolved":
        raise ApiError("already_resolved", "This notification is already resolved", 409)
    alert.status = status
    if status == "acknowledged":
        alert.acknowledged_by = current_user.id
    else:
        alert.resolved_at = now()
    audit.record(f"alert.{status}", "alert", alert.id, {"severity": alert.severity})
    db.session.commit()
    return alert


@ui.route("/notifications/<int:alert_id>/<any(acknowledge,resolve):action>", methods=["POST"])
@require("alerts.manage")
def notification_action_page(alert_id: int, action: str):
    status = "acknowledged" if action == "acknowledge" else "resolved"
    try:
        _set_alert_status(_alert_or_404(alert_id), status)
        flash(f"flash.alert_{status}", "success")
    except ApiError as exc:
        if exc.status != 409:
            raise
        db.session.rollback()
        flash(f"flash.{exc.code}", "error")
    return redirect(request.referrer or url_for("ui.notifications_list"))


@api.route("/notifications")
@require("view")
def notifications_api():
    args = {k: v for k, v in request.args.items() if v}
    page = max(1, int(args.get("page", "1"))) if args.get("page", "1").isdigit() else 1
    items, total = paginate(_alert_query(args), page)
    return jsonify({"items": [alert_json(a) for a in items], "total": total, "page": page})


@api.route("/notifications/<int:alert_id>/<any(acknowledge,resolve):action>", methods=["POST"])
@require("alerts.manage")
def notification_action_api(alert_id: int, action: str):
    status = "acknowledged" if action == "acknowledge" else "resolved"
    return jsonify(alert_json(_set_alert_status(_alert_or_404(alert_id), status)))


# ── Settings → Notifications ─────────────────────────────────────────────────
@ui.route("/settings/notifications")
@require("channels.write")
def notification_settings_page():
    """Channels plus the step-by-step for wiring a Telegram channel, in one place.

    The instructions are i18n text; the only live data here is which bot connections exist, so the
    owner can tell whether the first step is already done.
    """
    bots = db.session.scalars(
        db.select(Integration).where(Integration.provider == "telegram_bot").order_by(Integration.name)).all()
    return render_template(
        "notifications/settings.html",
        channels=db.session.scalars(db.select(NotificationChannel).order_by(NotificationChannel.name)).all(),
        bots=bots,
        notify_from=notify.NOTIFY_FROM,
        recent=db.session.scalars(
            db.select(Job).where(Job.type.in_(("channel.test", "alert.notify")))
            .order_by(Job.id.desc()).limit(10)).all(),
    )

