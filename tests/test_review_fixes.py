"""Regression tests for the findings of the security and code reviews (December 2026)."""
import json
import socket
from datetime import timedelta
from io import BytesIO

import pytest
import requests

from app.extensions import db
from app.jobs import core
from app.models import Job, Project
from app.services import outbound
from tests.conftest import csrf_token, make_user

TOKEN = "test-token-" + "abcdefghijklmnopqrstuvwxyz123456"  # built at runtime so secret scanners stay quiet


def _integration(admin, **extra):
    payload = {"name": "API", "provider": "generic_rest", "base_url": "https://api.example.com",
               "auth_type": "bearer", "secret": TOKEN, **extra}
    resp = admin.post("/api/v1/integrations", json=payload)
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()


# ── Security ────────────────────────────────────────────────────────────────
def test_changing_integration_target_requires_the_secret_again(app, operator, admin):
    body = _integration(admin)
    url = f"/api/v1/integrations/{body['id']}"
    moved = operator.patch(url, json={"base_url": "https://attacker.example"})
    assert moved.status_code == 422 and moved.get_json()["error"]["fields"] == {"secret": "required_on_target_change"}
    assert operator.patch(url, json={"auth_type": "header", "auth_header": "X-Key"}).status_code == 422
    assert operator.patch(url, json={"name": "Renamed"}).status_code == 200  # harmless edits still work
    assert operator.patch(url, json={"base_url": "https://new.example", "secret": "another-long-secret-value-1"}).status_code == 200


def _fake_dns(monkeypatch, mapping):
    def getaddrinfo(host, port, *a, **kw):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (mapping[host], port))]
    monkeypatch.setattr(outbound.socket, "getaddrinfo", getaddrinfo)


class _Resp:
    def __init__(self, status, location=None):
        self.status_code = status
        self.headers = {"Location": location} if location else {}
        self.is_redirect = location is not None

    def close(self):
        pass


def test_credentials_are_not_forwarded_on_cross_origin_redirect(app, monkeypatch):
    _fake_dns(monkeypatch, {"api.example.com": "93.184.216.34", "other.example.net": "93.184.216.35"})
    seen = []

    def fake_get(self, url, headers=None, auth=None, **kw):
        seen.append((url, dict(headers or {}), auth))
        return _Resp(302, "https://other.example.net/x") if "api.example.com" in url else _Resp(200)

    monkeypatch.setattr(requests.Session, "get", fake_get)
    with app.app_context():
        result = outbound.http_check("https://api.example.com/health", headers={"X-Api-Key": "k"}, auth=("u", "p"))
    assert result.ok
    assert seen[0][1] == {"X-Api-Key": "k"} and seen[0][2] == ("u", "p")
    assert seen[1][0] == "https://other.example.net/x" and seen[1][1] == {} and seen[1][2] is None


@pytest.mark.parametrize("address", ["169.254.169.254", "0.0.0.0", "224.0.0.1"])  # noqa: S104 - test data
def test_link_local_and_metadata_destinations_are_blocked(app, monkeypatch, address):
    _fake_dns(monkeypatch, {"meta.example": address})
    monkeypatch.setattr(requests.Session, "get", lambda *a, **kw: pytest.fail("must not connect"))
    with app.app_context():
        result = outbound.http_check("http://meta.example/latest")
    assert not result.ok and result.message == "blocked_destination"


def test_redirect_to_metadata_is_blocked(app, monkeypatch):
    _fake_dns(monkeypatch, {"api.example.com": "93.184.216.34", "meta.example": "169.254.169.254"})
    monkeypatch.setattr(requests.Session, "get", lambda self, url, **kw: _Resp(302, "http://meta.example/"))
    with app.app_context():
        assert outbound.http_check("https://api.example.com/").message == "blocked_destination"


def test_ip_limit_is_looser_than_account_limit(app):
    for i in range(7):
        make_user(app, f"u{i}@example.com")
    client = app.test_client()
    for i in range(7):  # 7 different accounts from one shared address: not a global lockout
        resp = client.post("/login", data={"email": f"u{i}@example.com", "password": "wrong password!",
                                           "csrf_token": csrf_token(client)})
        assert resp.status_code == 401


def test_retry_and_run_now_respect_the_job_type_permission(app, operator, admin):
    with app.test_request_context():
        job, _ = core.create_job("backup.create", {})
        job.status = "failed"
        db.session.commit()
        job_id = job.id
    assert operator.post(f"/api/v1/jobs/{job_id}/retry").status_code == 403
    sched = admin.post("/api/v1/schedules", json={"name": "nightly", "job_type": "backup.create", "interval_min": 1440})
    assert sched.status_code == 201, sched.get_json()
    resp = operator.post(f"/schedules/{sched.get_json()['id']}/run")
    assert resp.status_code == 403


def test_csv_export_escapes_all_formula_prefixes():
    from app.common.exports import csv_safe

    for value in ("\t=cmd", "\r=cmd", "|cmd", "@SUM(1)", "=HYPERLINK(\"http://evil\")", "-2+3"):
        assert csv_safe(value).startswith("'"), value
    assert csv_safe("plain") == "plain"


def test_basic_auth_and_short_secrets_show_no_characters(app, admin):
    basic = _integration(admin, name="B", auth_type="basic", secret="user:password-1234567890")
    assert basic["secret"]["hint"] == "••••"
    short = _integration(admin, name="S", secret="short-token-12")
    assert short["secret"]["hint"] == "••••"


def test_text_logs_are_redacted(caplog):
    import logging

    from app.common.logs import RedactingFormatter

    record = logging.LogRecord("x", logging.INFO, __file__, 1, "Authorization: Bearer abcdefghijk", None, None)
    assert "abcdefghijk" not in RedactingFormatter("%(message)s").format(record)


# ── Correctness ─────────────────────────────────────────────────────────────
def test_config_import_is_atomic_and_type_checked(app, admin):
    def upload(data):
        return admin.post("/settings/import", data={"file": (BytesIO(json.dumps(data).encode()), "c.json")},
                          content_type="multipart/form-data")

    base = {"format": "delivery-hub-config"}
    bad_row = {**base, "projects": [{"name": "Kept?", "slug": "kept"}, {"name": "bad", "slug": "NOT A SLUG"}]}
    assert upload(bad_row).status_code in (302, 422)
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(Project.id))) == 0  # nothing half-imported
    assert upload({**base, "projects": {"not": "a list"}}).status_code in (302, 422)
    assert upload({**base, "projects": ["not a dict"]}).status_code in (302, 422)
    assert upload({"format": "something-else", "projects": []}).status_code in (302, 422)


def test_cancel_wins_over_a_running_job(app):
    with app.test_request_context():
        job, _ = core.create_job("maintenance.prune", {})
        db.session.commit()
        assert core._transition(job.id, ("queued",), status="running")
        db.session.commit()
        assert core.cancel(job) is True
        db.session.commit()
        # a stale worker finishing afterwards must not overwrite the cancel
        assert core._transition(job.id, ("running",), status="succeeded") is False
        db.session.commit()
        assert db.session.get(Job, job.id).status == "cancelled"
        assert core.cancel(job) is False


def test_user_idempotency_keys_cannot_claim_system_keys(app, operator, admin):
    integ = _integration(admin)
    resp = operator.post("/api/v1/jobs", json={"type": "integration.test", "target_id": integ["id"],
                                               "idempotency_key": "system:maintenance.prune:1"})
    assert resp.status_code == 202
    with app.app_context():
        key = db.session.get(Job, resp.get_json()["id"]).idempotency_key
    assert key.startswith("user:") and not key.startswith("system:")


def test_not_null_clear_is_a_validation_error(app, admin):
    body = _integration(admin)
    assert admin.patch(f"/api/v1/integrations/{body['id']}", json={"name": None}).status_code == 422


def test_renaming_a_schedule_keeps_its_next_run(app, admin):
    with app.test_request_context():
        start = core.now()
    s = admin.post("/api/v1/schedules", json={"name": "s", "job_type": "backup.create", "interval_min": 60,
                                                   "enabled": True}).get_json()
    assert s["next_run_at"] is not None
    renamed = admin.patch(f"/api/v1/schedules/{s['id']}", json={"name": "s2", "interval_min": 60, "enabled": True}).get_json()
    assert renamed["next_run_at"] == s["next_run_at"]
    past = (start - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
    once = admin.post("/api/v1/schedules", json={"name": "once", "job_type": "backup.create", "run_at": past,
                                                     "enabled": True})
    assert once.status_code == 422 and once.get_json()["error"]["fields"] == {"run_at": "in_past"}
