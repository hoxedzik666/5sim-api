"""Refund address conversation in the merchant bot (plan task 6B.5, 02 §4.5, §10.2; 01 §3.5, D-6, R-15).

The address is a customer secret for this flow: it is kept Fernet-encrypted in Redis between the steps
and on the order, and never appears in logs, jobs, audit or payment events; replies show it masked only.
No network: Telegram is a recording fake, Redis is fakeredis (tests/conftest.py).
"""
from __future__ import annotations

import json
import logging
from datetime import timedelta
from decimal import Decimal

import pytest

from app.bot.router import dispatch
from app.bot.views import mask_address
from app.common import crypto
from app.common.errors import ApiError
from app.common.i18n import t_for
from app.extensions import db, get_redis
from app.jobs.core import now
from app.models import AuditEvent, BotCustomer, Integration, Job, Order, PaymentEvent, PaymentInvoice, PaymentRefund
from app.services import orders
from app.services.payments import ledger
from app.services.payments.keccak import keccak256
from app.services.payments.ledger import LedgerOp
from app.services.payments.refunds import base58_decode, base58_encode
from tests.conftest import make_user
from tests.test_delivery import make_product

UID = 21
OTHER_UID = 22
REF = "HB-12345678"
REF_2 = "HB-23456789"
DONATION = "44AFFq5kSiGBoZ4NMDwYtN18obc8AemS33DBLWs3H7otXft3XjrpDtQGv7SqSsaBYBb98uNbr2VBBEt7f2wfn3RVGQBEP3A"
KEYS = base58_decode(DONATION)[1:65]


def _derive(prefix: int, keys: bytes = KEYS, extra: bytes = b"") -> str:
    payload = bytes([prefix]) + keys + extra
    return base58_encode(payload + keccak256(payload)[:4])


CUSTOMER_ADDR = _derive(24)                                  # stagenet standard
CUSTOMER_SUBADDR = _derive(36, bytes(reversed(KEYS)))        # stagenet subaddress
INVOICE_ADDR = _derive(36, bytes(range(64)))                 # our invoice subaddress (valid stagenet)
_TAMPERED = CUSTOMER_ADDR[:-1] + ("A" if CUSTOMER_ADDR[-1] != "A" else "B")
BAD_ADDRESSES = {
    "invalid_chars": "0" * 95,
    "invalid_length": CUSTOMER_ADDR[:90],
    "wrong_network": DONATION,                               # mainnet
    "bad_checksum": _TAMPERED,
    "integrated": _derive(25, extra=bytes(range(1, 9))),     # stagenet integrated
}
ALL_SECRETS = (CUSTOMER_ADDR, CUSTOMER_SUBADDR)


class Messenger:
    def __init__(self):
        self.messages: list[tuple[int, str, dict | None]] = []
        self.answered: list[str] = []

    def send_message(self, chat_id, text, *, reply_markup=None):
        self.messages.append((chat_id, str(text), reply_markup))

    def answer_callback_query(self, callback_id):
        self.answered.append(callback_id)

    def send_photo(self, chat_id, png):  # pragma: no cover - not used by the refund flow
        raise AssertionError("unexpected photo")

    @property
    def last(self) -> str:
        return self.messages[-1][1]

    def buttons(self) -> list[str]:
        markup = self.messages[-1][2] or {"inline_keyboard": []}
        return [button.get("callback_data", "") for row in markup["inline_keyboard"] for button in row]


def _callback(uid: int, data: str) -> dict:
    sender = {"id": uid, "language_code": "en"}
    message = {"message_id": 7, "chat": {"type": "private", "id": uid}}
    return {"callback_query": {"id": "cb", "data": data, "from": sender, "message": message}}


def _text(uid: int, text: str) -> dict:
    sender = {"id": uid, "language_code": "en"}
    return {"message": {"message_id": 8, "chat": {"type": "private", "id": uid}, "from": sender, "text": text}}


def _en(key: str, **kwargs) -> str:
    return str(t_for("en", key, **kwargs))


def _conv_key(app, uid: int = UID) -> str:
    return f"bot:{app.config['RQ_QUEUE']}:conv:{uid}"


def _conv(app, uid: int = UID) -> dict | None:
    raw = get_redis().get(_conv_key(app, uid))
    return json.loads(raw) if raw is not None else None


@pytest.fixture
def stagenet(app, monkeypatch):
    monkeypatch.setitem(app.config, "MONERO_NETWORK", "stagenet")


def _order(app, *, scenario: str = "overpaid", ref: str = REF, uid: int = UID) -> int:
    """An order with one invoice and ledger postings for `scenario`:
    overpaid (refund_liability > 0), underpaid (funds only in suspense, manual_review), settled (nothing owed),
    partial (a payment still in progress: funds in suspense while the order awaits payment)."""
    product_id = make_product(app, name=f"Bundle {ref}")
    with app.app_context():
        customer = db.session.scalar(db.select(BotCustomer).where(BotCustomer.telegram_user_id == uid))
        if customer is None:
            customer = BotCustomer(telegram_user_id=uid, language="en")
            db.session.add(customer)
        integration = db.session.scalar(db.select(Integration).where(Integration.provider == "moneropay"))
        if integration is None:
            integration = Integration(name="fixture", provider="moneropay", auth_type="none",
                                      base_url="http://moneropay:5000", status="active")
            db.session.add(integration)
        db.session.flush()
        status = {"overpaid": "paid", "underpaid": "manual_review", "settled": "paid", "partial": "awaiting_payment"}[scenario]
        order = Order(public_ref=ref, channel="telegram", bot_customer_id=customer.id, product_id=product_id,
                      price_usd=Decimal("25"), status=status)
        db.session.add(order)
        db.session.flush()
        stamp = now()
        address = INVOICE_ADDR if ref == REF else _derive(36, bytes((i * 7) % 256 for i in range(64)))
        invoice = PaymentInvoice(
            order_id=order.id, provider="moneropay", integration_id=integration.id, external_id=address,
            address=address, amount_expected_atomic=10**12, price_usd=Decimal("25"), rate_usd=Decimal("25"),
            rate_fetched_at=stamp, confirmations_required=10, expires_at=stamp + timedelta(minutes=30),
            watch_until=stamp + timedelta(hours=2),
            status={"overpaid": "confirmed", "underpaid": "manual_review", "settled": "confirmed",
                    "partial": "partially_paid"}[scenario],
        )
        db.session.add(invoice)
        db.session.flush()
        received = {"overpaid": 12 * 10**11, "underpaid": 4 * 10**11, "settled": 10**12, "partial": 4 * 10**11}[scenario]
        tx_hash = "c" * 64
        ledger.post(LedgerOp(f"receipt:{invoice.id}:{tx_hash}", "receipt",
                             (("customer_receipts", received), ("suspense", -received)),
                             invoice.id, order.id, tx_hash))
        if scenario in {"overpaid", "settled"}:
            ledger.post(LedgerOp(f"settle:{invoice.id}", "settle", (("suspense", 10**12), ("revenue", -10**12)),
                                 invoice.id, order.id))
        if scenario == "overpaid":
            excess = received - 10**12
            ledger.post(LedgerOp(f"overpay:{invoice.id}", "overpay",
                                 (("suspense", excess), ("refund_liability", -excess)), invoice.id, order.id))
        db.session.commit()
        return order.id


def _refund_request(app, order_id: int) -> None:
    user_id, _ = make_user(app, email=f"op{order_id}@example.com", role="operator")
    with app.app_context():
        db.session.add(PaymentRefund(order_id=order_id, amount_atomic=10**11,
                                     destination_address_enc=crypto.encrypt(CUSTOMER_SUBADDR),
                                     destination_source="customer_bot", requested_by=user_id))
        db.session.commit()


def _start(app, api: Messenger, ref: str = REF) -> None:
    dispatch(_callback(UID, f"v1:rfa:{ref}"), api)


def _to_confirm(app, api: Messenger, address: str = CUSTOMER_ADDR, ref: str = REF) -> None:
    _start(app, api, ref)
    dispatch(_text(UID, address), api)


# --- rfa ------------------------------------------------------------------------------------------

def test_rfa_stores_step_in_redis_with_ttl(app, stagenet):
    _order(app)
    api = Messenger()
    with app.app_context():
        _start(app, api)
        assert api.last == _en("bot.refund.ask", network="stagenet", ref=REF)
        assert _conv(app) == {"step": "refund_addr", "ref": REF}
        assert 0 < get_redis().ttl(_conv_key(app)) <= 600


def test_no_liability_is_not_needed(app, stagenet):
    _order(app, scenario="settled")
    api = Messenger()
    with app.app_context():
        _start(app, api)
        assert api.last == _en("bot.refund.not_needed", ref=REF)
        assert _conv(app) is None


def test_existing_refund_request_locks_the_address(app, stagenet):
    order_id = _order(app)
    _refund_request(app, order_id)
    api = Messenger()
    with app.app_context():
        _start(app, api)
        assert api.last == _en("bot.refund.locked", ref=REF)
        assert _conv(app) is None
        with pytest.raises(ApiError) as caught:
            orders.store_refund_address(order_id, CUSTOMER_ADDR, source="customer_bot")
        assert caught.value.code == "refund_locked"
        assert db.session.get(Order, order_id).refund_address_enc == ""


@pytest.mark.parametrize("action", ["rfa", "rfy"])
def test_foreign_order_looks_like_a_missing_one(app, stagenet, action):
    _order(app)
    api = Messenger()
    with app.app_context():
        dispatch(_callback(OTHER_UID, f"v1:{action}:{REF}"), api)
        dispatch(_callback(OTHER_UID, f"v1:{action}:HB-ZZZZZZZZ"), api)
        foreign, missing = api.messages[-2][1], api.messages[-1][1]
        assert foreign == missing == _en("bot.order.unavailable")
        assert _conv(app, OTHER_UID) is None


# --- address step ----------------------------------------------------------------------------------

@pytest.mark.parametrize("code", sorted(BAD_ADDRESSES))
def test_every_invalid_address_gets_the_same_reply_and_keeps_the_step(app, stagenet, code):
    _order(app)
    api = Messenger()
    with app.app_context():
        _start(app, api)
        dispatch(_text(UID, BAD_ADDRESSES[code]), api)
        assert api.last == _en("bot.refund.invalid", network="stagenet")
        assert _conv(app) == {"step": "refund_addr", "ref": REF}


def test_five_wrong_addresses_end_the_step(app, stagenet):
    _order(app)
    api = Messenger()
    with app.app_context():
        _start(app, api)
        for _ in range(5):
            dispatch(_text(UID, BAD_ADDRESSES["bad_checksum"]), api)
            assert api.last == _en("bot.refund.invalid", network="stagenet")
        dispatch(_text(UID, CUSTOMER_ADDR), api)
        assert api.last == _en("bot.refund.too_many")
        assert _conv(app) is None
        _start(app, api)  # starting again does not reset the per-user window
        assert api.last == _en("bot.refund.too_many")
        assert _conv(app) is None


def test_invoice_address_is_refused(app, stagenet):
    order_id = _order(app)
    api = Messenger()
    with app.app_context():
        _start(app, api)
        dispatch(_text(UID, INVOICE_ADDR), api)
        assert api.last == _en("bot.refund.own_address")
        assert _conv(app) == {"step": "refund_addr", "ref": REF}
        with pytest.raises(ApiError) as caught:
            orders.store_refund_address(order_id, INVOICE_ADDR, source="customer_bot")
        assert caught.value.code == "refund_own_address"


def test_valid_address_asks_for_confirmation_and_is_encrypted_in_redis(app, stagenet):
    _order(app)
    api = Messenger()
    with app.app_context():
        _to_confirm(app, api, CUSTOMER_SUBADDR)
        # 02 §4.5: the customer sees the whole address once, in their private chat, to check it.
        assert api.last == _en("bot.refund.confirm", ref=REF, address=CUSTOMER_SUBADDR)
        assert api.buttons() == [f"v1:rfy:{REF}", f"v1:rfa:{REF}"]
        state = _conv(app)
        assert state["step"] == "refund_confirm" and state["ref"] == REF
        assert crypto.decrypt(state["addr_enc"]) == CUSTOMER_SUBADDR
        raw = get_redis().get(_conv_key(app))
        assert CUSTOMER_SUBADDR.encode() not in raw
        assert 0 < get_redis().ttl(_conv_key(app)) <= 600
        assert all(CUSTOMER_SUBADDR not in json.dumps(markup) for _, _, markup in api.messages)
        assert sum(CUSTOMER_SUBADDR in text for _, text, _ in api.messages) == 1


def test_confirmation_shows_the_full_address_for_checking(app, stagenet):
    """02 §4.5: the confirm screen repeats the whole address so the customer can check every character."""
    _order(app)
    api = Messenger()
    with app.app_context():
        _to_confirm(app, api)
        assert CUSTOMER_ADDR in api.last


def test_mask_address_keeps_at_most_four_characters_each_side():
    masked = mask_address(CUSTOMER_ADDR)
    assert masked == f"{CUSTOMER_ADDR[:4]}…{CUSTOMER_ADDR[-4:]}"
    assert mask_address("short") == "…"


# --- rfy -------------------------------------------------------------------------------------------

def test_rfy_saves_the_address_on_the_order_without_a_refund_request(app, stagenet):
    order_id = _order(app)
    api = Messenger()
    with app.app_context():
        _to_confirm(app, api)
        dispatch(_callback(UID, f"v1:rfy:{REF}"), api)
        assert api.last == _en("bot.refund.saved", ref=REF)
        assert _conv(app) is None
        order = db.session.get(Order, order_id)
        db.session.refresh(order)
        assert order.refund_address_source == "customer_bot"
        assert order.refund_address_enc and CUSTOMER_ADDR not in order.refund_address_enc
        assert crypto.decrypt(order.refund_address_enc) == CUSTOMER_ADDR
        assert db.session.scalar(db.select(db.func.count()).select_from(PaymentRefund)) == 0
        events = db.session.scalars(db.select(AuditEvent).where(AuditEvent.action == "order.refund_address_set")).all()
        assert len(events) == 1 and events[0].details == {"order_id": order_id, "source": "customer_bot"}


def test_rfy_replay_and_same_address_are_idempotent(app, stagenet):
    order_id = _order(app)
    api = Messenger()
    with app.app_context():
        _to_confirm(app, api)
        dispatch(_callback(UID, f"v1:rfy:{REF}"), api)
        stored = db.session.scalar(db.select(Order.refund_address_enc).where(Order.id == order_id))
        dispatch(_callback(UID, f"v1:rfy:{REF}"), api)  # replayed update: the step is gone
        assert api.last == _en("bot.refund.expired")
        orders.store_refund_address(order_id, CUSTOMER_ADDR, source="customer_bot")
        assert db.session.scalar(db.select(Order.refund_address_enc).where(Order.id == order_id)) == stored
        assert db.session.scalar(db.select(db.func.count()).select_from(AuditEvent).where(
            AuditEvent.action == "order.refund_address_set")) == 1


def test_address_can_be_changed_until_a_refund_request_exists(app, stagenet):
    order_id = _order(app)
    api = Messenger()
    with app.app_context():
        _to_confirm(app, api)
        dispatch(_callback(UID, f"v1:rfy:{REF}"), api)
        _to_confirm(app, api, CUSTOMER_SUBADDR)
        dispatch(_callback(UID, f"v1:rfy:{REF}"), api)
        assert api.last == _en("bot.refund.saved", ref=REF)
        enc = db.session.scalar(db.select(Order.refund_address_enc).where(Order.id == order_id))
        assert crypto.decrypt(enc) == CUSTOMER_SUBADDR


def test_rfy_after_the_step_expired(app, stagenet):
    order_id = _order(app)
    api = Messenger()
    with app.app_context():
        _to_confirm(app, api)
        get_redis().delete(_conv_key(app))  # what the 600 s TTL does
        dispatch(_callback(UID, f"v1:rfy:{REF}"), api)
        assert api.last == _en("bot.refund.expired")
        assert db.session.scalar(db.select(Order.refund_address_enc).where(Order.id == order_id)) == ""


def test_rfy_for_another_reference_than_the_step(app, stagenet):
    _order(app)
    other_id = _order(app, ref=REF_2)
    api = Messenger()
    with app.app_context():
        _to_confirm(app, api, ref=REF)
        dispatch(_callback(UID, f"v1:rfy:{REF_2}"), api)
        assert api.last == _en("bot.refund.expired")
        assert db.session.scalar(db.select(Order.refund_address_enc).where(Order.id == other_id)) == ""


def test_rfy_when_a_refund_request_appeared_meanwhile(app, stagenet):
    order_id = _order(app)
    api = Messenger()
    with app.app_context():
        _to_confirm(app, api)
    _refund_request(app, order_id)
    with app.app_context():
        dispatch(_callback(UID, f"v1:rfy:{REF}"), api)
        assert api.last == _en("bot.refund.locked", ref=REF)
        assert _conv(app) is None
        assert db.session.scalar(db.select(Order.refund_address_enc).where(Order.id == order_id)) == ""


def test_underpaid_funds_in_suspense_allow_the_address(app, stagenet):
    """R-15: an underpaid invoice in manual_review keeps its funds in suspense; the address is still taken."""
    order_id = _order(app, scenario="underpaid")
    api = Messenger()
    with app.app_context():
        assert ledger.refund_liability_credit(order_id) == 0
        _to_confirm(app, api)
        dispatch(_callback(UID, f"v1:rfy:{REF}"), api)
        assert api.last == _en("bot.refund.saved", ref=REF)
        enc = db.session.scalar(db.select(Order.refund_address_enc).where(Order.id == order_id))
        assert crypto.decrypt(enc) == CUSTOMER_ADDR


def test_cancel_ends_the_step(app, stagenet):
    _order(app)
    api = Messenger()
    with app.app_context():
        _start(app, api)
        dispatch(_text(UID, "/cancel"), api)
        assert api.last == _en("bot.refund.cancelled")
        assert _conv(app) is None
        count = len(api.messages)
        dispatch(_text(UID, CUSTOMER_ADDR), api)  # outside a step free text is ignored
        assert len(api.messages) == count


def test_free_text_without_a_step_creates_no_customer(app, stagenet):
    api = Messenger()
    with app.app_context():
        dispatch(_text(OTHER_UID, CUSTOMER_ADDR), api)
        assert not api.messages
        assert db.session.scalar(db.select(db.func.count()).select_from(BotCustomer)) == 0


# --- order screen ----------------------------------------------------------------------------------

@pytest.mark.parametrize(("scenario", "locked", "offered"), [
    ("overpaid", False, True), ("underpaid", False, True), ("settled", False, False), ("overpaid", True, False),
    ("partial", False, False),
])
def test_order_screen_offers_the_refund_button_only_when_open(app, stagenet, scenario, locked, offered):
    order_id = _order(app, scenario=scenario)
    if locked:
        _refund_request(app, order_id)
    api = Messenger()
    with app.app_context():
        dispatch(_callback(UID, f"v1:order:{REF}"), api)
        assert (f"v1:rfa:{REF}" in api.buttons()) is offered


# --- service ---------------------------------------------------------------------------------------

def test_store_refund_address_validates_for_the_configured_network(app, stagenet):
    order_id = _order(app)
    with app.app_context():
        for address in BAD_ADDRESSES.values():
            with pytest.raises(ApiError) as caught:
                orders.store_refund_address(order_id, address, source="customer_bot")
            assert caught.value.code == "invalid_refund_address"
            assert address not in caught.value.message
        with pytest.raises(ValueError):
            orders.store_refund_address(order_id, CUSTOMER_ADDR, source="operator")
        with pytest.raises(ApiError) as missing:
            orders.store_refund_address(order_id + 999, CUSTOMER_ADDR, source="customer_bot")
        assert missing.value.code == "order_not_found"
        assert db.session.scalar(db.select(Order.refund_address_enc).where(Order.id == order_id)) == ""


@pytest.mark.parametrize("scenario", ["settled", "partial"])
def test_store_refund_address_refuses_when_nothing_is_owed(app, stagenet, scenario):
    order_id = _order(app, scenario=scenario)
    with app.app_context():
        with pytest.raises(ApiError) as caught:
            orders.store_refund_address(order_id, CUSTOMER_ADDR, source="customer_bot")
        assert caught.value.code == "refund_not_needed"


def test_address_never_reaches_logs_jobs_audit_or_events(app, stagenet, caplog):
    caplog.set_level(logging.DEBUG)
    _order(app)
    api = Messenger()
    with app.app_context():
        _start(app, api)
        dispatch(_text(UID, BAD_ADDRESSES["bad_checksum"]), api)
        dispatch(_text(UID, INVOICE_ADDR), api)
        dispatch(_text(UID, CUSTOMER_ADDR), api)
        dispatch(_callback(UID, f"v1:rfy:{REF}"), api)
        assert api.last == _en("bot.refund.saved", ref=REF)
        stored = [json.dumps([job.params, job.result, job.error], default=str)
                  for job in db.session.scalars(db.select(Job))]
        stored += [json.dumps(event.details, default=str) for event in db.session.scalars(db.select(AuditEvent))]
        stored += [json.dumps(event.data, default=str) for event in db.session.scalars(db.select(PaymentEvent))]
        stored += [str(value) for key in get_redis().keys("*") if get_redis().type(key) == b"string"
                   for value in [get_redis().get(key)]]
        for secret in (*ALL_SECRETS, BAD_ADDRESSES["bad_checksum"]):
            assert secret not in caplog.text
            assert all(secret not in row for row in stored)
            assert all(secret not in json.dumps(markup) for _, _, markup in api.messages)
            # Replies: only the confirm screen repeats the customer's own address (02 §4.5), once.
            shown = sum(secret in text for _, text, _ in api.messages)
            assert shown == (1 if secret == CUSTOMER_ADDR else 0), secret
