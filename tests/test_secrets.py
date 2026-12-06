"""Integration secrets are encrypted, write-only and never leave the server."""
import json
import logging

from app.extensions import db
from app.models import AuditEvent, SecretRef

TOKEN = "test-token-" + "abcdefghijklmnopqrstuvwxyz123456"  # built at runtime so secret scanners stay quiet
BOT_TOKEN = "123456789:" + "Fake" * 9  # same shape as a Bot API token, not a real one


def _create(admin, **extra):
    payload = {"name": "Payments API", "provider": "generic_rest", "base_url": "https://api.example.com",
               "auth_type": "bearer", "secret": TOKEN, **extra}
    resp = admin.post("/api/v1/integrations", json=payload)
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()


def test_secret_is_masked_in_api_and_encrypted_at_rest(app, admin):
    body = _create(admin)
    assert TOKEN not in json.dumps(body)
    assert body["secret"] == {"set": True, "hint": "••••3456", "version": 1, "rotated_at": None}
    with app.app_context():
        ref = db.session.scalars(db.select(SecretRef)).one()
        assert TOKEN not in ref.ciphertext
        from app.common import crypto

        with app.test_request_context():
            assert crypto.decrypt(ref.ciphertext) == TOKEN


def test_secret_never_rendered_in_pages_exports_or_audit(app, admin):
    body = _create(admin)
    for path in (f"/integrations/{body['id']}", f"/integrations/{body['id']}/edit", "/integrations/",
                 "/settings/export", "/api/v1/config/export", f"/api/v1/integrations/{body['id']}", "/audit/"):
        assert TOKEN not in admin.get(path).get_data(as_text=True), path
    edit = admin.get(f"/integrations/{body['id']}/edit").get_data(as_text=True)
    assert 'type="password"' in edit and TOKEN[-4:] in edit  # only the hint
    with app.app_context():
        for event in db.session.scalars(db.select(AuditEvent)):
            assert TOKEN not in json.dumps(event.details)


def test_rotation_bumps_version_and_keeps_secret_hidden(app, admin):
    body = _create(admin)
    resp = admin.post(f"/api/v1/integrations/{body['id']}/rotate-secret", json={"secret": "new-secret-value-9999"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["secret"]["version"] == 2 and data["secret"]["hint"] == "••••9999"
    assert "new-secret-value" not in json.dumps(data)
    assert admin.post(f"/api/v1/integrations/{body['id']}/rotate-secret", json={}).status_code == 422


def test_secret_required_when_auth_needs_one(app, admin):
    resp = admin.post("/api/v1/integrations", json={"name": "x", "provider": "generic_rest",
                                                    "base_url": "https://a.example", "auth_type": "bearer"})
    assert resp.status_code == 422 and resp.get_json()["error"]["fields"] == {"secret": "required"}


def test_url_with_credentials_rejected(app, admin):
    resp = admin.post("/api/v1/integrations", json={"name": "x", "provider": "generic_rest",
                                                    "base_url": "https://user:pw@a.example"})
    assert resp.status_code == 422 and resp.get_json()["error"]["fields"]["base_url"] == "url_credentials_not_allowed"


def test_telegram_bot_forces_official_api(app, admin):
    resp = admin.post("/api/v1/integrations", json={"name": "Bot", "provider": "telegram_bot",
                                                    "base_url": "https://evil.example", "secret": BOT_TOKEN})
    body = resp.get_json()
    assert resp.status_code == 201 and body["base_url"] == "https://api.telegram.org"
    assert body["auth_type"] == "telegram_bot" and BOT_TOKEN not in json.dumps(body)


def test_delete_integration_removes_secret(app, admin):
    body = _create(admin)
    assert admin.delete(f"/api/v1/integrations/{body['id']}").status_code == 204
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(SecretRef.id))) == 0


def test_log_redaction():
    from app.common.logs import redact

    text = f"bot{BOT_TOKEN}/getMe failed; Authorization: Bearer {TOKEN}; password=hunter2hunter2 api_key=abc123"
    clean = redact(text)
    for leaked in (BOT_TOKEN, TOKEN, "hunter2hunter2", "abc123"):
        assert leaked not in clean


def test_outbound_errors_do_not_leak_bot_token(app, monkeypatch, caplog):
    import requests

    from app.services import outbound

    def boom(*a, **kw):
        raise requests.ConnectionError(f"https://api.telegram.org/bot{BOT_TOKEN}/getMe unreachable")

    monkeypatch.setattr(requests.Session, "post", boom)
    monkeypatch.setattr(requests.Session, "get", boom)
    with app.test_request_context(), caplog.at_level(logging.DEBUG):
        result = outbound.telegram_call(BOT_TOKEN, "getMe")
    assert not result.ok and BOT_TOKEN not in result.message and BOT_TOKEN not in caplog.text
