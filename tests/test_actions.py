"""Delivery Hub, Stage C (ADR-009): product actions (signed webhooks, Telegram messages), retries and
failure visibility. All outbound HTTP is mocked: DNS and `requests.Session.post` are patched."""
from __future__ import annotations

import hashlib
import hmac
import json
import socket

import pytest
import requests

from app.extensions import db
from app.models import AuditEvent, DeliveryLink, Job, StockItem
from app.services import outbound
from tests.test_delivery import PASSWORD, add_stock, buyer, claim, get_item, get_link, make_product, new_link

SIGNING_SECRET = "whsec-" + "q7Lp2Vx9Rt4Mn8Kc"  # built at runtime so secret scanners stay quiet
BOT_TOKEN = "123456789:" + "Fake" * 9  # Bot API token shape, not a real one
PUBLIC_IP = "93.184.216.34"


class _Raw:
    def __init__(self, body: bytes):
        self._body = body

    def read(self, n=-1, decode_content=False):
        return self._body[:n] if n and n > 0 else self._body


class FakeResponse:
    def __init__(self, status: int, body: dict | str = ""):
        self.status_code = status
        text = body if isinstance(body, str) else json.dumps(body)
        self.raw = _Raw(text.encode())
        self._text = text

    def json(self):
        return json.loads(self._text)

    def close(self):
        pass


class Outbound:
    """Records every POST and answers from a queue of responses (the last one repeats)."""

    def __init__(self, monkeypatch, responses, dns=None):
        self.calls: list[dict] = []
        self.responses = list(responses)
        mapping = {"hooks.example.com": PUBLIC_IP, "api.telegram.org": "149.154.167.220", **(dns or {})}

        def getaddrinfo(host, port, *a, **kw):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (mapping[host], port))]

        def post(session, url, data=None, json=None, headers=None, **kw):
            self.calls.append({"url": url, "data": data, "json": json, "headers": dict(headers or {}), "kw": kw})
            return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]

        monkeypatch.setattr(outbound.socket, "getaddrinfo", getaddrinfo)
        monkeypatch.setattr(requests.Session, "post", post)
        monkeypatch.setattr(requests.Session, "get", lambda *a, **kw: pytest.fail("unexpected GET"))


def webhook_integration(admin, base_url="https://hooks.example.com") -> int:
    resp = admin.post("/api/v1/integrations", json={"name": "Fulfilment", "provider": "generic_rest", "base_url": base_url,
                                                    "auth_type": "bearer", "secret": SIGNING_SECRET})
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()["id"]


def bot_integration(admin) -> int:
    resp = admin.post("/api/v1/integrations", json={"name": "Shop bot", "provider": "telegram_bot", "secret": BOT_TOKEN})
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()["id"]


def add_action(admin, product_id: int, integration_id: int, **fields) -> int:
    # `enabled` is sent explicitly: the validator treats a missing bool as an unticked checkbox (False).
    payload = {"product_id": product_id, "integration_id": integration_id, "kind": "webhook", "enabled": True, **fields}
    resp = admin.post("/api/v1/actions", json=payload)
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()["id"]


def sold(app, admin, *, action_only: bool = False, **action_fields) -> tuple[int, str, int | None]:
    """A product with one webhook action and one link; returns (link_id, token, stock_item_id)."""
    product = make_product(app, kind="action_only" if action_only else "secret_bundle")
    item = None if action_only else add_stock(app, product)[0]
    add_action(admin, product, webhook_integration(admin), path="/orders", **action_fields)
    link_id, token = new_link(admin, product, note="order 42")
    return link_id, token, item


def action_jobs(app) -> list[Job]:
    with app.app_context():
        jobs = db.session.scalars(db.select(Job).where(Job.type == "delivery.action").order_by(Job.id)).all()
        for job in jobs:
            db.session.expunge(job)
        return list(jobs)


def audit(app, action: str) -> list[AuditEvent]:
    with app.app_context():
        rows = db.session.scalars(db.select(AuditEvent).where(AuditEvent.action == action).order_by(AuditEvent.id)).all()
        for row in rows:
            db.session.expunge(row)
        return list(rows)


def table_dump(app, *tables: str) -> str:
    with app.app_context():
        return json.dumps([r[0] for t in tables
                           for r in db.session.execute(db.text(f"SELECT row_to_json(x)::text FROM {t} x"))])  # noqa: S608


# ── Webhooks ─────────────────────────────────────────────────────────────────
def test_webhook_is_hmac_signed_and_verifiable(app, admin, monkeypatch):
    net = Outbound(monkeypatch, [FakeResponse(200, {"ok": True})])
    link_id, token, _ = sold(app, admin)
    assert claim(buyer(app), token).status_code == 303
    [call] = net.calls
    assert call["url"] == "https://hooks.example.com/orders"
    assert call["kw"].get("allow_redirects") is False and call["kw"].get("timeout")
    headers, body = call["headers"], call["data"]
    expected = hmac.new(SIGNING_SECRET.encode(), headers["X-Hub-Timestamp"].encode() + b"." + body, hashlib.sha256).hexdigest()
    assert headers["X-Hub-Signature"] == f"sha256={expected}"
    assert hmac.compare_digest(headers["X-Hub-Signature"], "sha256=" + expected)
    wrong = hmac.new(b"other-secret", headers["X-Hub-Timestamp"].encode() + b"." + body, hashlib.sha256).hexdigest()
    assert headers["X-Hub-Signature"] != f"sha256={wrong}"
    event = json.loads(body)
    assert event["event"] == "delivery.claimed" and event["delivery_id"] == link_id and event["note"] == "order 42"
    assert headers["X-Hub-Delivery"] == f"{link_id}:{event['action_id']}"
    assert SIGNING_SECRET not in body.decode() and PASSWORD not in body.decode() and token not in body.decode()
    [job] = action_jobs(app)
    assert job.status == "succeeded" and job.attempts == 1
    assert len(audit(app, "action.succeeded")) == 1
    assert SIGNING_SECRET not in table_dump(app, "jobs", "audit_events")


def test_5xx_is_retried_without_a_second_delivery(app, admin, monkeypatch):
    net = Outbound(monkeypatch, [FakeResponse(503), FakeResponse(502), FakeResponse(200)])
    link_id, token, item_id = sold(app, admin)
    claim(buyer(app), token)
    assert len(net.calls) == 3
    assert len({c["headers"]["X-Hub-Delivery"] for c in net.calls}) == 1  # same delivery id on every retry
    [job] = action_jobs(app)
    assert job.status == "succeeded" and job.attempts == 3
    assert len(audit(app, "action.failed")) == 2 and len(audit(app, "action.succeeded")) == 1
    assert len(audit(app, "link.delivered")) == 1 and len(audit(app, "link.claimed")) == 1
    link = get_link(app, link_id)
    assert link.status == "delivered"
    assert get_item(app, item_id).status == "delivered"
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(StockItem.id)).where(StockItem.status == "delivered")) == 1


def test_a_second_claim_does_not_fire_actions_again(app, admin, monkeypatch):
    net = Outbound(monkeypatch, [FakeResponse(200)])
    _, token, _ = sold(app, admin)
    claim(buyer(app), token)
    claim(buyer(app), token)
    assert len(net.calls) == 1 and len(action_jobs(app)) == 1


@pytest.mark.parametrize("address", ["169.254.169.254", "0.0.0.0", "224.0.0.1"])  # noqa: S104 - test data
def test_link_local_destination_is_refused_and_not_retried(app, admin, monkeypatch, address):
    net = Outbound(monkeypatch, [FakeResponse(200)], dns={"hooks.example.com": address})
    link_id, token, item_id = sold(app, admin)
    claim(buyer(app), token)
    assert net.calls == []  # never connected
    [job] = action_jobs(app)
    assert job.status == "failed" and job.attempts == 1 and "blocked_destination" in job.error
    assert get_link(app, link_id).status == "delivered" and get_item(app, item_id).status == "delivered"


def test_outbound_check_refuses_metadata_address(app, monkeypatch):
    Outbound(monkeypatch, [FakeResponse(200)], dns={"meta.example": "169.254.169.254"})
    with app.app_context(), pytest.raises(outbound.BlockedDestination):
        outbound.post_webhook("http://meta.example/hook", b"{}", SIGNING_SECRET, delivery_id="1:1")
    with app.app_context(), pytest.raises(outbound.BlockedDestination):
        outbound.post_webhook("file:///etc/passwd", b"{}", SIGNING_SECRET, delivery_id="1:1")


def test_action_failure_keeps_delivery_and_is_visible(app, admin, monkeypatch, rendered):
    net = Outbound(monkeypatch, [FakeResponse(400, "bad request")])
    link_id, token, item_id = sold(app, admin)
    client = buyer(app)
    claim(client, token)
    assert len(net.calls) == 1  # 4xx is permanent: no retry
    [job] = action_jobs(app)
    assert job.status == "failed" and job.attempts == 1 and "HTTP 400" in job.error
    [event] = audit(app, "action.failed")
    assert event.target_id == str(link_id) and event.details["error"] == "PermanentJobError"
    # The buyer still has the goods.
    assert get_link(app, link_id).status == "delivered" and get_item(app, item_id).status == "delivered"
    rendered.clear()
    page = client.get(f"/d/{token}")
    assert rendered == ["public/content.html"] and PASSWORD in page.get_data(as_text=True)
    assert client.get(f"/d/{token}/status").get_json()["actions"] == {"pending": 0, "done": 0, "failed": 1}
    # ...and the seller sees the failure.
    from app.modules.delivery import delivery_overview

    with app.test_request_context():
        assert [j.id for j in delivery_overview()["failed_actions"]] == [job.id]
    assert admin.get("/").status_code == 200
    assert admin.get(f"/api/v1/links/{link_id}").get_json()["actions"]["failed"] == 1


def test_5xx_until_attempts_run_out_fails_the_job_but_not_the_delivery(app, admin, monkeypatch):
    net = Outbound(monkeypatch, [FakeResponse(500)])
    link_id, token, _ = sold(app, admin)
    claim(buyer(app), token)
    [job] = action_jobs(app)
    assert job.status == "failed" and job.attempts == job.max_attempts == len(net.calls) == 5
    assert get_link(app, link_id).status == "delivered" and len(audit(app, "link.delivered")) == 1


def test_show_result_is_shown_to_the_buyer_and_stored_encrypted(app, admin, monkeypatch, rendered):
    message = "Licence " + "LIC-7731-QQ"
    Outbound(monkeypatch, [FakeResponse(200, {"buyer_message": message, "internal": "not shown"})])
    link_id, token, _ = sold(app, admin, show_result=True)
    client = buyer(app)
    claim(client, token)
    with app.test_request_context():
        from app.services import delivery

        link = db.session.get(DeliveryLink, link_id)
        assert link.result_enc and message not in link.result_enc
        assert delivery.link_results(link) == [message]
    assert message not in table_dump(app, "delivery_links", "jobs", "audit_events")
    [job] = action_jobs(app)
    assert job.result["shown_to_buyer"] is True
    rendered.clear()
    page = client.get(f"/d/{token}").get_data(as_text=True)
    assert rendered == ["public/content.html"] and message in page and "not shown" not in page
    assert message not in buyer(app).get(f"/d/{token}").get_data(as_text=True)  # not without the claim cookie
    assert message not in admin.get(f"/links/{link_id}").get_data(as_text=True)


def test_result_is_not_shown_when_show_result_is_off(app, admin, monkeypatch):
    message = "Licence " + "LIC-0000-ZZ"
    Outbound(monkeypatch, [FakeResponse(200, {"buyer_message": message})])
    link_id, token, _ = sold(app, admin)
    client = buyer(app)
    claim(client, token)
    assert get_link(app, link_id).result_enc == ""
    assert message not in client.get(f"/d/{token}").get_data(as_text=True)


# ── Telegram ─────────────────────────────────────────────────────────────────
def test_telegram_message_uses_bot_api_with_chat_and_placeholders(app, admin, monkeypatch):
    net = Outbound(monkeypatch, [FakeResponse(200, {"ok": True, "result": {"message_id": 1}})])
    product = make_product(app, name="Course pack")
    add_stock(app, product)
    add_action(admin, product, bot_integration(admin), kind="telegram_message", chat_id="-1001234567",
               text="Sold {product} #{delivery_id} ({note}) at {claimed_at} {unknown} {product.__class__}")
    link_id, token = new_link(admin, product, note="order 42")
    claim(buyer(app), token)
    [call] = net.calls
    assert call["url"] == f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    assert call["json"]["chat_id"] == "-1001234567"
    claimed_at = get_link(app, link_id).claimed_at.isoformat()
    assert call["json"]["text"] == f"Sold Course pack #{link_id} (order 42) at {claimed_at} {{unknown}} {{product.__class__}}"
    [job] = action_jobs(app)
    assert job.status == "succeeded"
    assert BOT_TOKEN not in table_dump(app, "jobs", "audit_events", "delivery_links")


def test_telegram_api_error_is_retried_and_does_not_leak_token(app, admin, monkeypatch):
    net = Outbound(monkeypatch, [FakeResponse(400, {"ok": False, "description": f"chat not found for bot{BOT_TOKEN}"})])
    product = make_product(app)
    add_stock(app, product)
    add_action(admin, product, bot_integration(admin), kind="telegram_message", chat_id="1", text="hi")
    link_id, token = new_link(admin, product)
    claim(buyer(app), token)
    [job] = action_jobs(app)
    assert job.status == "failed" and len(net.calls) == job.max_attempts
    assert BOT_TOKEN not in job.error and BOT_TOKEN not in table_dump(app, "jobs", "audit_events")
    assert get_link(app, link_id).status == "delivered"


def test_action_requires_matching_integration(app, admin):
    product = make_product(app)
    hook, bot = webhook_integration(admin), bot_integration(admin)
    resp = admin.post("/api/v1/actions", json={"product_id": product, "integration_id": bot, "kind": "webhook"})
    assert resp.status_code == 422 and resp.get_json()["error"]["fields"] == {"integration_id": "webhook_integration_required"}
    resp = admin.post("/api/v1/actions", json={"product_id": product, "integration_id": hook, "kind": "telegram_message",
                                               "chat_id": "1", "text": "x"})
    assert resp.status_code == 422 and resp.get_json()["error"]["fields"] == {"integration_id": "bot_required"}


# ── action_only ──────────────────────────────────────────────────────────────
def test_action_only_product_needs_no_stock_and_claim_runs_actions(app, admin, monkeypatch, rendered):
    message = "Access granted: " + "room-55"
    net = Outbound(monkeypatch, [FakeResponse(200, {"buyer_message": message})])
    link_id, token, _ = sold(app, admin, action_only=True, show_result=True)
    link = get_link(app, link_id)
    assert link.stock_item_id is None and link.status == "active"
    assert net.calls == []  # creating the link runs nothing
    client = buyer(app)
    claim(client, token)
    assert len(net.calls) == 1 and get_link(app, link_id).status == "delivered"
    rendered.clear()
    page = client.get(f"/d/{token}")
    assert rendered == ["public/content.html"] and message in page.get_data(as_text=True)
    assert client.get(f"/d/{token}/key.asc").status_code == 404  # nothing to download
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(StockItem.id))) == 0
