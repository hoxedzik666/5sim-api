"""Queue guard (plan 2.0): a handler pinned to a queue runs only when it is consumed from that queue.

`payments.*` handlers sit on the `payments` queue so only the isolated `worker-payments` (Tor, no
clearnet) runs them. A row pushed onto the default queue - by a bug or by any process with DB and Redis
write access - must not run on the general worker, which has clearnet egress. The tests use the
synchronous RQ queue from conftest (`RQ_SYNC`), so `rq.get_current_job()` is set exactly as on a worker.
"""
import logging

import pytest

from app.extensions import db
from app.jobs import core
from app.models import Job

SECRET = "params-must-never-be-logged-7f3a"


@pytest.fixture
def pinned():
    calls: list[dict] = []

    @core.handler("test.pinned", queue="payments", max_attempts=3)
    def fn(params, job):
        calls.append(dict(params))
        return {"ok": True}

    try:
        yield calls
    finally:
        core.HANDLERS.pop("test.pinned", None)
        core.bind_worker_queues(None)


@pytest.fixture
def unpinned():
    calls: list[dict] = []

    @core.handler("test.unpinned", max_attempts=1)
    def fn(params, job):
        calls.append(dict(params))
        return {"ok": True}

    try:
        yield calls
    finally:
        core.HANDLERS.pop("test.unpinned", None)
        core.bind_worker_queues(None)


def _new_job(type_: str) -> int:
    job, created = core.create_job(type_, {"token": SECRET})
    db.session.commit()
    assert created
    return job.id


def _consume_from(queue_name: str, job_id: int) -> None:
    """Put the job id on `queue_name` and run it the way an RQ worker of that queue would."""
    core._queue(queue_name).enqueue(core.run_job, job_id, job_id=f"{queue_name}-{job_id}-0")


def _reload(job_id: int) -> Job:
    db.session.expire_all()
    job = db.session.get(Job, job_id)
    assert job is not None
    return job


def test_pinned_handler_from_default_queue_is_refused(app, pinned, caplog):
    caplog.set_level(logging.DEBUG)
    with app.test_request_context():
        job_id = _new_job("test.pinned")
        _consume_from(app.config["RQ_QUEUE"], job_id)
        job = _reload(job_id)
        assert job.status == "failed" and job.error == "wrong_queue"
        assert job.attempts == 0 and job.started_at is None and job.finished_at is not None
        assert job.result in (None, {})
    assert pinned == []  # the handler never ran
    assert "wrong queue" in caplog.text
    assert SECRET not in caplog.text


def test_refused_job_is_not_retried_and_stays_failed(app, pinned):
    with app.test_request_context():
        job_id = _new_job("test.pinned")
        _consume_from(app.config["RQ_QUEUE"], job_id)
        _consume_from(app.config["RQ_QUEUE"], job_id)  # a second copy finds a failed row: no-op
        _consume_from("payments", job_id)  # nor can the right worker resurrect it
        job = _reload(job_id)
        assert job.status == "failed" and job.error == "wrong_queue" and job.attempts == 0
    assert pinned == []


def test_pinned_handler_from_its_own_queue_runs(app, pinned):
    with app.test_request_context():
        job_id = _new_job("test.pinned")
        _consume_from("payments", job_id)
        job = _reload(job_id)
        assert job.status == "succeeded" and job.attempts == 1 and job.error == ""
    assert pinned == [{"token": SECRET}]


def test_push_routes_pinned_handler_to_its_queue(app, pinned, monkeypatch):
    used: list[str | None] = []
    real_queue = core._queue

    def spy(queue_name=None):
        used.append(queue_name)
        return real_queue(queue_name)

    monkeypatch.setattr(core, "_queue", spy)
    with app.test_request_context():
        job, created = core.enqueue("test.pinned", {"token": SECRET})
        assert created
        assert core.rq_id(job).startswith("payments-")
        job = _reload(job.id)
        assert job.status == "succeeded"
    assert used == ["payments"]
    assert pinned == [{"token": SECRET}]


def test_pinned_handler_run_inline_is_refused(app, pinned, caplog):
    """Outside an RQ job (`run_job` called in-process) the queue is unknown: fail closed."""
    caplog.set_level(logging.DEBUG)
    with app.test_request_context():
        job_id = _new_job("test.pinned")
        core.run_job(job_id)
        job = _reload(job_id)
        assert job.status == "failed" and job.error == "wrong_queue"
    assert pinned == []
    assert SECRET not in caplog.text


def test_handler_without_queue_is_unaffected(app, unpinned):
    with app.test_request_context():
        queued, _ = core.enqueue("test.unpinned", {"token": SECRET})  # default queue via push()
        inline_id = _new_job("test.unpinned")
        core.run_job(inline_id)  # in-process, as the platform reset runs backup.create
        other_id = _new_job("test.unpinned")
        _consume_from("payments", other_id)  # an unpinned job is not bound to any queue
        for job_id in (queued.id, inline_id, other_id):
            job = _reload(job_id)
            assert job.status == "succeeded", job_id
    assert len(unpinned) == 3


def test_bound_worker_queues_defeat_a_forged_origin(app, pinned):
    """`origin` is read back from Redis, so a Redis writer could label a job pushed onto the default
    queue as `payments`. A worker that bound its own queue list refuses it anyway."""
    with app.test_request_context():
        core.bind_worker_queues([app.config["RQ_QUEUE"]])  # the general worker
        job_id = _new_job("test.pinned")
        _consume_from("payments", job_id)  # origin says payments, the process consumes default
        job = _reload(job_id)
        assert job.status == "failed" and job.error == "wrong_queue"
    assert pinned == []


def test_bound_payments_worker_runs_its_jobs(app, pinned):
    with app.test_request_context():
        core.bind_worker_queues(["payments"])
        job_id = _new_job("test.pinned")
        _consume_from("payments", job_id)
        assert _reload(job_id).status == "succeeded"
    assert pinned == [{"token": SECRET}]


def test_bound_payments_worker_refuses_unpinned_jobs(app, unpinned):
    """A general job (e.g. a webhook) pushed onto the payments queue must not run on the isolated
    worker, which can reach MoneroPay and Tor."""
    with app.test_request_context():
        core.bind_worker_queues(["payments"])
        job_id = _new_job("test.unpinned")
        _consume_from("payments", job_id)
        job = _reload(job_id)
        assert job.status == "failed" and job.error == "wrong_queue"
    assert unpinned == []


def test_worker_cli_binds_its_queue(app, monkeypatch):
    import rq

    bound: list = []
    monkeypatch.setattr(core, "bind_worker_queues", lambda names: bound.append(list(names)))
    monkeypatch.setattr(rq.Worker, "work", lambda self, **kw: None)
    result = app.test_cli_runner().invoke(args=["jobs", "worker", "--burst", "--queue", "telegram"])
    assert result.exit_code == 0, result.output
    assert bound == [["telegram"]]
