from datetime import timedelta

from flask import jsonify, render_template

from app.common.auth import require
from app.extensions import db
from app.jobs.core import now
from app.models import Alert, AuditEvent, Integration, Job, Project
from app.modules import api, ui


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


@ui.route("/")
@require("view")
def overview():
    from app.modules.delivery import delivery_overview

    return render_template("dashboard/overview.html", **overview_data(), **delivery_overview())


@api.route("/overview")
@require("view")
def overview_api():
    data = overview_data()
    return jsonify({
        "counts": data["counts"], "jobs_24h": data["jobs_24h"],
        "alerts": [{"id": a.id, "title": a.title, "severity": a.severity, "status": a.status} for a in data["alerts"]],
    })
