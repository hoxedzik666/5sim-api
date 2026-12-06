"""Enqueue due schedules, monitor checks and system jobs. Safe to run in several copies."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

from sqlalchemy import or_, text

from app.extensions import db
from app.jobs.core import create_job, now, push
from app.models import Job, Monitor, Schedule

log = logging.getLogger(__name__)
_LOCK_KEY = 5_317_001
SYSTEM_JOBS = (("budget.evaluate", 3600), ("maintenance.prune", 86400), ("links.expire", 300), ("stock.purge", 3600))


def next_run(schedule: Schedule, current: datetime) -> datetime | None:
    if schedule.interval_s:
        base = schedule.next_run_at or current
        nxt = base + timedelta(seconds=schedule.interval_s)
        while nxt <= current:
            nxt += timedelta(seconds=schedule.interval_s)
        return nxt
    return None


def tick(current: datetime | None = None) -> list[Job]:
    current = current or now()
    got_lock = db.session.execute(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": _LOCK_KEY}).scalar()
    if not got_lock:
        db.session.rollback()
        return []
    created: list[Job] = []
    ts = int(current.timestamp())

    due = db.session.scalars(
        db.select(Schedule)
        .where(Schedule.enabled.is_(True), Schedule.next_run_at.is_not(None), Schedule.next_run_at <= current)
        .with_for_update(skip_locked=True)
    ).all()
    for sched in due:
        assert sched.next_run_at is not None
        job, new = create_job(sched.job_type, sched.params, owner_id=sched.owner_id, schedule_id=sched.id,
                              idempotency_key=f"schedule:{sched.id}:{int(sched.next_run_at.timestamp())}")
        if new:
            created.append(job)
        db.session.flush()
        sched.last_job_id = job.id
        sched.next_run_at = next_run(sched, current)
        if sched.next_run_at is None:
            sched.enabled = False

    monitors = db.session.scalars(
        db.select(Monitor).where(Monitor.enabled.is_(True)).where(
            or_(Monitor.last_checked_at.is_(None),
                Monitor.last_checked_at <= current - db.func.make_interval(0, 0, 0, 0, 0, 0, Monitor.interval_s))
        )
    ).all()
    for mon in monitors:
        bucket = ts // max(mon.interval_s, 30)
        job, new = create_job("monitor.check", {"monitor_id": mon.id}, idempotency_key=f"monitor:{mon.id}:{bucket}")
        if new:
            created.append(job)

    for job_type, period in SYSTEM_JOBS:
        job, new = create_job(job_type, {}, idempotency_key=f"system:{job_type}:{ts // period}")
        if new:
            created.append(job)

    db.session.commit()  # releases the advisory lock
    for job in created:
        try:
            push(job)
        except Exception:
            log.error("scheduler could not push job %s", job.id)
    return created


def run_forever(interval_s: int = 30) -> None:  # pragma: no cover - process loop
    log.info("scheduler started (every %ss)", interval_s)
    while True:
        try:
            jobs = tick()
            if jobs:
                log.info("scheduler enqueued %s job(s)", len(jobs))
        except Exception:
            db.session.rollback()
            log.exception("scheduler tick failed")
        time.sleep(interval_s)
