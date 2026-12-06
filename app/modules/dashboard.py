import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from flask import jsonify, render_template
from sqlalchemy import Date, cast
from sqlalchemy.orm import joinedload

from app.common.auth import require
from app.extensions import db
from app.jobs.core import now
from app.models import Alert, AuditEvent, DeliveryLink, Integration, Job, Project
from app.modules import api, ui

KPI_WINDOW = timedelta(days=7)
TREND_DAYS = 14
IN_PROGRESS_LIMIT = 8
IN_PROGRESS_STATUSES = ("claimed", "handoff")
#: `integration.test` stores "balance <value>" for a working 5SIM key (see outbound.test_integration).
FIVESIM_BALANCE_RE = re.compile(r"^balance (-?\d{1,12}(?:\.\d{1,8})?)$")


def overview_data() -> dict:
    current = now()
    day_ago = current - timedelta(days=1)
    count = lambda q: int(db.session.scalar(db.select(db.func.count()).select_from(q.subquery())) or 0)  # noqa: E731
    jobs_by_status = dict(db.session.execute(
        db.select(Job.status, db.func.count()).where(Job.queued_at >= day_ago).group_by(Job.status)).all())
    return {
        "counts": {
            "projects": count(db.select(Project.id)),
            "integrations": count(db.select(Integration.id)),
            "alerts_open": count(db.select(Alert.id).where(Alert.status == "open")),
            "integrations_failing": count(db.select(Integration.id).where(Integration.last_test_ok.is_(False))),
        },
        "jobs_24h": {k: int(v) for k, v in jobs_by_status.items()},
        "alerts": db.session.scalars(db.select(Alert).where(Alert.status != "resolved")
                                     .order_by(Alert.opened_at.desc()).limit(6)).all(),
        "recent_jobs": db.session.scalars(db.select(Job).order_by(Job.id.desc()).limit(8)).all(),
        "activity": db.session.scalars(db.select(AuditEvent).order_by(AuditEvent.created_at.desc()).limit(10)).all(),
    }


def _kpi(created: int, delivered: int, failed: int) -> dict[str, Any]:
    return {"created": created, "delivered": delivered,
            "claim_rate": (delivered / created) if created else None, "failed_actions": failed}


def delivery_kpis(current: datetime | None = None) -> dict[str, Any]:
    """Links created / delivered and failed delivery actions in the last 7×24 h, plus the 7 days before."""
    current = current or now()
    start, prev_start = current - KPI_WINDOW, current - 2 * KPI_WINDOW
    count, f = db.func.count, DeliveryLink
    links = db.session.execute(db.select(
        count().filter(f.created_at >= start),
        count().filter(f.delivered_at >= start),
        count().filter(f.created_at >= prev_start, f.created_at < start),
        count().filter(f.delivered_at >= prev_start, f.delivered_at < start),
    ).where((f.created_at >= prev_start) | (f.delivered_at >= prev_start))).one()
    failed = db.session.execute(db.select(
        count().filter(Job.queued_at >= start), count().filter(Job.queued_at < start),
    ).where(Job.type == "delivery.action", Job.status == "failed",
            Job.queued_at >= prev_start)).one()
    return {**_kpi(int(links[0]), int(links[1]), int(failed[0])),
            "prev": _kpi(int(links[2]), int(links[3]), int(failed[1]))}


def _utc_day(column: Any) -> Any:
    # timezone('UTC', timestamptz) is the UTC wall-clock time, independent of the session TimeZone.
    return cast(db.func.timezone("UTC", column), Date)


def delivery_trend(current: datetime | None = None) -> list[dict[str, Any]]:
    """Links created and delivered per UTC calendar day: 14 days ending today, oldest first, zero-filled."""
    current = (current or now()).astimezone(timezone.utc)
    days = [current.date() - timedelta(days=i) for i in range(TREND_DAYS - 1, -1, -1)]
    start = datetime.combine(days[0], time.min, tzinfo=timezone.utc)

    def per_day(column: Any) -> dict[date, int]:
        bucket = _utc_day(column)
        rows = db.session.execute(db.select(bucket, db.func.count()).where(column >= start)
                                  .group_by(bucket)).all()
        return {day: int(n) for day, n in rows}

    created, delivered = per_day(DeliveryLink.created_at), per_day(DeliveryLink.delivered_at)
    return [{"day": d, "created": created.get(d, 0), "delivered": delivered.get(d, 0)} for d in days]


def in_progress_links(current: datetime | None = None) -> dict[str, Any]:
    """Links a buyer has claimed but not yet received (oldest first), flagged when past the handoff timeout."""
    from app.services import delivery

    current = current or now()
    where = DeliveryLink.status.in_(IN_PROGRESS_STATUSES)
    total = int(db.session.scalar(db.select(db.func.count(DeliveryLink.id)).where(where)) or 0)
    links = db.session.scalars(db.select(DeliveryLink).options(joinedload(DeliveryLink.product)).where(where)
                               .order_by(DeliveryLink.claimed_at.asc().nulls_last(), DeliveryLink.id)
                               .limit(IN_PROGRESS_LIMIT)).all() if total else []
    timeout = delivery.handoff_timeout_min() if links else 0
    rows = []
    for link in links:
        minutes = max(int((current - link.claimed_at).total_seconds() // 60), 0) if link.claimed_at else 0
        rows.append({"link": link, "stuck": minutes > timeout, "minutes": minutes})
    return {"in_progress": rows, "in_progress_count": total}


def fivesim_balance(message: str | None) -> str | None:
    match = FIVESIM_BALANCE_RE.match((message or "").strip())
    return match.group(1) if match else None


def fivesim_status() -> dict[str, Any] | None:
    """The 5SIM balance from the last stored integration test; never calls 5SIM during the request."""
    integration = db.session.scalar(
        db.select(Integration).where(Integration.provider == "fivesim", Integration.status == "active")
        .order_by(Integration.id).limit(1))
    if integration is None:
        return None
    return {"integration": integration, "balance": fivesim_balance(integration.last_test_message),
            "checked_at": integration.last_tested_at, "ok": integration.last_test_ok}


def dashboard_data(current: datetime | None = None) -> dict[str, Any]:
    """The extra overview context: KPIs, 14-day trend, deliveries in progress and the 5SIM balance."""
    current = current or now()
    trend = delivery_trend(current)
    return {
        "kpis": delivery_kpis(current),
        "trend": trend,
        "trend_max": max([1, *(max(d["created"], d["delivered"]) for d in trend)]),
        **in_progress_links(current),
        "fivesim": fivesim_status(),
    }


@ui.route("/")
@require("view")
def overview():
    from app.modules.delivery import delivery_overview

    return render_template("dashboard/overview.html", **overview_data(), **delivery_overview(), **dashboard_data())


@api.route("/overview")
@require("view")
def overview_api():
    data = overview_data()
    current = now()
    return jsonify({
        "counts": data["counts"], "jobs_24h": data["jobs_24h"],
        "alerts": [{"id": a.id, "title": a.title, "severity": a.severity, "status": a.status} for a in data["alerts"]],
        "kpis": delivery_kpis(current),
        "trend": [{**d, "day": d["day"].isoformat()} for d in delivery_trend(current)],
    })
