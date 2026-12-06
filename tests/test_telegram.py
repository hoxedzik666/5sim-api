"""Tests for Telegram account delivery (Stage D — ADR-011).

Security invariants verified:
- session_string never appears in DB plaintext, API responses or buyer_content payload.
- OTP codes only in Redis with TTL, never in DB.
- Real Telegram and 5SIM are never called — always mocked.
"""
from __future__ import annotations

import base64
import json
from unittest.mock import MagicMock, patch

import pytest

from app.common import crypto
from app.extensions import db
from app.jobs.core import PermanentJobError
from app.models import DeliveryLink, Product, StockItem
from app.services import delivery
from tests.conftest import csrf_token

SESSION_STRING = "1BQAN_FAKE_SESSION_STRING_FOR_TESTS_ONLY"
PHONE = "+79001234567"


# ── Helpers ───────────────────────────────────────────────────────────────────

def make_tg_product(app, *, bundle_mode: str = "pool") -> int:
    with app.app_context():
        p = Product(name="TG Account", kind="telegram_account", bundle_mode=bundle_mode,
                    buyer_title="Your Telegram", buyer_instructions="", default_ttl_h=24,
                    default_max_views=3, is_active=True)
        db.session.add(p)
        db.session.commit()
        return p.id


def add_tg_stock_item(app, product_id: int) -> int:
    with app.test_request_context():
        product = db.session.get(Product, product_id)
        item = delivery.add_tg_stock(product, "test-account", PHONE, SESSION_STRING, "2fa-pass", None)
        db.session.commit()
        return item.id


def new_link(session, product_id: int) -> tuple[int, str]:
    resp = session.post("/api/v1/links", json={"product_id": product_id})
    assert resp.status_code == 201, resp.get_json()
    body = resp.get_json()
    return body["id"], body["url"].rsplit("/d/", 1)[1]


def buyer_client(app):
    client = app.test_client()
    client.environ_base["HTTP_X_CSRFTOKEN"] = csrf_token(client, "/login")
    return client


# ── 1. tg_import_session — valid session ─────────────────────────────────────

def test_import_session_valid(app):
    product_id = make_tg_product(app)
    session_b64 = base64.b64encode(SESSION_STRING.encode()).decode()

    with patch("app.services.telegram.validate_session", return_value=True), app.test_request_context():
        from app.jobs.core import create_job
        from app.jobs.handlers import tg_import_session

        db.session.get(Product, product_id)
        job, _ = create_job("tg_import_session", {})
        db.session.commit()
        job = db.session.get(type(job), job.id)

        params = {
            "product_id": product_id,
            "phone": PHONE,
            "session_b64": session_b64,
            "password_2fa": "mypass",
            "label": "test-import",
            "created_by": None,
        }
        result = tg_import_session(params, job)

    assert result is not None
    assert result["phone"] == PHONE[-4:]

    with app.app_context():
        item = db.session.scalar(db.select(StockItem).where(StockItem.label == "test-import"))
        assert item is not None
        # Payload is encrypted
        assert item.payload_enc
        assert SESSION_STRING not in item.payload_enc
        # Decrypt and verify session is there but not label
        payload = json.loads(crypto.decrypt(item.payload_enc))
        assert payload["session_string"] == SESSION_STRING
        assert payload["phone"] == PHONE
        assert item.label == "test-import"


# ── 2. tg_import_session — invalid session ───────────────────────────────────

def test_import_session_invalid(app):
    product_id = make_tg_product(app)
    session_b64 = base64.b64encode(b"bad-session").decode()

    with patch("app.services.telegram.validate_session", return_value=False), app.test_request_context():
        from app.jobs.core import create_job
        from app.jobs.handlers import tg_import_session

        job, _ = create_job("tg_import_session", {})
        db.session.commit()

        params = {
            "product_id": product_id,
            "phone": PHONE,
            "session_b64": session_b64,
            "password_2fa": "",
            "label": "bad-import",
            "created_by": None,
        }
        with pytest.raises(PermanentJobError, match="invalid_session"):
            tg_import_session(params, job)


# ── 3. tg_handoff — login detected ───────────────────────────────────────────

def test_handoff_login_detected(app, admin):
    """run_handoff_flow returns True → link transitions to delivered."""
    product_id = make_tg_product(app)
    item_id = add_tg_stock_item(app, product_id)
    link_id, _ = new_link(admin, product_id)

    # The buyer claims before starting the handoff; the job only delivers a claimed/handoff link.
    with app.app_context():
        db.session.execute(
            db.update(DeliveryLink).where(DeliveryLink.id == link_id).values(status="claimed")
        )
        db.session.commit()

    # Mock run_handoff_flow: call on_code callback, then return True (login detected)
    def _fake_flow(session_string, cfg, on_code):
        on_code("54321")
        return True

    with patch("app.services.telegram.run_handoff_flow", side_effect=_fake_flow), \
         app.test_request_context():
        from app.jobs.core import create_job
        from app.jobs.handlers import tg_handoff

        job, _ = create_job("tg_handoff", {})
        db.session.commit()

        params = {"link_id": link_id, "item_id": item_id}
        result = tg_handoff(params, job)

    assert result is not None
    assert result["delivered"] is True

    with app.app_context():
        link = db.session.get(DeliveryLink, link_id)
        assert link.status == "delivered"
        # Code was written to Redis by on_code callback
        r = app.extensions["hub_redis"]
        assert r.get(f"tg:code:{link_id}") == b"54321"


# ── 4. tg_handoff — timeout ───────────────────────────────────────────────────

def test_handoff_timeout(app, admin):
    """run_handoff_flow returns False (timeout) → link stays claimed, status timeout."""
    product_id = make_tg_product(app)
    item_id = add_tg_stock_item(app, product_id)
    link_id, _ = new_link(admin, product_id)

    with patch("app.services.telegram.run_handoff_flow", return_value=False), \
         app.test_request_context():
        from app.jobs.core import create_job
        from app.jobs.handlers import tg_handoff

        job, _ = create_job("tg_handoff", {})
        db.session.commit()

        params = {"link_id": link_id, "item_id": item_id}
        result = tg_handoff(params, job)

    assert result is not None
    assert result["delivered"] is False

    with app.app_context():
        link = db.session.get(DeliveryLink, link_id)
        assert link.status != "delivered"
        r = app.extensions["hub_redis"]
        status = r.get(f"tg:status:{link_id}")
        assert status == b"timeout"


# ── 5. tg_handoff — enqueue idempotency ──────────────────────────────────────

def test_handoff_enqueue_idempotent(app, admin):
    """Enqueuing tg_handoff twice with the same link_id uses an idempotency key → one job."""
    from app.jobs.core import enqueue as _enqueue

    product_id = make_tg_product(app)
    add_tg_stock_item(app, product_id)
    link_id, _ = new_link(admin, product_id)

    with app.test_request_context():
        ikey = f"tg_handoff:{link_id}"
        with patch("app.services.telegram.run_handoff_flow", return_value=False):
            job1, created1 = _enqueue("tg_handoff", {"link_id": link_id, "item_id": 1},
                                       idempotency_key=ikey)
            job2, created2 = _enqueue("tg_handoff", {"link_id": link_id, "item_id": 1},
                                       idempotency_key=ikey)
        job1_id, job2_id = job1.id, job2.id
    assert created1 is True
    assert created2 is False
    assert job1_id == job2_id


# ── 6. tg_generator — success ────────────────────────────────────────────────

def test_tg_generator_success(app):
    product_id = make_tg_product(app)

    mock_client = MagicMock()
    mock_client.check_order.return_value = {
        "status": "RECEIVED",
        "sms": [{"text": "Your code: 12345"}],
    }
    mock_client.finish_order.return_value = None

    with patch("app.services.fivesim.FiveSimClient", return_value=mock_client), \
         patch("app.services.telegram.start_session", return_value=SESSION_STRING), \
         app.test_request_context():
        from app.jobs.core import create_job
        from app.jobs.handlers import tg_generator

        job, _ = create_job("tg_generator", {})
        db.session.commit()

        params = {
            "product_id": product_id,
            "order_id": 999,
            "phone": PHONE,
            "phone_code_hash": "fakehash",
            "created_by": None,
        }
        result = tg_generator(params, job)

    assert result is not None
    assert result["order_id"] == 999
    mock_client.finish_order.assert_called_once_with(999)

    with app.app_context():
        item = db.session.scalar(db.select(StockItem).where(StockItem.label == "5sim-999"))
        assert item is not None
        payload = json.loads(crypto.decrypt(item.payload_enc))
        assert payload["session_string"] == SESSION_STRING


# ── 7. tg_generator — cancelled order ────────────────────────────────────────

def test_tg_generator_cancelled(app):
    product_id = make_tg_product(app)

    mock_client = MagicMock()
    mock_client.check_order.return_value = {"status": "CANCELLED"}

    with patch("app.services.fivesim.FiveSimClient", return_value=mock_client), \
         app.test_request_context():
        from app.jobs.core import create_job
        from app.jobs.handlers import tg_generator

        job, _ = create_job("tg_generator", {})
        db.session.commit()

        params = {
            "product_id": product_id,
            "order_id": 777,
            "phone": PHONE,
            "phone_code_hash": "fakehash",
            "created_by": None,
        }
        with pytest.raises(PermanentJobError, match="CANCELLED"):
            tg_generator(params, job)

    mock_client.cancel_order.assert_not_called()  # cancelled by 5SIM already


# ── 8. status endpoint — no cookie ───────────────────────────────────────────

def test_status_endpoint_no_cookie(app, admin):
    product_id = make_tg_product(app)
    add_tg_stock_item(app, product_id)
    _, token = new_link(admin, product_id)

    b = buyer_client(app)
    resp = b.get(f"/d/{token}/status")
    assert resp.status_code == 401


# ── 9. status endpoint — with valid claim cookie ─────────────────────────────

def test_status_endpoint_with_cookie(app, admin):
    product_id = make_tg_product(app)
    add_tg_stock_item(app, product_id)
    link_id, token = new_link(admin, product_id)

    b = buyer_client(app)
    # Claim the link to get the cookie (returns 303 SEE OTHER)
    resp = b.post(f"/d/{token}/claim")
    assert resp.status_code == 303

    # Set tg status manually (the tg_handoff job is not running in test)
    with app.app_context():
        r = app.extensions["hub_redis"]
        r.setex(f"tg:status:{link_id}", 600, "waiting")

    resp = b.get(f"/d/{token}/status")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["status"] == "waiting"
    assert body["code"] is None


# ── 10. session download endpoint ────────────────────────────────────────────

def test_session_download(app, admin):
    """POST /d/<token>/session returns session JSON, purges payload_enc, marks delivered."""
    product_id = make_tg_product(app)
    add_tg_stock_item(app, product_id)
    link_id, token = new_link(admin, product_id)

    b = buyer_client(app)
    b.post(f"/d/{token}/claim")

    fake_result = {
        "phone": PHONE,
        "session": SESSION_STRING,
        "username": "testuser",
        "first_name": "Test",
        "user_id": 123456,
        "api_id": 12345,
        "api_hash": "fakehash",
    }

    with patch("app.services.telegram.prepare_session_for_download", return_value=fake_result):
        resp = b.post(f"/d/{token}/session")

    assert resp.status_code == 200
    assert resp.mimetype == "application/json"
    assert "attachment" in resp.headers.get("Content-Disposition", "")

    body = json.loads(resp.get_data(as_text=True))
    assert body["session"] == SESSION_STRING  # file contains session

    # payload_enc must be purged after download
    with app.app_context():
        item = db.session.get(StockItem, (db.session.scalar(
            db.select(DeliveryLink.stock_item_id).where(DeliveryLink.id == link_id))))
        assert item is not None
        assert item.payload_enc == ""

    # Link should be delivered
    with app.app_context():
        link = db.session.get(DeliveryLink, link_id)
        assert link.status == "delivered"


# ── 11. buyer_content — no session_string ────────────────────────────────────

def test_buyer_content_no_session_string(app, admin):
    product_id = make_tg_product(app)
    add_tg_stock_item(app, product_id)
    link_id, token = new_link(admin, product_id)

    b = buyer_client(app)
    b.post(f"/d/{token}/claim")

    with app.app_context():
        r = app.extensions["hub_redis"]
        r.setex(f"tg:status:{link_id}", 600, "waiting")

        link = db.session.get(DeliveryLink, link_id)
        db.session.refresh(link)
        # Eagerly load relationships
        _ = link.product
        _ = link.stock_item
        content = delivery.buyer_content(link)

    assert "session_string" not in content["payload"]
    assert content["telegram"] is True
    assert content["tg_status"] == "waiting"
    assert SESSION_STRING not in json.dumps(content)


# ── 11b. claim keeps the Telegram item reserved until handoff ────────────────

def test_claim_keeps_tg_item_reserved(app, admin):
    """Claiming a telegram_account link must NOT mark the stock item delivered yet;
    delivery happens only after the handoff or session download completes."""
    product_id = make_tg_product(app)
    item_id = add_tg_stock_item(app, product_id)
    link_id, token = new_link(admin, product_id)

    b = buyer_client(app)
    resp = b.post(f"/d/{token}/claim")
    assert resp.status_code in (200, 302, 303)

    with app.app_context():
        item = db.session.get(StockItem, item_id)
        assert item.status == "reserved"
        assert item.delivered_at is None
        assert item.payload_enc != ""  # session still present for the handoff
        link = db.session.get(DeliveryLink, link_id)
        assert link.status == "claimed"


# ── 12. telegram_account shared mode rejected ────────────────────────────────

def test_telegram_account_shared_mode_rejected(app):
    product_id = make_tg_product(app, bundle_mode="shared")
    with app.test_request_context():
        product = db.session.get(Product, product_id)
        from app.common.errors import ApiError
        with pytest.raises(ApiError) as exc_info:
            delivery.add_tg_stock(product, "test", PHONE, SESSION_STRING, "", None)
    assert exc_info.value.code == "not_allowed"
    assert "shared" in exc_info.value.message
