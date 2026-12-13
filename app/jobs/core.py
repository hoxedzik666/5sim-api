"""Durable jobs: Postgres row is the source of truth, RQ only carries the job id."""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from flask import current_app, has_app_context
from sqlalchemy.exc import IntegrityError

from app.common.errors import ApiError
from app.extensions import db, get_redis
from app.models import Job

log = logging.getLogger(__name__)
BACKOFF_S = (10, 60, 300)


@dataclass
class Handler:
    type: str
    fn: Callable[[dict[str, Any], Job], dict[str, Any] | None]
    timeout: int
    max_attempts: int
    manual: bool
    permission: str
    queue: str | None = None


HANDLERS: dict[str, Handler] = {}

#: Queue of the isolated payments worker: it runs only handlers pinned to it.
ISOLATED_QUEUE = "payments"
# Queues this worker process consumes, pinned by the worker CLI (`bind_worker_queues`). None = not
# bound (web process, tests, an older worker command): the queue guard then trusts the RQ origin only.
_worker_queues: dict[str, frozenset[str] | None] = {"names": None}


class PermanentJobError(Exception):
    """A failure that retrying cannot fix (missing record or configuration): fail the job at once."""


def handler(type_: str, *, timeout: int = 120, max_attempts: int = 3, manual: bool = False,
            permission: str = "jobs.run", queue: str | None = None):
    def deco(fn):
        HANDLERS[type_] = Handler(type_, fn, timeout, max_attempts, manual, permission, queue)
        return fn
    return deco


def now() -> datetime:
    return datetime.now(timezone.utc)


def _queue(queue_name: str | None = None):
    from rq import Queue

    from app.jobs.rq_safety import SERIALIZER, SafeJob

    q_name = queue_name or current_app.config["RQ_QUEUE"]
    return Queue(q_name, connection=get_redis(), serializer=SERIALIZER, job_class=SafeJob,
                 is_async=not current_app.config.get("RQ_SYNC", False))


def _handler_queue(type_: str) -> str:
    """Return the queue name for a given handler type, falling back to the app default."""
    h = HANDLERS.get(type_)
    if h is not None and h.queue:
        return h.queue
    return current_app.config["RQ_QUEUE"]


def rq_id(job: Job, attempt: int | None = None) -> str:
    """RQ job id, namespaced by queue (= database) so ids never collide across installs."""
    q_name = _handler_queue(job.type)
    return f"{q_name}-{job.id}-{job.attempts if attempt is None else attempt}"


def create_job(type_: str, params: dict[str, Any] | None = None, *, owner_id: int | None = None,
               idempotency_key: str | None = None, schedule_id: int | None = None) -> tuple[Job, bool]:
    """Insert a job row (no commit). Returns (job, created)."""
    h = HANDLERS.get(type_)
    if h is None:
        raise ApiError("unknown_job_type", f"Unknown job type {type_}", 422)
    if idempotency_key:
        existing = db.session.scalar(db.select(Job).where(Job.idempotency_key == idempotency_key))
        if existing is not None:
            return existing, False
    job = Job(type=type_, params=params or {}, owner_id=owner_id, idempotency_key=idempotency_key,
              schedule_id=schedule_id, timeout_s=h.timeout, max_attempts=h.max_attempts, status="queued",
              attempts=0, error="")
    try:
        with db.session.begin_nested():
            db.session.add(job)
    except IntegrityError:
        existing = db.session.scalar(db.select(Job).where(Job.idempotency_key == idempotency_key))
        if existing is None:
            raise
        return existing, False
    return job, True


def push(job: Job, delay_s: int | None = None) -> None:
    try:
        h = HANDLERS.get(job.type)
        q_name = h.queue if (h is not None and h.queue) else None
        queue = _queue(q_name)
        opts = {"job_id": rq_id(job), "job_timeout": job.timeout_s, "result_ttl": 3600, "failure_ttl": 86400}
        if delay_s and not current_app.config.get("RQ_SYNC", False):
            queue.enqueue_in(timedelta(seconds=delay_s), run_job, job.id, **opts)
        else:
            queue.enqueue(run_job, job.id, **opts)
    except Exception as exc:
        log.error("queue push failed for job %s: %s", job.id, type(exc).__name__)
        job.status = "failed"
        job.error = "queue_unavailable"
        job.finished_at = now()
        db.session.commit()
        raise ApiError("queue_unavailable", "Job queue is unavailable", 503) from exc


def enqueue(type_: str, params: dict[str, Any] | None = None, **kwargs) -> tuple[Job, bool]:
    job, created = create_job(type_, params, **kwargs)
    db.session.commit()
    if created:
        push(job)
    return job, created


def cancel(job: Job) -> bool:
    if job.status not in {"queued", "running"}:
        return False
    try:
        from rq.command import send_stop_job_command

        from app.jobs.rq_safety import SERIALIZER, SafeJob

        redis = get_redis()
        if job.status == "queued":
            try:
                SafeJob.fetch(rq_id(job), connection=redis, serializer=SERIALIZER).cancel()
            except Exception:
                log.info("rq job for %s not found in queue", job.id)
        else:
            try:
                send_stop_job_command(redis, rq_id(job, job.attempts - 1))
            except Exception:
                log.info("stop command for job %s not delivered", job.id)
    except Exception:
        log.warning("cancel: queue unavailable for job %s", job.id)
    # Compare-and-set: only a job that is still queued/running can become cancelled.
    changed = _transition(job.id, ("queued", "running"), status="cancelled", finished_at=now())
    db.session.refresh(job)
    return changed


def _transition(job_id: int, from_status: tuple[str, ...], **values: Any) -> bool:
    """Atomically move a job between states. Returns False if another process changed it first
    (e.g. a cancel while the worker runs it), so a stale read can never overwrite a newer state."""
    result = db.session.execute(
        db.update(Job).where(Job.id == job_id, Job.status.in_(from_status)).values(**values)
        .execution_options(synchronize_session=False))
    return result.rowcount == 1  # type: ignore[attr-defined]


def _safe_error(exc: BaseException) -> str:
    from app.common.logs import redact

    return redact(f"{type(exc).__name__}: {exc}")[:500]


def bind_worker_queues(names: Iterable[str] | None) -> None:
    """Pin the queues this worker process consumes; call it in the worker command before `work()`.

    The RQ `origin` that the queue guard reads comes back from the job hash in Redis, so a process that
    can write to Redis could label a job it pushed onto the default queue as `payments`. A list held in
    the worker's own memory cannot be forged that way (the forked work horse inherits it).
    `None` unbinds (tests)."""
    _worker_queues["names"] = None if names is None else frozenset(names)


def _consumed_from() -> str | None:
    """Name of the queue the current RQ job was taken from, or None when `run_job` runs in-process
    (outside RQ). RQ's synchronous queue sets the current job too, so `RQ_SYNC` tests see the origin."""
    from rq import get_current_job

    rq_job = get_current_job()
    return rq_job.origin if rq_job is not None else None


def _queue_allowed(h: Handler, consumed: str | None) -> bool:
    """Queue guard (fail closed). A handler pinned to a queue (`payments` on the isolated
    worker-payments, `telegram`) runs only when this job was consumed from that queue - and, if the
    worker bound its queue list, only in a worker that consumes it. In-process runs (no RQ job) are
    allowed only for handlers without a queue; there is deliberately no override flag."""
    bound = _worker_queues["names"]
    if not h.queue:
        # The isolated payments worker sits on the network that reaches MoneroPay and Tor: it must not
        # run a general job (webhooks, HTTP monitors) that a Redis writer pushed onto its queue.
        return bound is None or ISOLATED_QUEUE not in bound
    return consumed == h.queue and (bound is None or h.queue in bound)


def run_job(job_id: int) -> None:
    if has_app_context():
        _run(job_id)
        return
    from app import create_app

    app = create_app()
    with app.app_context():
        _run(job_id)


def _run(job_id: int) -> None:
    job = db.session.get(Job, job_id)
    if job is None:
        log.warning("job %s not found in this database (queue %s)", job_id, current_app.config["RQ_QUEUE"])
        return
    h = HANDLERS.get(job.type)
    if h is not None:
        consumed = _consumed_from()
        if not _queue_allowed(h, consumed):
            # Before the job is marked running: the handler never runs here, no attempt is used and
            # there is no retry. Params stay out of the log; `consumed` comes from Redis, hence %r.
            refused = _transition(job_id, ("queued",), status="failed", error="wrong_queue", finished_at=now())
            db.session.commit()
            if refused:
                log.warning("job %s (%s) refused: wrong queue (handler queue %s, consumed from %r)",
                            job_id, job.type, h.queue, consumed if consumed is not None else "in-process")
                _alert_on_failure(job_id)
            return
    started = _transition(job_id, ("queued",), status="running", started_at=now(), attempts=Job.attempts + 1)
    db.session.commit()
    if not started:
        return  # cancelled, or already picked up by another worker
    db.session.refresh(job)
    if h is None:
        _transition(job_id, ("running",), status="failed", error="unknown_job_type", finished_at=now())
        db.session.commit()
        return
    try:
        result = h.fn(dict(job.params or {}), job)
        _transition(job_id, ("running",), status="succeeded", result=result or {}, error="", finished_at=now())
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        error = _safe_error(exc)
        job = db.session.get(Job, job_id)
        assert job is not None
        db.session.refresh(job)
        log.warning("job %s (%s) attempt %s failed: %s", job.id, job.type, job.attempts, type(exc).__name__)
        if job.attempts < job.max_attempts and not isinstance(exc, PermanentJobError):
            retry = _transition(job_id, ("running",), status="queued", error=error)
            db.session.commit()
            if retry:
                db.session.refresh(job)
                push(job, delay_s=BACKOFF_S[min(job.attempts - 1, len(BACKOFF_S) - 1)])
        else:
            _transition(job_id, ("running",), status="failed", error=error, finished_at=now())
            db.session.commit()
            _alert_on_failure(job_id)
        db.session.expire_all()


def _alert_on_failure(job_id: int) -> None:
    """Open a feed alert for a job that used up its attempts. Imported late: `app.services.notify`
    reaches back into this module, and a broken notification must never hide the job failure
    itself, so anything that goes wrong here is logged and swallowed."""
    from app.services import notify

    try:
        job = db.session.get(Job, job_id)
        if job is not None:
            notify.job_failed(job)
            db.session.commit()
    except Exception:
        db.session.rollback()
        log.warning("could not open an alert for failed job %s", job_id, exc_info=True)


def serialize(job: Job) -> dict[str, Any]:
    return {
        "id": job.id, "type": job.type, "status": job.status, "params": job.params,
        "result": job.result, "error": job.error, "attempts": job.attempts,
        "max_attempts": job.max_attempts, "timeout_s": job.timeout_s,
        "idempotency_key": job.idempotency_key, "owner_id": job.owner_id, "schedule_id": job.schedule_id,
        "queued_at": job.queued_at.isoformat() if job.queued_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }
