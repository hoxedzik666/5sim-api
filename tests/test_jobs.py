"""Job lifecycle (idempotency, retries, cancel), handlers with mocked outbound calls, and the scheduler."""
from datetime import timedelta
from decimal import Decimal

import pytest

from app.extensions import db
from app.jobs import core
from app.models import Alert, Budget, Integration, Job, Monitor, MonitorCheck, Schedule, UsageRecord
from app.services.outbound import CheckResult


@pytest.fixture
def integration(app):
    with app.app_context():
        i = Integration(name="API", provider="generic_rest", base_url="https://api.example.com", health_path="/health",
                        auth_type="none", cost_per_call=Decimal("0.02"))
        db.session.add(i)
        db.session.commit()
        return i.id


def test_idempotency_key_returns_existing_job(app):
    with app.test_request_context():
        first, created1 = core.create_job("maintenance.prune", {}, idempotency_key="k1")
        second, created2 = core.create_job("maintenance.prune", {}, idempotency_key="k1")
        assert created1 and not created2 and first.id == second.id


def test_integration_test_job_succeeds_and_records_usage(app, admin, integration, monkeypatch):
    from app.services import outbound

    monkeypatch.setattr(outbound, "test_integration", lambda i: CheckResult(True, 200, 42, "HTTP 200"))
    resp = admin.post(f"/api/v1/integrations/{integration}/test")
    assert resp.status_code == 202
    job = admin.get(f"/api/v1/jobs/{resp.get_json()['id']}").get_json()
    assert job["status"] == "succeeded" and job["result"]["ok"] is True
    with app.app_context():
        i = db.session.get(Integration, integration)
        assert i.last_test_ok is True
        usage = db.session.scalars(db.select(UsageRecord)).one()
        assert usage.cost == Decimal("0.02") and usage.source == "job"


def test_failing_job_retries_then_fails(app, monkeypatch):
    calls = []

    @core.handler("test.flaky", max_attempts=3)
    def flaky(params, job):
        calls.append(job.attempts)
        raise RuntimeError("upstream exploded with secret=abc")

    try:
        with app.test_request_context():
            job, _ = core.enqueue("test.flaky", {})
            db.session.expire_all()
            job = db.session.get(Job, job.id)
            assert job.status == "failed" and job.attempts == 3 and len(calls) == 3
            assert "abc" not in job.error
    finally:
        core.HANDLERS.pop("test.flaky", None)


def test_cancel_queued_job_and_worker_skips_it(app, admin):
    with app.test_request_context():
        job, _ = core.create_job("maintenance.prune", {})
        db.session.commit()
        job_id = job.id
    resp = admin.post(f"/api/v1/jobs/{job_id}/cancel")
    assert resp.status_code == 200 and resp.get_json()["status"] == "cancelled"
    with app.test_request_context():
        core.run_job(job_id)
        assert db.session.get(Job, job_id).status == "cancelled"
    assert admin.post(f"/api/v1/jobs/{job_id}/cancel").status_code == 409
    retried = admin.post(f"/api/v1/jobs/{job_id}/retry")
    assert retried.status_code == 202 and retried.get_json()["id"] != job_id


def test_manual_run_validates_type_and_target(app, operator, integration, monkeypatch):
    from app.services import outbound

    monkeypatch.setattr(outbound, "test_integration", lambda i: CheckResult(False, 500, 10, "HTTP 500"))
    assert operator.post("/api/v1/jobs", json={"type": "maintenance.prune"}).status_code == 403  # not manual
    assert operator.post("/api/v1/jobs", json={"type": "backup.create"}).status_code == 403  # needs settings.manage
    assert operator.post("/api/v1/jobs", json={"type": "integration.test"}).status_code == 422
    ok = operator.post("/api/v1/jobs", json={"type": "integration.test", "target_id": integration, "idempotency_key": "x"})
    assert ok.status_code == 202
    assert operator.post("/api/v1/jobs", json={"type": "integration.test", "target_id": integration,
                                               "idempotency_key": "x"}).status_code == 409


@pytest.mark.parametrize("job_type", ["tg_generator", "tg_manual_login", "tg_import_session", "tg_cleanup"])
def test_telegram_jobs_cannot_be_started_without_their_form(app, admin, job_type):
    # They need product/phone/session parameters that only their own pages supply; started from
    # the generic "run job" form they failed with KeyError: 'product_id' (jobs 185/193/200).
    assert admin.post("/api/v1/jobs", json={"type": job_type}).status_code == 403
    page = admin.client.get("/jobs/").get_data(as_text=True)
    run_form = page.split('id="run-type"')[1].split("</select>")[0]
    assert "integration.test" in run_form and f'value="{job_type}"' not in run_form


def test_monitor_opens_alert_after_threshold_and_resolves(app, monkeypatch):
    from app.services import outbound

    results = iter([CheckResult(False, 503, 5, "HTTP 503"), CheckResult(False, 503, 5, "HTTP 503"),
                    CheckResult(True, 200, 5, "HTTP 200")])
    monkeypatch.setattr(outbound, "http_check", lambda *a, **kw: next(results))
    with app.test_request_context():
        m = Monitor(name="Site", kind="http", target="https://example.com", failure_threshold=2)
        db.session.add(m)
        db.session.commit()
        for _ in range(2):
            core.enqueue("monitor.check", {"monitor_id": m.id})
        alert = db.session.scalars(db.select(Alert)).one()
        assert alert.status == "open" and alert.severity == "critical"
        core.enqueue("monitor.check", {"monitor_id": m.id})
        db.session.expire_all()
        assert db.session.get(Alert, alert.id).status == "resolved"
        assert db.session.get(Monitor, m.id).last_status == "up"
        assert db.session.scalar(db.select(db.func.count(MonitorCheck.id))) == 3


def test_budget_evaluation_alerts_once_per_month(app):
    with app.test_request_context():
        db.session.add_all([Budget(name="B", scope="global", limit_amount=Decimal("10"), currency="USD", alert_threshold_pct=50),
                            UsageRecord(metric="api_call", quantity=1, unit_cost=6, cost=Decimal("6"), currency="USD")])
        db.session.commit()
        core.enqueue("budget.evaluate", {})
        core.enqueue("budget.evaluate", {})
        assert db.session.scalar(db.select(db.func.count(Alert.id))) == 1


def test_scheduler_enqueues_due_schedule_once(app, integration, monkeypatch):
    from app.jobs import scheduler
    from app.services import outbound

    monkeypatch.setattr(outbound, "test_integration", lambda i: CheckResult(True, 200, 1, "ok"))
    with app.test_request_context():
        now = core.now()
        s = Schedule(name="hourly", job_type="integration.test", params={"integration_id": integration},
                     interval_s=3600, enabled=True, next_run_at=now - timedelta(seconds=5))
        db.session.add(s)
        db.session.commit()
        jobs1 = scheduler.tick(now)
        jobs2 = scheduler.tick(now)
        types = [j.type for j in jobs1]
        assert "integration.test" in types
        assert "integration.test" not in [j.type for j in jobs2]
        db.session.expire_all()
        s = db.session.get(Schedule, s.id)
        assert s.next_run_at > now and s.last_job_id is not None


def test_job_api_lists_and_filters(app, admin):
    with app.test_request_context():
        core.create_job("maintenance.prune", {})
        db.session.commit()
    body = admin.get("/api/v1/jobs?status=queued").get_json()
    assert body["total"] == 1 and body["items"][0]["type"] == "maintenance.prune"
    assert admin.get("/api/v1/jobs?status=failed").get_json()["total"] == 0


def test_queue_and_rq_ids_are_namespaced_per_database(app):
    from app.config import _queue_name

    assert _queue_name("postgresql+psycopg2://u:p@h:5432/appdb") == "hub-appdb"
    assert _queue_name("postgresql+psycopg2://u:p@h:5432/other?sslmode=require") == "hub-other"
    with app.test_request_context():
        job, _ = core.create_job("maintenance.prune", {})
        db.session.flush()
        assert core.rq_id(job).startswith(app.config["RQ_QUEUE"] + "-")


def test_worker_ignores_job_ids_from_another_database(app, caplog):
    with app.test_request_context():
        core.run_job(987654)
    assert "not found in this database" in caplog.text


def test_permanent_errors_fail_without_retry(app):
    with app.test_request_context():
        bot = Integration(name="bot", provider="telegram_bot", base_url="https://api.telegram.org", auth_type="telegram_bot")
        db.session.add(bot)
        db.session.commit()
        job, _ = core.enqueue("bot.sync", {"integration_id": bot.id})
        db.session.expire_all()
        job = db.session.get(Job, job.id)
        assert job.status == "failed" and job.attempts == 1 and "missing_secret" in job.error
