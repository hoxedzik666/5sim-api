"""Owner tools: product deletion with links and stock, Telegram settings, platform status and the
integration "send test message" job. All outbound HTTP is mocked (see tests/test_actions.py)."""
from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from flask import template_rendered

from app.extensions import db
from app.models import AppSetting, AuditEvent, DeliveryLink, Integration, Job, Product, ProductAction, StockItem
from tests.test_actions import BOT_TOKEN, SIGNING_SECRET, FakeResponse, Outbound, bot_integration, table_dump, webhook_integration
from tests.test_delivery import add_stock, make_product, new_link


@pytest.fixture
def contexts(app):
    """(template name, context) of every template rendered during the test."""
    seen: list[tuple[str, dict]] = []

    def record(sender, template, context, **extra):
        seen.append((template.name, context))

    template_rendered.connect(record, app)
    yield seen
    template_rendered.disconnect(record, app)


def events(app, action: str) -> list[AuditEvent]:
    with app.app_context():
        rows = db.session.scalars(db.select(AuditEvent).where(AuditEvent.action == action).order_by(AuditEvent.id)).all()
        for row in rows:
            db.session.expunge(row)
        return list(rows)


def exists(app, model, obj_id) -> bool:
    with app.app_context():
        return db.session.get(model, obj_id) is not None


def count(app, model, **where) -> int:
    with app.app_context():
        query = db.select(db.func.count()).select_from(model)
        for key, value in where.items():
            query = query.where(getattr(model, key) == value)
        return int(db.session.scalar(query) or 0)


def set_link_status(app, link_id: int, status: str) -> None:
    with app.app_context():
        db.session.execute(db.update(DeliveryLink).where(DeliveryLink.id == link_id).values(status=status))
        db.session.commit()


def flashes(client) -> list[tuple[str, str]]:
    with client.session_transaction() as sess:
        return list(sess.get("_flashes", []))


# ── Product delete ───────────────────────────────────────────────────────────
def test_product_without_links_or_stock_is_deleted_with_products_write(app, operator):
    product = make_product(app, name="Empty")
    assert operator.delete(f"/api/v1/products/{product}").status_code == 204
    assert not exists(app, Product, product)
    [event] = events(app, "product.deleted")
    assert event.details["links"] == 0 and event.details["stock"] == 0


def test_product_with_links_and_stock_needs_admin_and_confirmation(app, admin, operator):
    product = make_product(app, name="Old bundle")
    add_stock(app, product, count=3)
    revoked_link, _ = new_link(admin, product)
    admin.post(f"/api/v1/links/{revoked_link}/revoke")
    active_link, _ = new_link(admin, product)
    integration = webhook_integration(admin)
    resp = admin.post("/api/v1/actions", json={"product_id": product, "integration_id": integration, "kind": "webhook",
                                               "enabled": True})
    assert resp.status_code == 201

    denied = operator.delete(f"/api/v1/products/{product}", json={"confirm": "Old bundle"})
    assert denied.status_code == 403 and denied.get_json()["error"]["code"] == "delete_requires_admin"
    unconfirmed = admin.delete(f"/api/v1/products/{product}", json={"confirm": "old bundle"})
    assert unconfirmed.status_code == 409
    assert unconfirmed.get_json()["error"]["code"] == "delete_confirmation_required"
    assert exists(app, Product, product) and count(app, StockItem, product_id=product) == 3

    assert admin.delete(f"/api/v1/products/{product}", json={"confirm": "Old bundle"}).status_code == 204
    assert not exists(app, Product, product)
    assert count(app, StockItem, product_id=product) == 0
    assert count(app, DeliveryLink, product_id=product) == 0
    assert count(app, ProductAction, product_id=product) == 0
    [event] = events(app, "product.deleted")
    # The revoked link released its item: 2 available, 1 reserved by the active link.
    assert event.details == {"links": 2, "active_links_revoked": 1, "stock": 3, "stock_available": 2,
                             "stock_reserved": 1, "stock_delivered": 0}
    revoked = [e for e in events(app, "link.revoked") if e.details.get("reason") == "product_deleted"]
    assert [e.target_id for e in revoked] == [str(active_link)]
    assert KEY_IN_AUDIT not in table_dump(app, "audit_events")


KEY_IN_AUDIT = "BEGIN PGP"


def test_product_with_a_claimed_link_cannot_be_deleted(app, admin):
    product = make_product(app, name="In flight")
    add_stock(app, product)
    link_id, _ = new_link(admin, product)
    set_link_status(app, link_id, "claimed")
    resp = admin.delete(f"/api/v1/products/{product}", json={"confirm": "In flight"})
    assert resp.status_code == 409 and resp.get_json()["error"]["code"] == "product_handoff_in_progress"
    page = admin.post(f"/products/{product}/delete", data={"confirm": "In flight"})
    assert page.status_code == 302 and page.headers["Location"].endswith(f"/products/{product}")
    assert ("error", "flash.product_handoff_in_progress") in flashes(admin.client)
    assert exists(app, Product, product) and exists(app, DeliveryLink, link_id)
    assert events(app, "product.deleted") == []


def test_html_delete_with_stock_redirects_until_confirmed(app, admin):
    product = make_product(app, name="Shelf")
    add_stock(app, product, count=2)
    page = admin.post(f"/products/{product}/delete")
    assert page.status_code == 302 and page.headers["Location"].endswith(f"/products/{product}")
    assert ("error", "flash.delete_confirmation_required") in flashes(admin.client)
    page = admin.post(f"/products/{product}/delete", data={"confirm": "Shelf"})
    assert page.status_code == 302 and page.headers["Location"].endswith("/products/")
    assert not exists(app, Product, product)


def test_product_detail_shows_the_delete_impact(app, admin, operator, contexts):
    product = make_product(app, name="Impact")
    add_stock(app, product, count=2)
    new_link(admin, product)
    admin.get(f"/products/{product}")
    impact = next(ctx for name, ctx in contexts if name == "delivery/product_detail.html")["delete_impact"]
    assert impact == {"links": 1, "active_links": 1, "claimed_links": 0, "stock": 2, "stock_available": 1,
                      "stock_reserved": 1, "stock_delivered": 0, "orders": 0, "requires_confirm": True,
                      "can_force": True}
    contexts.clear()
    operator.get(f"/products/{product}")
    impact = next(ctx for name, ctx in contexts if name == "delivery/product_detail.html")["delete_impact"]
    assert impact["can_force"] is False


# ── Settings ─────────────────────────────────────────────────────────────────
def stored(app, key: str):
    with app.app_context():
        row = db.session.get(AppSetting, key)
        return None if row is None else row.value


def test_new_settings_have_defaults_and_validate(app, admin):
    body = admin.get("/api/v1/settings").get_json()
    assert body["sessions.backup_files"] is True and body["telegram.handoff_timeout_min"] == 10
    assert body["fivesim.default_country"] == "" and body["fivesim.default_operator"] == "any"
    assert body["public.support_contact"] == ""
    bad = admin.patch("/api/v1/settings", json={"telegram.handoff_timeout_min": 2})
    assert bad.status_code == 422 and "telegram.handoff_timeout_min" in bad.get_json()["error"]["fields"]
    ok = admin.patch("/api/v1/settings", json={"sessions.backup_files": False, "telegram.handoff_timeout_min": 15,
                                               "fivesim.default_country": "poland",
                                               "public.support_contact": "support@example.com"})
    assert ok.status_code == 200
    assert stored(app, "sessions.backup_files") is False and stored(app, "telegram.handoff_timeout_min") == 15


def test_settings_form_keeps_keys_it_did_not_post_and_reads_checkboxes(app, admin):
    admin.patch("/api/v1/settings", json={"retention.delivered_secret_days": 30, "fivesim.default_country": "poland"})
    # The retention form posts only its own fields: the others keep their stored values.
    resp = admin.post("/settings/", data={"retention.jobs_days": "60"})
    assert resp.status_code == 302
    assert stored(app, "retention.jobs_days") == 60
    assert stored(app, "retention.delivered_secret_days") == 30 and stored(app, "fivesim.default_country") == "poland"
    assert stored(app, "sessions.backup_files") is True
    # Checkbox convention: hidden "0" before the box; unticked → "0" only, ticked → "0" and "1".
    admin.post("/settings/", data={"sessions.backup_files": "0"})
    assert stored(app, "sessions.backup_files") is False
    admin.post("/settings/", data={"sessions.backup_files": ["0", "1"]})
    assert stored(app, "sessions.backup_files") is True
    bad = admin.post("/settings/", data={"telegram.handoff_timeout_min": "99"})
    assert bad.status_code == 422 and stored(app, "telegram.handoff_timeout_min") == 10


def test_settings_page_reports_platform_status_without_values(app, admin, contexts, tmp_path):
    app.config["SESSIONS_DIR"], before = str(tmp_path), app.config["SESSIONS_DIR"]
    try:
        html = admin.get("/settings/").get_data(as_text=True)
    finally:
        app.config["SESSIONS_DIR"] = before
    platform = next(ctx for name, ctx in contexts if name == "admin/settings.html")["platform"]
    assert [p["key"] for p in platform] == ["sessions_dir_writable", "encryption_key_set", "fivesim_key_set",
                                            "telegram_api_set", "public_base_url_set"]
    assert all(set(p) == {"key", "ok"} and isinstance(p["ok"], bool) for p in platform)
    assert platform[0]["ok"] is True
    assert str(tmp_path) not in html
    contexts.clear()
    admin.get("/settings/")  # SESSIONS_DIR of the test config cannot be created
    platform = next(ctx for name, ctx in contexts if name == "admin/settings.html")["platform"]
    assert platform[0] == {"key": "sessions_dir_writable", "ok": False}


def test_generator_form_gets_the_5sim_defaults(app, admin, contexts):
    admin.patch("/api/v1/settings", json={"fivesim.default_country": "poland", "fivesim.default_operator": "virtual4"})
    assert admin.get("/telegram/generator").status_code == 200
    ctx = next(ctx for name, ctx in contexts if name == "delivery/telegram_generator.html")
    assert ctx["defaults"] == {"country": "poland", "operator": "virtual4"}
    assert ctx["values"]["country"] == "poland" and ctx["values"]["operator"] == "virtual4"


def test_support_contact_reaches_public_templates(app, admin, contexts):
    from tests.test_delivery import buyer

    admin.patch("/api/v1/settings", json={"public.support_contact": "@help_desk"})
    product = make_product(app)
    add_stock(app, product)
    _, token = new_link(admin, product)
    buyer(app).get(f"/d/{token}")
    ctx = next(ctx for name, ctx in contexts if name == "public/landing.html")
    assert ctx["support_contact"] == "@help_desk"


# ── Integration "send test message" ──────────────────────────────────────────
def send_test_jobs(app) -> list[Job]:
    with app.app_context():
        jobs = db.session.scalars(db.select(Job).where(Job.type == "integration.send_test").order_by(Job.id)).all()
        for job in jobs:
            db.session.expunge(job)
        return list(jobs)


def test_send_test_message_through_a_telegram_bot(app, admin, monkeypatch):
    net = Outbound(monkeypatch, [FakeResponse(200, {"ok": True, "result": {"message_id": 7}})])
    bot = bot_integration(admin)
    resp = admin.post(f"/api/v1/integrations/{bot}/send-test", json={"chat_id": "-100123"})
    assert resp.status_code == 202 and resp.get_json()["type"] == "integration.send_test"
    [call] = net.calls
    assert call["url"] == f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    assert call["json"]["chat_id"] == "-100123"
    assert call["json"]["text"].startswith("Delivery Hub: test message 20")
    [job] = send_test_jobs(app)
    assert job.status == "succeeded" and job.result == {"ok": True, "status_code": 200, "message": "ok"}
    [event] = events(app, "integration.test_sent")
    assert event.details == {"ok": True}
    assert BOT_TOKEN not in table_dump(app, "jobs", "audit_events")


def test_send_test_needs_a_chat_id_or_the_bot_default(app, admin, monkeypatch):
    net = Outbound(monkeypatch, [FakeResponse(200, {"ok": True, "result": {}})])
    bot = bot_integration(admin)
    missing = admin.post(f"/api/v1/integrations/{bot}/send-test", json={})
    assert missing.status_code == 422 and missing.get_json()["error"]["fields"] == {"chat_id": "required"}
    page = admin.post(f"/integrations/{bot}/send-test", data={})
    assert page.status_code == 302 and page.headers["Location"].endswith(f"/integrations/{bot}")
    assert net.calls == []
    with app.app_context():
        integration = db.session.get(Integration, bot)
        integration.attributes = {**(integration.attributes or {}), "default_chat_id": "555"}
        db.session.commit()
    page = admin.post(f"/integrations/{bot}/send-test", data={})
    [job] = send_test_jobs(app)
    assert page.status_code == 302 and page.headers["Location"].endswith(f"/jobs/{job.id}")
    assert net.calls[0]["json"]["chat_id"] == "555"


def test_send_test_telegram_error_does_not_leak_the_token(app, admin, monkeypatch):
    Outbound(monkeypatch, [FakeResponse(400, {"ok": False, "description": f"chat not found bot{BOT_TOKEN}"})])
    bot = bot_integration(admin)
    admin.post(f"/api/v1/integrations/{bot}/send-test", json={"chat_id": "1"})
    [job] = send_test_jobs(app)
    assert job.status == "succeeded" and job.result["ok"] is False
    assert BOT_TOKEN not in json.dumps(job.result)
    assert BOT_TOKEN not in table_dump(app, "jobs", "audit_events")


def test_send_test_webhook_is_a_signed_ping(app, admin, monkeypatch):
    net = Outbound(monkeypatch, [FakeResponse(204)])
    hook = webhook_integration(admin)
    resp = admin.post(f"/api/v1/integrations/{hook}/send-test", json={"path": "/ping"})
    assert resp.status_code == 202
    [call] = net.calls
    assert call["url"] == "https://hooks.example.com/ping" and call["kw"].get("allow_redirects") is False
    headers, body = call["headers"], call["data"]
    expected = hmac.new(SIGNING_SECRET.encode(), headers["X-Hub-Timestamp"].encode() + b"." + body,
                        hashlib.sha256).hexdigest()
    assert headers["X-Hub-Signature"] == f"sha256={expected}"
    assert json.loads(body)["event"] == "test.ping"
    [job] = send_test_jobs(app)
    assert job.result == {"ok": True, "status_code": 204, "message": "HTTP 204"}
    assert SIGNING_SECRET not in table_dump(app, "jobs", "audit_events")


def test_send_test_to_a_blocked_destination_fails_permanently(app, admin, monkeypatch):
    net = Outbound(monkeypatch, [FakeResponse(200)], dns={"hooks.example.com": "169.254.169.254"})
    hook = webhook_integration(admin)
    admin.post(f"/api/v1/integrations/{hook}/send-test", json={})
    [job] = send_test_jobs(app)
    assert job.status == "failed" and "blocked_destination" in job.error and job.attempts == 1
    assert net.calls == []


def test_send_test_needs_permission(app, admin, viewer, monkeypatch):
    net = Outbound(monkeypatch, [FakeResponse(200, {"ok": True, "result": {}})])
    bot = bot_integration(admin)
    assert viewer.post(f"/api/v1/integrations/{bot}/send-test", json={"chat_id": "1"}).status_code == 403
    assert viewer.post(f"/integrations/{bot}/send-test", data={"chat_id": "1"}).status_code == 403
    assert net.calls == [] and send_test_jobs(app) == []
