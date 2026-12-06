"""Tests for Telegram account delivery (Stage D — ADR-011).

Security invariants verified:
- session_string never appears in DB plaintext, API responses or buyer_content payload.
- OTP codes only in Redis with TTL, never in DB.
- Real Telegram and 5SIM are never called — always mocked.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.common import crypto
from app.extensions import db
from app.jobs.core import PermanentJobError
from app.models import AuditEvent, DeliveryLink, Job, Product, StockItem
from app.services import delivery
from app.services import tg_login_state as tg_state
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


@pytest.fixture
def tg_creds(app):
    """Telethon credentials the service needs; the client itself is always faked."""
    before = (app.config["TELEGRAM_API_ID"], app.config["TELEGRAM_API_HASH"])
    app.config["TELEGRAM_API_ID"] = "1234567"
    app.config["TELEGRAM_API_HASH"] = "fake-api-hash"
    yield
    app.config["TELEGRAM_API_ID"], app.config["TELEGRAM_API_HASH"] = before


@pytest.fixture
def sessions_dir(app, tmp_path):
    """Point SESSIONS_DIR at a scratch directory (never the repository's own sessions/)."""
    before = app.config["SESSIONS_DIR"]
    app.config["SESSIONS_DIR"] = str(tmp_path)
    yield tmp_path
    app.config["SESSIONS_DIR"] = before


def _sent_code(type_name: str = "SentCodeTypeSms", *, next_type=None, phone_code_hash: str = "hash-1"):
    return SimpleNamespace(type=type(type_name, (), {})(), next_type=next_type,
                           phone_code_hash=phone_code_hash)


class FakeTelethonClient:
    """Telethon stand-in that records every call, so a test can prove one client ran the flow."""

    def __init__(self, session, api_id, api_hash):
        self.session = SimpleNamespace(save=lambda: SESSION_STRING)
        self.calls: list = []
        self.connected = False
        self.sent = _sent_code()
        self.resent = None
        self.sign_in_effects: list = []   # per call: None, an exception, or a callable

    async def connect(self):
        self.connected = True
        self.calls.append(("connect",))

    async def disconnect(self):
        self.connected = False
        self.calls.append(("disconnect",))

    async def send_code_request(self, phone):
        self.calls.append(("send_code_request", phone))
        return self.sent

    async def sign_in(self, phone=None, code=None, *, phone_code_hash=None, password=None):
        self.calls.append(("sign_in", phone, code, phone_code_hash, bool(password)))
        effect = self.sign_in_effects.pop(0) if self.sign_in_effects else None
        if callable(effect):
            effect()
        elif effect is not None:
            raise effect

    async def __call__(self, request):
        self.calls.append(("request", type(request).__name__))
        if self.resent is None:
            raise RuntimeError("resend not available")
        return self.resent


@contextlib.contextmanager
def fake_telethon(**attrs):
    """Patch telethon.TelegramClient; yields the list of clients the flow created."""
    created: list[FakeTelethonClient] = []

    def factory(session, api_id, api_hash):
        client = FakeTelethonClient(session, api_id, api_hash)
        for key, value in attrs.items():
            setattr(client, key, value)
        created.append(client)
        return client

    with patch("telethon.TelegramClient", side_effect=factory):
        yield created


def manual_login_job(app) -> Job:
    from app.jobs.core import create_job

    job, _ = create_job("tg_manual_login", {})
    job.status = "running"
    db.session.commit()
    return job


def login_state(app, job_id: int) -> dict:
    return tg_state.read(app.extensions["hub_redis"], job_id) or {}


# ── 1. tg_import_session — valid session ─────────────────────────────────────

def test_import_session_valid(app):
    product_id = make_tg_product(app)

    with patch("app.services.telegram.validate_session", return_value=True), app.test_request_context():
        from app.jobs.core import create_job
        from app.jobs.handlers import tg_import_session
        from app.services import tg_sessions

        db.session.get(Product, product_id)
        job, _ = create_job("tg_import_session", {})
        db.session.commit()
        job = db.session.get(type(job), job.id)

        # The pasted session and the 2FA password travel through Redis, never through params.
        tg_sessions.stash_import(app.extensions["hub_redis"], job.id,
                                 {"session_string": SESSION_STRING, "password_2fa": "mypass"})
        params = {
            "product_id": product_id,
            "phone": PHONE,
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


def test_import_form_keeps_secrets_out_of_job_params(app, admin):
    """The job page renders jobs.params to anyone with `view`, so a pasted session string and
    the 2FA password must never be stored there."""
    from app.models import Job

    product_id = make_tg_product(app)
    resp = admin.post("/telegram/import", data={
        "product_id": str(product_id),
        "phone": PHONE,
        "session_string": SESSION_STRING,
        "session_path": "",
        "password_2fa": "topsecret2fa",
        "label": "leak-check",
    })
    assert resp.status_code in (200, 302, 303)

    with app.app_context():
        job = db.session.scalar(db.select(Job).where(Job.type == "tg_import_session")
                                .order_by(Job.id.desc()))
        assert job is not None
        blob = json.dumps(job.params)
        assert SESSION_STRING not in blob
        assert "topsecret2fa" not in blob


# ── 2. tg_import_session — invalid session ───────────────────────────────────

def test_import_session_invalid(app):
    product_id = make_tg_product(app)

    with patch("app.services.telegram.validate_session", return_value=False), app.test_request_context():
        from app.jobs.core import create_job
        from app.jobs.handlers import tg_import_session
        from app.services import tg_sessions

        job, _ = create_job("tg_import_session", {})
        db.session.commit()

        tg_sessions.stash_import(app.extensions["hub_redis"], job.id,
                                 {"session_string": "bad-session", "password_2fa": ""})
        params = {
            "product_id": product_id,
            "phone": PHONE,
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
    def _fake_flow(session_string, cfg, on_code, **windows):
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
        assert link.status == "delivered" and link.delivered_at is not None
        item = db.session.get(StockItem, item_id)
        assert item.status == "delivered" and item.payload_enc == ""  # session purged on success
        r = app.extensions["hub_redis"]
        assert r.get(f"tg:status:{link_id}") == b"delivered"
        # The relayed code lives only while the relay runs
        assert r.get(f"tg:code:{link_id}") is None


# ── 4. tg_handoff — timeout ───────────────────────────────────────────────────

def test_handoff_timeout(app, admin):
    """run_handoff_flow returns False (timeout) → link stays claimed, item stays reserved with its
    session (the buyer can try again), status timeout."""
    product_id = make_tg_product(app)
    item_id = add_tg_stock_item(app, product_id)
    link_id, _ = new_link(admin, product_id)
    with app.app_context():
        db.session.execute(db.update(DeliveryLink).where(DeliveryLink.id == link_id).values(status="claimed"))
        db.session.commit()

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
        assert link.status == "claimed"
        item = db.session.get(StockItem, item_id)
        assert item.status == "reserved" and item.payload_enc != ""
        assert json.loads(crypto.decrypt(item.payload_enc))["session_string"] == SESSION_STRING
        r = app.extensions["hub_redis"]
        status = r.get(f"tg:status:{link_id}")
        assert status == b"timeout"


def test_handoff_error_lets_the_buyer_retry(app, admin):
    """Telegram unreachable mid-relay: the job fails, the item keeps its session and the page
    shows `timeout` (Get code again) instead of `listening` until the Redis key expires."""
    product_id = make_tg_product(app)
    item_id = add_tg_stock_item(app, product_id)
    link_id, _ = new_link(admin, product_id)
    with app.app_context():
        db.session.execute(db.update(DeliveryLink).where(DeliveryLink.id == link_id).values(status="claimed"))
        db.session.commit()

    with patch("app.services.telegram.run_handoff_flow", side_effect=ConnectionError("down")), \
         app.test_request_context():
        from app.jobs.core import create_job
        from app.jobs.handlers import tg_handoff

        job, _ = create_job("tg_handoff", {})
        db.session.commit()
        with pytest.raises(ConnectionError):
            tg_handoff({"link_id": link_id, "item_id": item_id}, job)

    with app.app_context():
        item = db.session.get(StockItem, item_id)
        assert item.status == "reserved" and item.payload_enc != ""
        assert app.extensions["hub_redis"].get(f"tg:status:{link_id}") == b"timeout"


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

def _fake_login_flow(phone, cfg, *, on_stage, wait_input):
    """Stand-in for run_login_flow: drives the caller's callbacks without touching Telegram."""
    from app.services.telegram import LoginFailed

    on_stage("sending_code")
    on_stage("awaiting_code", delivery="sms", attempts=0)
    code = wait_input("code", 300)
    if not code:
        raise LoginFailed("code_timeout")
    on_stage("signing_in", attempts=1)
    return SESSION_STRING


def test_tg_generator_success(app, tg_creds):
    product_id = make_tg_product(app)

    mock_client = MagicMock()
    mock_client.check_order.return_value = {
        "status": "RECEIVED",
        "sms": [{"text": "Your code: 12345"}],
    }
    mock_client.finish_order.return_value = None

    with patch("app.services.fivesim.FiveSimClient", return_value=mock_client), \
         patch("app.services.telegram.run_login_flow", side_effect=_fake_login_flow), \
         patch("time.sleep"), app.test_request_context():
        from app.jobs.core import create_job
        from app.jobs.handlers import tg_generator

        job, _ = create_job("tg_generator", {})
        db.session.commit()

        params = {
            "product_id": product_id,
            "order_id": 999,
            "phone": PHONE,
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

def test_tg_generator_cancelled(app, tg_creds):
    product_id = make_tg_product(app)

    mock_client = MagicMock()
    mock_client.check_order.return_value = {"status": "CANCELLED"}

    with patch("app.services.fivesim.FiveSimClient", return_value=mock_client), \
         patch("app.services.telegram.run_login_flow", side_effect=_fake_login_flow), \
         patch("time.sleep"), app.test_request_context():
        from app.jobs.core import create_job
        from app.jobs.handlers import tg_generator

        job, _ = create_job("tg_generator", {})
        db.session.commit()

        params = {
            "product_id": product_id,
            "order_id": 777,
            "phone": PHONE,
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


# ── 13. tg_manual_login — happy path (one client for the whole login) ────────

def _run_manual_login(app, product_id: int, *, inputs=None, effects=None, client_attrs=None,
                      code_wait: int | None = None):
    """Run tg_manual_login with a faked Telethon client. Returns (result/exception, job id, clients)."""
    from app.jobs.handlers import tg_manual_login

    with app.test_request_context():
        job = manual_login_job(app)
        r = app.extensions["hub_redis"]
        for kind, value in (inputs or []):
            tg_state.put_input(r, job.id, kind, value)
        attrs = dict(client_attrs or {})
        if effects is not None:
            attrs["sign_in_effects"] = list(effects)
        stack = contextlib.ExitStack()
        if code_wait is not None:
            stack.enter_context(patch("app.services.telegram.CODE_WAIT_S", code_wait))
            stack.enter_context(patch("app.services.telegram.PASSWORD_WAIT_S", code_wait))
        with stack, fake_telethon(**attrs) as clients:
            params = {"product_id": product_id, "phone": PHONE, "created_by": None}
            try:
                outcome: object = tg_manual_login(params, job)
            except Exception as exc:  # the caller asserts on the failure
                outcome = exc
        return outcome, job.id, clients


def _db_dump(app) -> str:
    rows = []
    for table in ("stock_items", "jobs", "audit_events", "delivery_links"):
        for row in db.session.execute(db.text(f"SELECT * FROM {table}")).mappings().all():  # noqa: S608
            rows.append({k: str(v) for k, v in row.items()})
    return json.dumps(rows)


def test_manual_login_success(app, tg_creds):
    product_id = make_tg_product(app)
    result, job_id, clients = _run_manual_login(app, product_id, inputs=[("code", "12345")])

    assert isinstance(result, dict)
    assert result == {"phone": PHONE[-4:]}          # masked, no full phone in the job result
    assert login_state(app, job_id)["stage"] == "done"

    with app.app_context():
        item = db.session.scalar(db.select(StockItem).where(StockItem.label == f"manual-{PHONE[-4:]}"))
        assert item is not None
        assert SESSION_STRING not in item.payload_enc
        assert json.loads(crypto.decrypt(item.payload_enc))["session_string"] == SESSION_STRING
        dump = _db_dump(app)
        assert SESSION_STRING not in dump and "12345" not in dump


def test_manual_login_uses_one_client_for_code_and_sign_in(app, tg_creds):
    """Regression (root cause): the code request and the sign-in must share one client/session.

    The old code requested the code on a throwaway client and signed in on a fresh one, so the
    phone_code_hash never matched the session that asked for the code.
    """
    product_id = make_tg_product(app)
    _, _, clients = _run_manual_login(app, product_id, inputs=[("code", "12345")])

    assert len(clients) == 1, "the whole login must run on a single TelegramClient"
    names = [call[0] for call in clients[0].calls]
    assert names.count("send_code_request") == 1
    assert names.count("sign_in") == 1
    assert names.index("send_code_request") < names.index("sign_in")
    assert names[-1] == "disconnect"
    # The hash handed to sign_in is the one this client received from send_code_request.
    sign_in = next(call for call in clients[0].calls if call[0] == "sign_in")
    assert sign_in[3] == clients[0].sent.phone_code_hash


def test_manual_login_forces_sms_when_the_code_goes_to_the_app(app, tg_creds):
    """An app code is useless to us: resend as SMS and keep the *new* hash (and the new type)."""
    product_id = make_tg_product(app)
    sent = _sent_code("SentCodeTypeApp", next_type=object(), phone_code_hash="hash-app")
    resent = _sent_code("SentCodeTypeSms", phone_code_hash="hash-sms")
    _, job_id, clients = _run_manual_login(app, product_id, inputs=[("code", "12345")],
                                           client_attrs={"sent": sent, "resent": resent})

    assert ("request", "ResendCodeRequest") in clients[0].calls
    sign_in = next(call for call in clients[0].calls if call[0] == "sign_in")
    assert sign_in[3] == "hash-sms"
    assert login_state(app, job_id)["delivery"] == "sms"


# ── 14. tg_manual_login — 2FA ────────────────────────────────────────────────

def test_manual_login_2fa(app, tg_creds):
    from telethon.errors import SessionPasswordNeededError

    product_id = make_tg_product(app)
    seen: dict = {}

    def _need_password():
        # The operator answers only once the job asks: write the password when the first sign-in fails.
        r = app.extensions["hub_redis"]
        job_id = db.session.scalar(db.select(db.func.max(Job.id)))
        tg_state.put_input(r, job_id, "password", "cloud-pass")
        raise SessionPasswordNeededError(request=None)

    def _capture():
        job_id = db.session.scalar(db.select(db.func.max(Job.id)))
        seen["state"] = login_state(app, job_id)

    result, job_id, clients = _run_manual_login(
        app, product_id, inputs=[("code", "12345")], effects=[_need_password, _capture])

    assert isinstance(result, dict), result
    assert login_state(app, job_id)["stage"] == "done"
    # The job announced the 2FA stage before the password arrived.
    assert "awaiting_2fa" in [entry["msg"] for entry in login_state(app, job_id)["log"]]
    assert seen["state"]["stage"] == "signing_in"
    password_call = clients[0].calls[-2]
    assert password_call[0] == "sign_in" and password_call[4] is True
    with app.app_context():
        item = db.session.scalar(db.select(StockItem).where(StockItem.label == f"manual-{PHONE[-4:]}"))
        payload = json.loads(crypto.decrypt(item.payload_enc))
        assert payload["password_2fa"] == "cloud-pass"   # encrypted, never in the job result
        assert "cloud-pass" not in _db_dump(app)


# ── 15. tg_manual_login — wrong code, then a good one ───────────────────────

def test_manual_login_wrong_code_then_success(app, tg_creds):
    from telethon.errors import PhoneCodeInvalidError

    product_id = make_tg_product(app)
    seen: dict = {}

    def _invalid_then_retry():
        r = app.extensions["hub_redis"]
        job_id = db.session.scalar(db.select(db.func.max(Job.id)))
        tg_state.put_input(r, job_id, "code", "54321")
        raise PhoneCodeInvalidError(request=None)

    def _capture():
        job_id = db.session.scalar(db.select(db.func.max(Job.id)))
        seen["state"] = login_state(app, job_id)

    result, job_id, clients = _run_manual_login(
        app, product_id, inputs=[("code", "11111")], effects=[_invalid_then_retry, _capture])

    assert isinstance(result, dict), result
    # Between the two attempts the job went back to awaiting_code with the attempt counter.
    log = [entry["msg"] for entry in seen["state"]["log"]]
    assert "code_invalid" in log and log.count("awaiting_code") == 2
    assert login_state(app, job_id)["stage"] == "done"
    assert len([c for c in clients[0].calls if c[0] == "sign_in"]) == 2


def test_manual_login_wrong_code_three_times_fails(app, tg_creds):
    from telethon.errors import PhoneCodeInvalidError

    product_id = make_tg_product(app)

    def _invalid_then_retry():
        r = app.extensions["hub_redis"]
        job_id = db.session.scalar(db.select(db.func.max(Job.id)))
        tg_state.put_input(r, job_id, "code", "54321")
        raise PhoneCodeInvalidError(request=None)

    result, job_id, clients = _run_manual_login(
        app, product_id, inputs=[("code", "11111")],
        effects=[_invalid_then_retry, _invalid_then_retry, _invalid_then_retry])

    assert isinstance(result, PermanentJobError)
    assert "code_invalid" in str(result)
    state = login_state(app, job_id)
    assert state["stage"] == "failed" and state["error"] == "code_invalid"
    assert len([c for c in clients[0].calls if c[0] == "sign_in"]) == 3   # not a fourth attempt
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(StockItem.id))) == 0


# ── 16. tg_manual_login — no code at all ────────────────────────────────────

def test_manual_login_timeout(app, tg_creds):
    product_id = make_tg_product(app)
    result, job_id, clients = _run_manual_login(app, product_id, code_wait=1)

    assert isinstance(result, PermanentJobError)
    assert "code_timeout" in str(result)
    state = login_state(app, job_id)
    assert state["stage"] == "failed" and state["error"] == "code_timeout"
    assert [c[0] for c in clients[0].calls].count("sign_in") == 0
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(StockItem.id))) == 0


# ── 17. login state endpoint ─────────────────────────────────────────────────

def test_login_state_endpoint(app, admin):
    with app.test_request_context():
        job = manual_login_job(app)
        job_id = job.id
        r = app.extensions["hub_redis"]
        tg_state.start(r, job_id, phone_tail=PHONE[-4:])
        tg_state.set_stage(r, job_id, "awaiting_code", delivery="sms", attempts=0)

    resp = admin.get(f"/api/v1/telegram/login/{job_id}")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["stage"] == "awaiting_code"
    assert body["awaiting"] == "code"
    assert body["delivery"] == "sms"
    assert body["phone_tail"] == PHONE[-4:]
    assert body["finished"] is False
    assert [entry["msg"] for entry in body["log"]][-1] == "awaiting_code"
    assert PHONE not in resp.get_data(as_text=True)
    assert resp.headers["Cache-Control"] == "no-store"

    with app.test_request_context():
        tg_state.set_stage(app.extensions["hub_redis"], job_id, "awaiting_2fa")
    body = admin.get(f"/api/v1/telegram/login/{job_id}").get_json()
    assert body["stage"] == "awaiting_2fa" and body["awaiting"] == "password"


def test_login_state_endpoint_rejects_other_job_types(app, admin):
    with app.test_request_context():
        from app.jobs.core import create_job
        job, _ = create_job("stock.purge", {})
        db.session.commit()
        job_id = job.id

    assert admin.get(f"/api/v1/telegram/login/{job_id}").status_code == 404
    assert admin.get("/api/v1/telegram/login/999999").status_code == 404
    assert admin.get(f"/telegram/login/{job_id}").status_code == 404


def test_login_progress_page_renders(app, admin, rendered):
    with app.test_request_context():
        job = manual_login_job(app)
        job_id = job.id
        tg_state.start(app.extensions["hub_redis"], job_id, phone_tail=PHONE[-4:])

    resp = admin.get(f"/telegram/login/{job_id}")
    assert resp.status_code == 200
    assert "delivery/telegram_login_progress.html" in rendered
    html = resp.get_data(as_text=True)
    assert PHONE not in html
    assert f'data-tg-login="/api/v1/telegram/login/{job_id}"' in html


def test_login_post_redirects_to_the_progress_page(app, admin):
    product_id = make_tg_product(app)
    # RQ runs synchronously in tests, so the login itself is stubbed out here.
    with patch("app.services.telegram.run_login_flow", return_value=SESSION_STRING):
        resp = admin.post("/telegram/login", data={"product_id": str(product_id), "phone": PHONE})
    assert resp.status_code == 302
    with app.app_context():
        job = db.session.scalar(db.select(Job).where(Job.type == "tg_manual_login"))
        assert job is not None
        assert "phone_code_hash" not in job.params      # the job requests the code itself
        assert resp.headers["Location"].endswith(f"/telegram/login/{job.id}")


# ── 18. job input API — hardened ─────────────────────────────────────────────

def test_job_input_api_validation(app, admin):
    from app.jobs.core import create_job

    with app.test_request_context():
        other, _ = create_job("stock.purge", {})
        queued = manual_login_job(app)
        queued.status = "queued"
        waiting = manual_login_job(app)
        db.session.commit()
        other_id, queued_id, waiting_id = other.id, queued.id, waiting.id
        r = app.extensions["hub_redis"]
        tg_state.start(r, waiting_id, phone_tail="4567")

    def post(job_id, body):
        return admin.post(f"/api/v1/jobs/{job_id}/input", json=body)

    assert post(999999, {"type": "code", "value": "12345"}).status_code == 404   # no such job
    assert post(other_id, {"type": "code", "value": "12345"}).status_code == 404  # wrong job type
    assert post(queued_id, {"type": "code", "value": "12345"}).status_code == 409  # not running
    # Running, but the job is not waiting for anything yet (stage "queued").
    assert post(waiting_id, {"type": "code", "value": "12345"}).status_code == 409

    with app.test_request_context():
        tg_state.set_stage(app.extensions["hub_redis"], waiting_id, "awaiting_code")

    assert post(waiting_id, {"type": "pin", "value": "12345"}).status_code == 422   # unknown kind
    assert post(waiting_id, {"type": "password", "value": "x"}).status_code == 409  # wrong kind now
    assert post(waiting_id, {"type": "code", "value": ""}).status_code == 422
    assert post(waiting_id, {"type": "code", "value": "9" * 513}).status_code == 422

    with app.app_context():
        assert app.extensions["hub_redis"].get(tg_state.input_key(waiting_id)) is None

    assert post(waiting_id, {"type": "code", "value": "12345"}).status_code == 200
    with app.app_context():
        raw = app.extensions["hub_redis"].get(tg_state.input_key(waiting_id))
        assert json.loads(raw) == {"type": "code", "value": "12345"}
        ttl = app.extensions["hub_redis"].ttl(tg_state.input_key(waiting_id))
        assert ttl >= tg_state.CODE_WAIT_S     # the TTL covers the whole wait window


def test_job_input_api_accepts_the_job_page_fallback_form(app, admin):
    with app.test_request_context():
        job = manual_login_job(app)
        job_id = job.id
        r = app.extensions["hub_redis"]
        tg_state.start(r, job_id, phone_tail="4567")
        tg_state.set_stage(r, job_id, "awaiting_2fa")

    # The job-detail form posts {"input": ...} without a type: it answers what the job expects.
    assert admin.post(f"/api/v1/jobs/{job_id}/input", json={"input": "cloud-pass"}).status_code == 200
    with app.app_context():
        raw = app.extensions["hub_redis"].get(tg_state.input_key(job_id))
        assert json.loads(raw)["type"] == "password"


def test_job_input_api_needs_permission(app, viewer):
    with app.test_request_context():
        job = manual_login_job(app)
        job_id = job.id
        tg_state.start(app.extensions["hub_redis"], job_id, phone_tail="4567")

    assert viewer.post(f"/api/v1/jobs/{job_id}/input", json={"type": "code", "value": "1"}).status_code == 403
    assert viewer.get(f"/api/v1/telegram/login/{job_id}").status_code == 403
    assert viewer.get("/api/v1/telegram/sessions").status_code == 403


# ── 19. session files — path import and folder scan ─────────────────────────

def write_session_file(directory, name: str, *, phone: str = PHONE, session: str = SESSION_STRING):
    path = directory / name
    path.write_text(json.dumps({"phone": phone, "session": session, "saved_at": "2026-12-01T10:00:00"}),
                    encoding="utf-8")
    return path


def test_resolve_accepts_a_file_inside_sessions_dir(app, sessions_dir):
    from app.services import tg_sessions

    write_session_file(sessions_dir, "account.json")
    with app.app_context():
        resolved = tg_sessions.resolve("account.json", app.config)
        assert resolved == str((sessions_dir / "account.json").resolve())
        assert tg_sessions.resolve(resolved, app.config) == resolved
        data = tg_sessions.read_session_file(resolved)
        assert data["session"] == SESSION_STRING and data["phone"] == PHONE


def test_resolve_rejects_escapes_and_symlinks(app, sessions_dir, tmp_path):
    from app.common.errors import ApiError
    from app.services import tg_sessions

    outside = tmp_path.parent / "outside-secret.json"
    write_session_file(tmp_path.parent, "outside-secret.json")
    os.symlink(outside, sessions_dir / "link.json")

    with app.app_context():
        for value in ("../outside-secret.json", str(outside), "link.json",
                      "subdir/../../outside-secret.json"):
            with pytest.raises(ApiError) as exc_info:
                tg_sessions.resolve(value, app.config)
            assert exc_info.value.code == "outside_sessions_dir", value
        with pytest.raises(ApiError) as missing:
            tg_sessions.resolve("nope.json", app.config)
        assert missing.value.code == "not_a_file"
        with pytest.raises(ApiError):
            tg_sessions.resolve("", app.config)
        os.mkdir(sessions_dir / "folder.json")
        with pytest.raises(ApiError) as not_file:
            tg_sessions.resolve("folder.json", app.config)
        assert not_file.value.code == "not_a_file"


def test_import_session_from_a_path(app, sessions_dir):
    product_id = make_tg_product(app)
    write_session_file(sessions_dir, "import-me.json")

    with patch("app.services.telegram.validate_session", return_value=True), app.test_request_context():
        from app.jobs.core import create_job
        from app.jobs.handlers import tg_import_session

        job, _ = create_job("tg_import_session", {})
        db.session.commit()
        result = tg_import_session({"product_id": product_id, "phone": "", "session_path": "import-me.json",
                                    "label": "from-file", "created_by": None}, job)

    assert result == {"phone": PHONE[-4:]}
    with app.app_context():
        item = db.session.scalar(db.select(StockItem).where(StockItem.label == "from-file"))
        assert item is not None
        payload = json.loads(crypto.decrypt(item.payload_enc))
        assert payload["session_string"] == SESSION_STRING and payload["phone"] == PHONE
        assert SESSION_STRING not in _db_dump(app)


def test_import_session_rejects_a_path_outside_sessions_dir(app, sessions_dir, tmp_path):
    product_id = make_tg_product(app)
    write_session_file(tmp_path.parent, "outside-secret2.json")

    with app.test_request_context():
        from app.jobs.core import create_job
        from app.jobs.handlers import tg_import_session

        job, _ = create_job("tg_import_session", {})
        db.session.commit()
        with pytest.raises(PermanentJobError, match="outside_sessions_dir"):
            tg_import_session({"product_id": product_id, "phone": PHONE,
                               "session_path": str(tmp_path.parent / "outside-secret2.json"),
                               "created_by": None}, job)

    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(StockItem.id))) == 0


def test_import_form_rejects_a_path_escape(app, admin, sessions_dir, tmp_path):
    product_id = make_tg_product(app)
    write_session_file(tmp_path.parent, "outside-secret3.json")

    resp = admin.post("/telegram/import", data={"product_id": str(product_id), "phone": PHONE,
                                                "session_path": "../outside-secret3.json"})
    assert resp.status_code == 422
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(Job.id))) == 0


def test_sessions_scan_returns_filenames_only(app, admin, sessions_dir, tmp_path):
    write_session_file(sessions_dir, "b-account.json")
    write_session_file(sessions_dir, "a-account.json", phone="+15550001111")
    (sessions_dir / "notes.txt").write_text("ignored", encoding="utf-8")
    (sessions_dir / "broken.json").write_text("{not json", encoding="utf-8")
    os.symlink(tmp_path.parent / "b-account.json", sessions_dir / "linked.json")

    resp = admin.get("/api/v1/telegram/sessions")
    assert resp.status_code == 200
    body = resp.get_json()
    names = [item["filename"] for item in body["items"]]
    assert names == ["a-account.json", "b-account.json", "broken.json"]   # no .txt, no symlink
    raw = resp.get_data(as_text=True)
    assert str(sessions_dir) not in raw and SESSION_STRING not in raw
    first = next(item for item in body["items"] if item["filename"] == "a-account.json")
    assert first["phone"] == "+15550001111" and first["saved_at"] == "2026-12-01T10:00:00"
    assert next(item for item in body["items"] if item["filename"] == "broken.json")["readable"] is False


# ── 20. Encrypted backup session files ───────────────────────────────────────

def _backup_files(directory) -> list:
    return sorted(p for p in directory.iterdir() if p.name.startswith("tg-"))


def test_manual_login_writes_an_encrypted_backup_session_file(app, tg_creds, sessions_dir):
    from app.services import tg_sessions

    product_id = make_tg_product(app)
    result, _, _ = _run_manual_login(app, product_id, inputs=[("code", "12345")])
    assert isinstance(result, dict), result

    [path] = _backup_files(sessions_dir)
    raw = path.read_text(encoding="utf-8")
    # The payload is Fernet-encrypted: no session string, no phone number, no 2FA data in the file.
    assert SESSION_STRING not in raw and PHONE not in raw and PHONE[-4:] not in json.loads(raw)["enc"]
    assert json.loads(raw)["v"] == 1
    assert oct(path.stat().st_mode & 0o777) == "0o600"

    with app.app_context():
        item = db.session.scalar(db.select(StockItem).where(StockItem.label == f"manual-{PHONE[-4:]}"))
        assert item.meta["session_file"] == path.name       # the filename only, never a path
        assert "/" not in item.meta["session_file"]
        assert item.meta["phone_tail"] == PHONE[-4:]

    with app.test_request_context():   # the file reads back through the normal import path
        data = tg_sessions.read_session_file(tg_sessions.resolve(path.name, app.config))
    assert data == {"phone": PHONE, "session": SESSION_STRING, "saved_at": data["saved_at"]}
    assert data["saved_at"]


def test_generator_writes_an_encrypted_backup_session_file(app, tg_creds, sessions_dir):
    product_id = make_tg_product(app)
    mock_client = MagicMock()
    mock_client.check_order.return_value = {"status": "RECEIVED", "sms": [{"text": "Your code: 12345"}]}

    with patch("app.services.fivesim.FiveSimClient", return_value=mock_client), \
         patch("app.services.telegram.run_login_flow", side_effect=_fake_login_flow), \
         patch("time.sleep"), app.test_request_context():
        from app.jobs.core import create_job
        from app.jobs.handlers import tg_generator

        job, _ = create_job("tg_generator", {})
        db.session.commit()
        tg_generator({"product_id": product_id, "order_id": 42, "phone": PHONE, "created_by": None}, job)

    [path] = _backup_files(sessions_dir)
    assert SESSION_STRING not in path.read_text(encoding="utf-8")
    with app.app_context():
        item = db.session.scalar(db.select(StockItem).where(StockItem.label == "5sim-42"))
        assert item.meta["session_file"] == path.name


def test_account_is_kept_when_the_backup_file_cannot_be_written(app, tg_creds, tmp_path, caplog):
    """A read-only or missing sessions folder must not lose the account (it is already encrypted in the row)."""
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")   # makedirs on this path fails
    before = app.config["SESSIONS_DIR"]
    app.config["SESSIONS_DIR"] = str(blocked / "sessions")
    try:
        product_id = make_tg_product(app)
        with caplog.at_level("WARNING"):
            result, job_id, _ = _run_manual_login(app, product_id, inputs=[("code", "12345")])
    finally:
        app.config["SESSIONS_DIR"] = before

    assert isinstance(result, dict), result
    assert login_state(app, job_id)["stage"] == "done"
    with app.app_context():
        item = db.session.scalar(db.select(StockItem).where(StockItem.label == f"manual-{PHONE[-4:]}"))
        assert item is not None and item.status == "available"
        assert "session_file" not in item.meta
        assert json.loads(crypto.decrypt(item.payload_enc))["session_string"] == SESSION_STRING
    assert any("backup session file was not written" in r.message for r in caplog.records)
    assert SESSION_STRING not in caplog.text


def test_import_reads_both_the_encrypted_and_the_legacy_file_format(app, sessions_dir):
    from app.services import tg_sessions

    write_session_file(sessions_dir, "legacy.json")            # old plaintext format
    with app.test_request_context():
        new_name = tg_sessions.write_session_file(app.config, "+15550009999", "1BQAN_NEW_FORMAT")
        legacy = tg_sessions.read_session_file(tg_sessions.resolve("legacy.json", app.config))
        current = tg_sessions.read_session_file(tg_sessions.resolve(new_name, app.config))
        listed = {item["filename"]: item for item in tg_sessions.list_files(app.config)}

    assert legacy["session"] == SESSION_STRING and legacy["phone"] == PHONE
    assert current["session"] == "1BQAN_NEW_FORMAT" and current["phone"] == "+15550009999"
    assert listed[new_name]["readable"] is True and listed[new_name]["phone"] == "+15550009999"
    assert listed["legacy.json"]["readable"] is True


def test_a_tampered_encrypted_session_file_is_rejected(app, sessions_dir):
    from app.common.errors import ApiError
    from app.services import tg_sessions

    (sessions_dir / "tampered.json").write_text(json.dumps({"v": 1, "enc": "not-a-fernet-token"}), encoding="utf-8")
    with app.test_request_context(), pytest.raises(ApiError) as exc_info:
        tg_sessions.read_session_file(tg_sessions.resolve("tampered.json", app.config))
    assert exc_info.value.code == "unreadable"


# ── Buyer page for a claimed Telegram account (code relay / session file) ────

HTML = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}


def set_setting(app, key: str, value) -> None:
    from app.models import AppSetting

    with app.app_context():
        row = db.session.get(AppSetting, key)
        if row is None:
            db.session.add(AppSetting(key=key, value=value))
        else:
            row.value = value
        db.session.commit()


def claimed_tg(app, admin) -> tuple[int, int, str, object]:
    """A Telegram product with one account, one link, claimed by a buyer: (link, item, token, buyer)."""
    product_id = make_tg_product(app)
    item_id = add_tg_stock_item(app, product_id)
    link_id, token = new_link(admin, product_id)
    b = buyer_client(app)
    assert b.post(f"/d/{token}/claim").status_code == 303
    return link_id, item_id, token, b


def handoff_jobs(app) -> list[Job]:
    with app.app_context():
        jobs = db.session.scalars(db.select(Job).where(Job.type == "tg_handoff").order_by(Job.id)).all()
        for job in jobs:
            db.session.expunge(job)
        return list(jobs)


def test_claimed_link_shows_the_telegram_page_without_the_session(app, admin, rendered):
    link_id, _, token, b = claimed_tg(app, admin)
    html = b.get(f"/d/{token}").get_data(as_text=True)
    assert rendered[-1] == "public/telegram.html"
    assert PHONE in html and "2fa-pass" in html
    assert SESSION_STRING not in html
    # The phone is shown as text inside the secret field, never in a data-* attribute.
    assert not re.search(r'data-[\w-]+="[^"]*' + re.escape(PHONE[1:]), html)
    assert f'data-tg-poll="/d/{token}/status"' in html and 'data-tg-status="waiting"' in html
    assert f'action="/d/{token}/start-handoff"' in html and f'action="/d/{token}/session"' in html
    # Polling the page does not use up views.
    b.get(f"/d/{token}")
    with app.app_context():
        assert db.session.get(DeliveryLink, link_id).views == 0


def test_telegram_page_needs_the_claim_cookie(app, admin, rendered):
    _, _, token, _ = claimed_tg(app, admin)
    html = buyer_client(app).get(f"/d/{token}").get_data(as_text=True)
    assert rendered[-1] == "public/claimed.html"
    assert PHONE not in html


def test_start_handoff_twice_queues_one_job(app, admin, monkeypatch):
    from app.jobs import core

    monkeypatch.setattr(core, "push", lambda job, delay_s=None: None)  # keep the job queued
    link_id, _, token, b = claimed_tg(app, admin)
    first = b.post(f"/d/{token}/start-handoff")
    second = b.post(f"/d/{token}/start-handoff")
    assert first.status_code == second.status_code == 200
    assert first.get_json()["job_id"] == second.get_json()["job_id"]
    assert first.get_json()["status"] == "listening"
    [job] = handoff_jobs(app)
    assert job.idempotency_key == f"tg_handoff:{link_id}:1"
    with app.app_context():
        assert db.session.get(DeliveryLink, link_id).tg_job_id == str(job.id)
        started = db.session.scalars(db.select(AuditEvent).where(AuditEvent.action == "link.handoff_started")).all()
        assert len(started) == 1
    # The no-JS form post comes back to the page.
    resp = b.post(f"/d/{token}/start-handoff", headers=HTML)
    assert resp.status_code == 303 and resp.headers["Location"].endswith(f"/d/{token}")
    assert len(handoff_jobs(app)) == 1


def test_start_handoff_needs_the_claim_cookie(app, admin):
    _, _, token, _ = claimed_tg(app, admin)
    assert buyer_client(app).post(f"/d/{token}/start-handoff").status_code == 401
    assert handoff_jobs(app) == []


def test_handoff_timeout_lets_the_buyer_try_again(app, admin, rendered):
    link_id, item_id, token, b = claimed_tg(app, admin)
    with patch("app.services.telegram.run_handoff_flow", return_value=False):
        assert b.post(f"/d/{token}/start-handoff").status_code == 200  # synchronous queue: runs now
    with app.app_context():
        item = db.session.get(StockItem, item_id)
        assert item.status == "reserved" and item.payload_enc
        assert db.session.get(DeliveryLink, link_id).status == "claimed"
    html = b.get(f"/d/{token}").get_data(as_text=True)
    assert 'data-tg-status="timeout"' in html and f'action="/d/{token}/start-handoff"' in html
    with patch("app.services.telegram.run_handoff_flow", return_value=False):
        b.post(f"/d/{token}/start-handoff")
    keys = [j.idempotency_key for j in handoff_jobs(app)]
    assert keys == [f"tg_handoff:{link_id}:1", f"tg_handoff:{link_id}:2"]


def test_handoff_success_purges_the_session_and_shows_delivered(app, admin, rendered):
    link_id, item_id, token, b = claimed_tg(app, admin)
    seen: dict = {}

    def _flow(session_string, cfg, on_code, **windows):
        seen.update(windows, session=session_string)
        on_code("24680")
        return True

    with patch("app.services.telegram.run_handoff_flow", side_effect=_flow):
        b.post(f"/d/{token}/start-handoff")
    assert seen["session"] == SESSION_STRING
    with app.app_context():
        item = db.session.get(StockItem, item_id)
        assert item.status == "delivered" and item.payload_enc == ""
        link = db.session.get(DeliveryLink, link_id)
        assert link.status == "delivered" and link.delivered_at is not None
    html = b.get(f"/d/{token}").get_data(as_text=True)
    assert rendered[-1] == "public/telegram.html"
    assert 'data-tg-status="delivered"' in html
    assert PHONE not in html and SESSION_STRING not in html
    assert f'action="/d/{token}/start-handoff"' not in html and f'action="/d/{token}/session"' not in html
    assert b.post(f"/d/{token}/start-handoff").status_code == 409


def test_handoff_timeout_setting_sets_the_relay_window(app, admin):
    set_setting(app, "telegram.handoff_timeout_min", 4)
    _, _, token, b = claimed_tg(app, admin)
    seen: dict = {}

    def _flow(session_string, cfg, on_code, **windows):
        seen.update(windows)
        return False

    with patch("app.services.telegram.run_handoff_flow", side_effect=_flow):
        b.post(f"/d/{token}/start-handoff")
    assert seen["code_wait_s"] + seen["auth_poll_s"] == 240
    assert seen["code_wait_s"] <= 300


def test_status_endpoint_shows_the_relayed_code(app, admin):
    link_id, _, token, b = claimed_tg(app, admin)
    r = app.extensions["hub_redis"]
    r.setex(f"tg:status:{link_id}", 600, "code_shown")
    r.setex(f"tg:code:{link_id}", 600, "13579")
    body = b.get(f"/d/{token}/status").get_json()
    assert body == {"status": "code_shown", "code": "13579", "delivered": False}
    html = b.get(f"/d/{token}").get_data(as_text=True)
    assert "13579" in html and 'data-tg-status="code_shown"' in html


def test_session_download_drops_the_owner_api_credentials(app, admin):
    link_id, _, token, b = claimed_tg(app, admin)
    fake = {"phone": PHONE, "session": SESSION_STRING, "username": "u", "first_name": "F", "user_id": 1,
            "api_id": 1234567, "api_hash": "owner-api-hash"}
    with patch("app.services.telegram.prepare_session_for_download", return_value=fake):
        resp = b.post(f"/d/{token}/session")
    assert resp.status_code == 200
    body = json.loads(resp.get_data(as_text=True))
    assert "api_hash" not in body and "api_id" not in body and body["session"] == SESSION_STRING
    # Only once: the link is delivered now.
    with patch("app.services.telegram.prepare_session_for_download", return_value=fake):
        again = b.post(f"/d/{token}/session")
        assert again.status_code == 409
        assert b.post(f"/d/{token}/session", headers=HTML).status_code == 303


def test_session_download_is_refused_while_the_relay_runs(app, admin, monkeypatch):
    from app.jobs import core

    monkeypatch.setattr(core, "push", lambda job, delay_s=None: None)
    _, item_id, token, b = claimed_tg(app, admin)
    b.post(f"/d/{token}/start-handoff")
    with patch("app.services.telegram.prepare_session_for_download") as prepare:
        assert b.post(f"/d/{token}/session").status_code == 409
        prepare.assert_not_called()
    with app.app_context():
        assert db.session.get(StockItem, item_id).payload_enc


def test_session_download_failure_keeps_the_account(app, admin):
    link_id, item_id, token, b = claimed_tg(app, admin)
    with patch("app.services.telegram.prepare_session_for_download", side_effect=RuntimeError("x")):
        assert b.post(f"/d/{token}/session").status_code == 503
    with app.app_context():
        assert db.session.get(StockItem, item_id).payload_enc
        assert db.session.get(DeliveryLink, link_id).status == "claimed"


def test_support_contact_setting_is_shown_to_buyers(app, admin):
    set_setting(app, "public.support_contact", "@shop_support")
    _, _, token, b = claimed_tg(app, admin)
    assert "@shop_support" in b.get(f"/d/{token}").get_data(as_text=True)


# ── Session backup files for existing items ─────────────────────────────────

def test_session_backup_for_an_existing_item(app, admin, sessions_dir):
    product_id = make_tg_product(app)
    item_id = add_tg_stock_item(app, product_id)
    set_setting(app, "sessions.backup_files", False)  # ignored: this is an explicit operator action
    resp = admin.post(f"/stock/{item_id}/session-backup")
    assert resp.status_code == 302 and resp.headers["Location"].endswith(f"/stock/{item_id}")
    [path] = _backup_files(sessions_dir)
    content = path.read_text()
    assert SESSION_STRING not in content and PHONE not in content
    with app.app_context():
        item = db.session.get(StockItem, item_id)
        assert item.meta["session_file"] == path.name
        [event] = db.session.scalars(db.select(AuditEvent)
                                     .where(AuditEvent.action == "stock.session_backup_written")).all()
        assert event.details == {"ok": True} and event.target_id == str(item_id)
    # A second backup is refused; the API says why.
    again = admin.post(f"/api/v1/stock/{item_id}/session-backup")
    assert again.status_code == 409 and again.get_json()["error"]["code"] == "backup_not_possible"
    assert admin.post(f"/stock/{item_id}/session-backup").status_code == 302
    assert len(_backup_files(sessions_dir)) == 1


def test_session_backup_is_refused_for_a_purged_item_and_needs_permission(app, admin, viewer, sessions_dir):
    product_id = make_tg_product(app)
    item_id = add_tg_stock_item(app, product_id)
    assert viewer.post(f"/api/v1/stock/{item_id}/session-backup").status_code == 403
    with app.app_context():
        db.session.execute(db.update(StockItem).where(StockItem.id == item_id).values(payload_enc=""))
        db.session.commit()
    resp = admin.post(f"/api/v1/stock/{item_id}/session-backup")
    assert resp.status_code == 409
    assert _backup_files(sessions_dir) == []


def test_session_backup_api_reports_an_unwritable_folder(app, admin, tmp_path):
    product_id = make_tg_product(app)
    item_id = add_tg_stock_item(app, product_id)
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    before = app.config["SESSIONS_DIR"]
    app.config["SESSIONS_DIR"] = str(blocker / "sessions")
    try:
        resp = admin.post(f"/api/v1/stock/{item_id}/session-backup")
    finally:
        app.config["SESSIONS_DIR"] = before
    assert resp.status_code == 503 and resp.get_json()["error"]["code"] == "backup_failed"
    assert SESSION_STRING not in resp.get_data(as_text=True)


def _import_pasted(app, product_id: int, label: str) -> None:
    from app.jobs.core import create_job
    from app.jobs.handlers import tg_import_session
    from app.services import tg_sessions

    with patch("app.services.telegram.validate_session", return_value=True), app.test_request_context():
        job, _ = create_job("tg_import_session", {})
        db.session.commit()
        tg_sessions.stash_import(app.extensions["hub_redis"], job.id,
                                 {"session_string": SESSION_STRING, "password_2fa": ""})
        tg_import_session({"product_id": product_id, "phone": PHONE, "label": label, "created_by": None}, job)


def test_import_of_a_pasted_session_writes_a_backup_file(app, sessions_dir):
    product_id = make_tg_product(app)
    _import_pasted(app, product_id, "pasted")
    [path] = _backup_files(sessions_dir)
    assert SESSION_STRING not in path.read_text()
    with app.app_context():
        item = db.session.scalar(db.select(StockItem).where(StockItem.label == "pasted"))
        assert item.meta["session_file"] == path.name


def test_backup_files_setting_off_skips_the_automatic_backup(app, sessions_dir):
    set_setting(app, "sessions.backup_files", False)
    product_id = make_tg_product(app)
    _import_pasted(app, product_id, "pasted-no-backup")
    assert _backup_files(sessions_dir) == []
    with app.app_context():
        item = db.session.scalar(db.select(StockItem).where(StockItem.label == "pasted-no-backup"))
        assert "session_file" not in (item.meta or {})
