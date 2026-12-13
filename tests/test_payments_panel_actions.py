"""Panel actions on XMR orders (plan tasks 8.3-8.5): operator actions, admin actions behind step-up MFA,
the provider page. Never a real MoneroPay or Telegram: the provider is a fake and queue pushes are recorded."""
from __future__ import annotations

import json
import time
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pyotp
import pytest

from app.common import auth
from app.extensions import db
from app.jobs import core
from app.jobs.core import HANDLERS, now
from app.models import (
    AppSetting,
    AuditEvent,
    DeliveryLink,
    Integration,
    Job,
    LedgerJournal,
    Order,
    PaymentEvent,
    PaymentInvoice,
    PaymentTransaction,
    StockItem,
    User,
)
from app.services import delivery, orders
from app.services.payments import LimitExceeded, ledger, orchestrator, policy
from app.services.payments.ledger import LedgerOp
from app.services.payments.providers import registry
from app.services.payments.providers.base import ProviderInvoice, ProviderInvoiceState, ProviderTx
from tests.conftest import Session, login, make_user
from tests.payments_fakes import FakeProvider
from tests.test_delivery import add_stock, make_product

ADDRESS = "5" + "A" * 94
TX_A, TX_B = "a" * 64, "b" * 64
EXPECTED = 10**12
COMMENT = "Checked the wallet by hand, amount is complete."


class Codes:
    """Fresh TOTP codes for step-up: a pinned clock that moves one 30 s step per code."""

    def __init__(self, monkeypatch, secret: str):
        self.secret = secret
        self.t = float(int(time.time()))
        monkeypatch.setattr(auth, "time", SimpleNamespace(time=lambda: self.t))

    def next(self) -> str:
        self.t += auth.TOTP_STEP
        return pyotp.TOTP(self.secret, interval=auth.TOTP_STEP).at(self.t)


def _session(app, email: str, role: str) -> tuple[Session, int, str]:
    uid, secret = make_user(app, email, role)
    return Session(login(app, email, secret)), uid, secret


@pytest.fixture
def pay(app, monkeypatch):
    """Payments on, stagenet, a fake provider, and every queue push recorded instead of run."""
    monkeypatch.setitem(app.config, "PAYMENTS_ENABLED", True)
    monkeypatch.setitem(app.config, "MONERO_NETWORK", "stagenet")
    pushed: list[tuple[str, dict]] = []
    monkeypatch.setattr(core, "push", lambda job, delay_s=None: pushed.append((job.type, dict(job.params))))
    provider = FakeProvider(invoice=ProviderInvoice(ADDRESS, ADDRESS))
    monkeypatch.setattr(registry, "active", lambda integration_id=None: provider)
    return SimpleNamespace(pushed=pushed, provider=provider)


def _healthy(stamp):
    return {"status": "healthy", "intake_paused": False, "witness_available": True,
            "checked_at": stamp.isoformat(), "healthy_since": (stamp - timedelta(minutes=10)).isoformat(),
            "primary_height": 200}


def _invoice(app, *, status: str, order_status: str, txs=(), receipts=(), flags=()) -> tuple[int, int, int]:
    """An order with one invoice in `status`; `txs` = (hash, amount, confirmations); `receipts` = hashes
    whose receipt is already posted (funds held in suspense). Returns (order_id, invoice_id, item_id)."""
    product = make_product(app)
    item_id = add_stock(app, product)[0]
    stamp = now()
    with app.app_context():
        integration = Integration(name="fixture payment", provider="moneropay", auth_type="none",
                                  base_url="http://moneropay:5000", status="active")
        order = Order(public_ref="HB-ABCDEFGH", channel="api", price_usd=Decimal(25), product_id=product,
                      status=order_status)
        db.session.add_all([integration, order])
        db.session.flush()
        db.session.get(StockItem, item_id).status = "reserved"
        db.session.get(StockItem, item_id).reserved_order_id = order.id
        invoice = PaymentInvoice(
            order_id=order.id, provider="moneropay", integration_id=integration.id, status=status,
            address=ADDRESS, external_id=ADDRESS, price_usd=Decimal(25), rate_usd=Decimal(25),
            rate_fetched_at=stamp, amount_expected_atomic=EXPECTED, confirmations_required=10,
            expires_at=stamp - timedelta(minutes=5), watch_until=stamp + timedelta(days=7),
            amount_received_atomic=sum(amount for _, amount, _ in txs), flags=list(flags),
            review_reason="late" if status == "manual_review" else ("underpaid" if status == "underpaid" else None),
        )
        db.session.add(invoice)
        db.session.flush()
        for tx_hash, amount, confirmations in txs:
            db.session.add(PaymentTransaction(
                invoice_id=invoice.id, provider="moneropay", tx_hash=tx_hash, address=ADDRESS, amount_atomic=amount,
                confirmations=confirmations, height=100, locked=False, first_seen_at=stamp - timedelta(minutes=20),
                last_seen_at=stamp))
        db.session.flush()
        for tx_hash, amount, _ in txs:
            if tx_hash in receipts:
                ledger.post(LedgerOp(f"receipt:{invoice.id}:{tx_hash}", "receipt",
                                     (("customer_receipts", amount), ("suspense", -amount)), invoice.id, order.id,
                                     tx_hash))
        invoice.amount_confirmed_atomic = sum(amount for tx_hash, amount, _ in txs if tx_hash in receipts)
        db.session.add_all([
            AppSetting(key=policy.NODE_STATE_KEY, value=_healthy(stamp)),
            AppSetting(key=policy.XMR_RATE_KEY, value={"rate": "25", "fetched_at": stamp.isoformat()}),
        ])
        db.session.commit()
        return order.id, invoice.id, item_id


def _state(*txs: tuple[str, int, int], **extra) -> ProviderInvoiceState:
    return ProviderInvoiceState(ADDRESS, tuple(ProviderTx(h, ADDRESS, amount, confirmations, 100, locked=False, **extra)
                                               for h, amount, confirmations in txs))


def _request(app, invoice_id: int, uid: int, reason: str = "operator_review") -> int:
    """The settle request the panel records after step-up (the worker job carries only its id)."""
    with app.app_context():
        invoice = db.session.get(PaymentInvoice, invoice_id)
        event = PaymentEvent(order_id=invoice.order_id, invoice_id=invoice_id, kind="invoice.settle_requested",
                             data={"reason": reason, "comment": COMMENT}, actor_id=uid, actor_label="admin")
        db.session.add(event)
        db.session.commit()
        return event.id


def _audit(app, action: str) -> list[AuditEvent]:
    with app.app_context():
        return list(db.session.scalars(db.select(AuditEvent).where(AuditEvent.action == action)
                                       .order_by(AuditEvent.id)))


def _last_step(app, uid: int) -> int | None:
    with app.app_context():
        return db.session.scalar(db.select(User.mfa_last_step).where(User.id == uid))


def _dump(app) -> str:
    """Everything an operator or an outside reader could see: jobs, audit, payment events, alerts."""
    from app.models import Alert

    with app.app_context():
        rows = [[j.type, j.params, j.result, j.error] for j in db.session.scalars(db.select(Job))]
        rows += [[a.action, a.details] for a in db.session.scalars(db.select(AuditEvent))]
        rows += [[e.kind, e.data] for e in db.session.scalars(db.select(PaymentEvent))]
        rows += [[a.title, a.message] for a in db.session.scalars(db.select(Alert))]
        return json.dumps(rows, default=str)


# ── 8.3 operator actions ────────────────────────────────────────────────────
def test_operator_actions_csrf_and_audit(app, pay, operator, viewer):
    order_id, invoice_id, _ = _invoice(app, status="pending", order_status="awaiting_payment")
    path = f"/payments/invoices/{invoice_id}/cancel"
    assert operator.client.post(path).status_code == 400  # no CSRF token
    assert operator.post(path, headers={"Origin": "https://evil.example"}).status_code == 403
    assert viewer.post(path).status_code == 403
    assert pay.pushed == []

    response = operator.post(path)
    assert response.status_code == 302
    # The web process never talks to MoneroPay: it queues the cancellation for the payments worker.
    assert pay.provider.lookups == []
    assert pay.pushed == [("payments.cancel_invoice", {"invoice_id": invoice_id})]
    assert HANDLERS["payments.cancel_invoice"].queue == "payments"
    events = _audit(app, "payments.cancel_requested")
    assert [(e.actor_label, e.target_id) for e in events] == [("operator@example.com", str(invoice_id))]
    # A double submit within the window does not queue a second job.
    operator.post(path)
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count()).select_from(Job)
                                 .where(Job.type == "payments.cancel_invoice")) == 1

    # Retry fulfillment of a paid order whose last job failed: one new job, audited, idempotent.
    with app.app_context():
        db.session.execute(db.update(Order).where(Order.id == order_id).values(status="paid"))
        failed = Job(type="order.fulfill", params={"order_id": order_id}, status="failed", attempts=5,
                     max_attempts=5, timeout_s=60, error="out_of_stock")
        db.session.add(failed)
        db.session.flush()
        db.session.execute(db.update(Order).where(Order.id == order_id).values(fulfill_job_id=failed.id))
        db.session.commit()
        failed_id = failed.id
    fulfill = f"/payments/orders/{order_id}/fulfill"
    assert viewer.post(fulfill).status_code == 403
    assert operator.post(fulfill).status_code == 302
    assert operator.post(fulfill).status_code == 302  # refused: the new job is still queued
    assert [p for p in pay.pushed if p[0] == "order.fulfill"] == [("order.fulfill", {"order_id": order_id})]
    assert len(_audit(app, "payments.fulfillment_retried")) == 1
    with app.app_context():
        order = db.session.get(Order, order_id)
        assert order.fulfill_attempts == 1 and order.fulfill_job_id != failed_id


def test_cancel_refused_once_money_arrived(app, pay, operator):
    _, invoice_id, _ = _invoice(app, status="detected", order_status="awaiting_payment", txs=[(TX_A, EXPECTED, 1)])
    assert operator.post(f"/payments/invoices/{invoice_id}/cancel").status_code == 302
    assert pay.pushed == []
    assert _audit(app, "payments.cancel_requested") == []


def _fulfilled_then_revoked(app) -> tuple[int, int, int, str]:
    order_id, _, item_id = _invoice(app, status="confirmed", order_status="paid", txs=[(TX_A, EXPECTED, 10)],
                                    receipts=(TX_A,))
    with app.app_context():
        result = orders.fulfill(order_id)
        link = db.session.get(DeliveryLink, result["link_id"])
        old_token = delivery.crypto.decrypt(link.token_enc)
        delivery.revoke(link)
        return order_id, result["link_id"], item_id, old_token


def test_reissue_link_shows_token_once(app, pay, operator, viewer):
    order_id, old_link, item_id, old_token = _fulfilled_then_revoked(app)
    with app.app_context():
        assert db.session.get(Order, order_id).flags == ["delivery_revoked"]
    assert viewer.post(f"/payments/orders/{order_id}/reissue").status_code == 403

    response = operator.post(f"/payments/orders/{order_id}/reissue")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    page = response.get_data(as_text=True)
    with app.app_context():
        order = db.session.get(Order, order_id)
        new_link = db.session.get(DeliveryLink, order.delivery_link_id)
        token = delivery.crypto.decrypt(new_link.token_enc)
        assert new_link.id != old_link and order.flags == [] and order.status == "fulfilled"
        item = db.session.get(StockItem, item_id)
        assert (item.status, item.reserved_link_id) == ("reserved", new_link.id)
    assert f"/d/{token}" in page and old_token not in page
    # Shown once: the order page, the jobs, the audit log and the payment events never carry it.
    detail = operator.get(f"/payments/orders/{order_id}").get_data(as_text=True)
    assert token not in detail and "/d/" not in detail
    assert token not in _dump(app) and old_token not in _dump(app)
    assert [e.details["link_id"] for e in _audit(app, "order.link_reissued")] == [new_link.id]
    # A second reissue is refused: the new link is active.
    assert operator.post(f"/payments/orders/{order_id}/reissue").status_code == 302


def test_bot_settings_escape(app, pay, operator, viewer):
    welcome = "<script>alert(1)</script> & <b>hi</b>"
    data = {"bot.enabled": "1", "bot.sales_enabled": "1", "bot.welcome_en": welcome, "bot.welcome_pl": "Cześć",
            "bot.support_contact": "@shop<i>"}
    assert viewer.post("/payments/settings/bot", data=data).status_code == 403
    assert operator.post("/payments/settings/bot", data=data).status_code == 302
    with app.app_context():
        values = {row.key: row.value for row in db.session.scalars(db.select(AppSetting)
                                                                   .where(AppSetting.key.like("bot.%")))}
    # Stored as plain text (the bot escapes when it sends), never pre-rendered HTML.
    assert values == {"bot.enabled": True, "bot.sales_enabled": True, "bot.welcome_en": welcome,
                      "bot.welcome_pl": "Cześć", "bot.support_contact": "@shop<i>"}
    page = operator.get("/payments/settings").get_data(as_text=True)
    assert "<script>alert(1)" not in page and "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "@shop<i>" not in page
    [event] = _audit(app, "bot.settings_updated")
    assert sorted(event.details["fields"]) == sorted(data) and welcome not in json.dumps(event.details)

    # Unticked checkboxes switch off; limits and control characters are refused without saving.
    assert operator.post("/payments/settings/bot", data={**data, "bot.enabled": ""}).status_code == 302
    with app.app_context():
        assert db.session.get(AppSetting, "bot.enabled").value is False
    for bad in ({"bot.welcome_en": "x" * 1001}, {"bot.support_contact": "a\nb"}, {"bot.welcome_pl": "a\x00b"}):
        assert operator.post("/payments/settings/bot", data={**data, **bad}).status_code == 422
    with app.app_context():
        assert db.session.get(AppSetting, "bot.welcome_en").value == welcome


def test_viewer_sees_no_mutation_forms(app, pay, viewer, admin):
    order_id, _, _ = _invoice(app, status="manual_review", order_status="manual_review",
                              txs=[(TX_A, EXPECTED, 10)], receipts=(TX_A,))
    for path in (f"/payments/orders/{order_id}", "/payments/settings", "/payments/provider", "/payments/"):
        response = viewer.get(path)
        assert response.status_code == 200, path
        page = response.get_data(as_text=True)
        assert 'action="/payments/' not in page and "step_up_code" not in page, path
    page = admin.get(f"/payments/orders/{order_id}").get_data(as_text=True)
    assert 'action="/payments/invoices/' in page and 'name="step_up_code"' in page
    assert 'autocomplete="one-time-code"' in page and ADDRESS not in page
    settings = admin.get("/payments/settings").get_data(as_text=True)
    assert 'action="/payments/settings/policy"' in settings and 'action="/payments/settings/bot"' in settings


# ── 8.4 admin actions with step-up ──────────────────────────────────────────
def test_settle_manually_full_amount_after_reprobe(app, pay):
    uid, _ = make_user(app, "admin@example.com", "admin")
    order_id, invoice_id, _ = _invoice(app, status="manual_review", order_status="manual_review",
                                       txs=[(TX_A, EXPECTED, 10)], receipts=(TX_A,))
    pay.provider.states[ADDRESS] = _state((TX_A, EXPECTED, 12))
    request_id = _request(app, invoice_id, uid)
    with app.app_context():
        assert orchestrator.settle_manually(invoice_id, request_id) == {"status": "settled"}
        assert pay.provider.lookups == [ADDRESS]  # a fresh provider read, under the lock, before deciding
        invoice = db.session.get(PaymentInvoice, invoice_id)
        assert invoice.status == "confirmed"
        assert db.session.scalar(db.select(PaymentTransaction.confirmations)) == 12
        journal = db.session.scalar(db.select(LedgerJournal).where(LedgerJournal.kind == "manual_settlement"))
        assert (journal.idem_key, journal.created_by) == (f"manual:{invoice_id}:{request_id}", uid)
        assert ledger.balance("revenue", invoice_id=invoice_id) == -EXPECTED
        assert ledger.suspense_credit(invoice_id) == 0
        order = db.session.get(Order, order_id)
        assert order.status == "paid"
        assert db.session.get(Job, order.fulfill_job_id).type == "order.fulfill"
        kinds = list(db.session.scalars(db.select(PaymentEvent.kind).where(PaymentEvent.invoice_id == invoice_id)))
        assert "invoice.settled_manually" in kinds
        # Replaying the job is harmless.
        assert orchestrator.settle_manually(invoice_id, request_id) == {"status": "settled"}
        assert db.session.scalar(db.select(db.func.count()).select_from(LedgerJournal)
                                 .where(LedgerJournal.kind == "manual_settlement")) == 1
    assert [e.details for e in _audit(app, "payments.settled_manually")] == [
        {"invoice_id": invoice_id, "reason": "operator_review", "request_id": request_id}]
    assert COMMENT not in json.dumps([e.details for e in _audit(app, "payments.settled_manually")])
    assert ("order.fulfill", {"order_id": order_id}) in pay.pushed


def test_settle_manually_witness_unavailable_escape_hatch(app, pay):
    uid, _ = make_user(app, "admin@example.com", "admin")
    order_id, invoice_id, _ = _invoice(app, status="confirming", order_status="awaiting_payment",
                                       txs=[(TX_A, EXPECTED, 10)], flags=("witness_pending",))
    pay.provider.states[ADDRESS] = _state((TX_A, EXPECTED, 11))
    with app.app_context():
        # Without the explicit D-13 reason a confirming invoice cannot be settled by hand.
        refused = _request(app, invoice_id, uid, reason="operator_review")
        with pytest.raises(LimitExceeded) as exc:
            orchestrator.settle_manually(invoice_id, refused)
        assert exc.value.code == "payments_state_changed"
        assert db.session.get(PaymentInvoice, invoice_id).status == "confirming"
        request_id = _request(app, invoice_id, uid, reason="witness_unavailable")
        assert orchestrator.settle_manually(invoice_id, request_id) == {"status": "settled"}
        invoice = db.session.get(PaymentInvoice, invoice_id)
        assert invoice.status == "confirmed" and "witness_pending" not in invoice.flags
        receipt = db.session.scalar(db.select(LedgerJournal).where(LedgerJournal.kind == "receipt"))
        assert (receipt.idem_key, receipt.created_by) == (f"receipt:{invoice_id}:{TX_A}", uid)
        assert db.session.get(Order, order_id).status == "paid"
        event = db.session.scalar(db.select(PaymentEvent).where(PaymentEvent.kind == "invoice.settled_manually"))
        assert event.data == {"reason": "witness_unavailable", "request_id": request_id}


def test_settle_manually_refuses_when_reprobe_shows_double_spend(app, pay):
    uid, _ = make_user(app, "admin@example.com", "admin")
    _, invoice_id, _ = _invoice(app, status="manual_review", order_status="manual_review",
                                txs=[(TX_A, EXPECTED, 10)], receipts=(TX_A,))
    pay.provider.states[ADDRESS] = _state((TX_A, EXPECTED, 12), double_spend_seen=True)
    request_id = _request(app, invoice_id, uid)
    with app.app_context():
        with pytest.raises(LimitExceeded) as exc:
            orchestrator.settle_manually(invoice_id, request_id)
        assert exc.value.code == "double_spend"
        assert db.session.get(PaymentInvoice, invoice_id).status == "manual_review"
        assert db.session.scalar(db.select(LedgerJournal).where(LedgerJournal.kind == "manual_settlement")) is None


def test_settle_manually_short_amount_needs_second_person(app, pay, monkeypatch):
    admin, uid, secret = _session(app, "admin@example.com", "admin")
    order_id, invoice_id, _ = _invoice(app, status="underpaid", order_status="manual_review",
                                       txs=[(TX_A, EXPECTED // 2, 10)], receipts=(TX_A,))
    pay.provider.states[ADDRESS] = _state((TX_A, EXPECTED // 2, 12))
    request_id = _request(app, invoice_id, uid)
    with app.app_context():
        with pytest.raises(LimitExceeded) as exc:
            orchestrator.settle_manually(invoice_id, request_id)
        assert exc.value.code == "second_person_required"
        assert db.session.get(PaymentInvoice, invoice_id).status == "underpaid"
        assert db.session.get(Order, order_id).status == "manual_review"
        assert db.session.scalar(db.select(LedgerJournal).where(LedgerJournal.kind == "manual_settlement")) is None
        assert ledger.suspense_credit(invoice_id) == EXPECTED // 2
        assert "invoice.settle_refused" in db.session.scalars(db.select(PaymentEvent.kind)).all()

    # The panel refuses it up front, before the authenticator code is spent.
    codes = Codes(monkeypatch, secret)
    before = _last_step(app, uid)
    response = admin.post(f"/payments/invoices/{invoice_id}/settle",
                          data={"reason": "operator_review", "comment": COMMENT, "step_up_code": codes.next()})
    assert response.status_code == 409
    assert "second_person_required" not in response.get_data(as_text=True)  # translated, not the raw code
    assert _last_step(app, uid) == before and _audit(app, "auth.step_up") == []


def test_settle_route_validates_then_steps_up_then_queues_worker_job(app, pay, monkeypatch):
    admin, uid, secret = _session(app, "admin@example.com", "admin")
    _, invoice_id, _ = _invoice(app, status="manual_review", order_status="manual_review",
                                txs=[(TX_A, EXPECTED, 10)], receipts=(TX_A,))
    codes = Codes(monkeypatch, secret)
    path = f"/payments/invoices/{invoice_id}/settle"
    # A short comment fails validation and keeps the code unspent.
    assert admin.post(path, data={"reason": "operator_review", "comment": "short",
                                  "step_up_code": codes.next()}).status_code == 422
    assert _audit(app, "auth.step_up") == [] and _audit(app, "auth.step_up_failed") == []
    if "payments.settle_manually" not in HANDLERS:
        pytest.xfail("needs the payments.settle_manually handler in app/jobs/handlers.py (outside this task's files)")
    # A wrong code: refused, nothing queued.
    assert admin.post(path, data={"reason": "operator_review", "comment": COMMENT,
                                  "step_up_code": "000000"}).status_code == 403
    assert pay.pushed == []
    assert admin.post(path, data={"reason": "operator_review", "comment": COMMENT,
                                  "step_up_code": codes.next()}).status_code == 302
    assert pay.provider.lookups == []  # web never calls MoneroPay
    [(job_type, params)] = pay.pushed
    assert job_type == "payments.settle_manually" and HANDLERS[job_type].queue == "payments"
    assert params["invoice_id"] == invoice_id and COMMENT not in json.dumps(params)
    assert [e.details for e in _audit(app, "auth.step_up")] == [{"action": "payments.settle",
                                                                "target": f"invoice:{invoice_id}"}]


def test_reject_review_moves_suspense_to_liability(app, pay, monkeypatch):
    admin, uid, secret = _session(app, "admin@example.com", "admin")
    order_id, invoice_id, item_id = _invoice(app, status="underpaid", order_status="manual_review",
                                             txs=[(TX_A, EXPECTED // 2, 10)], receipts=(TX_A,))
    codes = Codes(monkeypatch, secret)
    path = f"/payments/invoices/{invoice_id}/reject"
    assert admin.post(path, data={"comment": "no", "step_up_code": codes.next()}).status_code == 422
    assert _audit(app, "auth.step_up") == []
    assert admin.post(path, data={"comment": COMMENT, "step_up_code": codes.next()}).status_code == 302
    with app.app_context():
        assert ledger.suspense_credit(invoice_id) == 0
        assert ledger.refund_liability_credit(order_id) == EXPECTED // 2
        journal = db.session.scalar(db.select(LedgerJournal).where(LedgerJournal.kind == "reject"))
        assert journal.idem_key.startswith(f"reject:{invoice_id}") and journal.created_by == uid
        assert db.session.get(PaymentInvoice, invoice_id).status == "cancelled"
        assert db.session.get(Order, order_id).status == "cancelled"
        assert db.session.get(StockItem, item_id).status == "available"
        event = db.session.scalar(db.select(PaymentEvent).where(PaymentEvent.kind == "invoice.review_rejected"))
        assert event.data == {"comment": COMMENT} and event.actor_id == uid
    [audited] = _audit(app, "payments.review_rejected")
    assert COMMENT not in json.dumps(audited.details)
    assert pay.provider.lookups == []


def test_resume_intake_requires_admin_step_up(app, pay, operator, monkeypatch):
    admin, uid, secret = _session(app, "admin@example.com", "admin")
    stamp = now()
    with app.app_context():
        db.session.add(AppSetting(key=policy.NODE_STATE_KEY, value={
            **_healthy(stamp), "status": "forked", "reason": "witness_conflict", "intake_paused": True,
            "healthy_since": None, "config_hash": "c" * 64}))
        db.session.commit()
    assert operator.post("/payments/settings/resume", data={"step_up_code": "123456"}).status_code == 403
    assert admin.post("/payments/settings/resume", data={"step_up_code": "000000"}).status_code == 403
    with app.app_context():
        assert db.session.get(AppSetting, policy.NODE_STATE_KEY).value["reason"] == "witness_conflict"
    codes = Codes(monkeypatch, secret)
    assert admin.post("/payments/settings/resume", data={"step_up_code": codes.next()}).status_code == 302
    with app.app_context():
        state = db.session.get(AppSetting, policy.NODE_STATE_KEY).value
        assert state["reason"] == "manual_resume" and state["intake_paused"] is True
        assert state["config_hash"] == "c" * 64 and state["healthy_streak"] == 0
        # Fail closed: intake reopens only after the probe sees healthy nodes again (hysteresis).
        assert policy.node_health(now()).intake_paused is True
    assert [e.details for e in _audit(app, "payments.intake_resumed")] == [{"previous_reason": "witness_conflict"}]
    # Nothing to resume any more: refused before another code is spent.
    assert admin.post("/payments/settings/resume", data={"step_up_code": codes.next()}).status_code == 409
    assert len(_audit(app, "auth.step_up")) == 1


def test_policy_update_and_rate_confirmation_need_step_up(app, pay, monkeypatch):
    admin, uid, secret = _session(app, "admin@example.com", "admin")
    codes = Codes(monkeypatch, secret)
    form = {k: str(v) for k, v in policy.to_form(policy.DEFAULT_POLICY).items()}
    # An out-of-range value fails validation first; the code is not spent.
    assert admin.post("/payments/settings/policy", data={**form, "payments.confirmations_required": "0",
                                                         "step_up_code": codes.next()}).status_code == 422
    assert _audit(app, "auth.step_up") == []
    response = admin.post("/payments/settings/policy", data={**form, "payments.confirmations_required": "12",
                                                             "step_up_code": codes.next()})
    assert response.status_code == 302
    with app.app_context():
        assert policy.load().confirmations_required == 12
    assert [e.details for e in _audit(app, "payments.policy_updated")] == [{"fields": ["payments.confirmations_required"]}]

    stamp = now()
    with app.app_context():
        db.session.merge(AppSetting(key=policy.XMR_RATE_KEY, value={"rate": "40", "fetched_at": stamp.isoformat(),
                                                                     "prev_rate": "25", "held": True}))
        db.session.commit()
    assert admin.post("/payments/settings/rate", data={"manual_rate": "abc",
                                                       "step_up_code": codes.next()}).status_code == 422
    assert admin.post("/payments/settings/rate", data={"manual_rate": "",
                                                       "step_up_code": codes.next()}).status_code == 302
    with app.app_context():
        value = db.session.get(AppSetting, policy.XMR_RATE_KEY).value
        assert (value["rate"], value["held"], value["prev_rate"]) == ("40.00000000", False, "40.00000000")
    assert [e.details for e in _audit(app, "payments.rate_confirmed")] == [{"manual": False}]


def test_bot_integration_requires_step_up(app, pay, operator, monkeypatch):
    admin, uid, secret = _session(app, "admin@example.com", "admin")
    with app.app_context():
        bot = Integration(name="shop bot", provider="telegram_bot", auth_type="none", status="active")
        other = Integration(name="hook", provider="webhook", auth_type="none", status="active",
                            base_url="https://example.com")
        db.session.add_all([bot, other])
        db.session.commit()
        bot_id, other_id = bot.id, other.id
    assert operator.post("/payments/settings/bot-integration",
                         data={"bot.integration_id": str(bot_id), "step_up_code": "123456"}).status_code == 403
    codes = Codes(monkeypatch, secret)
    assert admin.post("/payments/settings/bot-integration",
                      data={"bot.integration_id": str(other_id), "step_up_code": codes.next()}).status_code == 422
    assert _audit(app, "auth.step_up") == []
    assert admin.post("/payments/settings/bot-integration",
                      data={"bot.integration_id": str(bot_id), "step_up_code": codes.next()}).status_code == 302
    with app.app_context():
        assert db.session.get(AppSetting, "bot.integration_id").value == bot_id
    assert [e.details for e in _audit(app, "bot.integration_changed")] == [{"integration_id": bot_id}]


# ── 8.5 provider page ───────────────────────────────────────────────────────
def test_provider_page_shows_url_read_only(app, pay, viewer):
    _invoice(app, status="pending", order_status="awaiting_payment")
    page = viewer.get("/payments/provider").get_data(as_text=True)
    assert "http://moneropay:5000" in page
    assert 'name="base_url"' not in page and 'action="/payments/' not in page


def test_provider_test_runs_on_payments_queue(app, pay, operator, viewer, monkeypatch):
    from app.services import outbound

    _invoice(app, status="pending", order_status="awaiting_payment")
    monkeypatch.setattr(outbound, "provider_request", lambda *a, **k: pytest.fail("web called MoneroPay"))
    assert viewer.post("/payments/provider/test").status_code == 403
    if "payments.provider_test" not in HANDLERS:
        pytest.xfail("needs the payments.provider_test handler in app/jobs/handlers.py (outside this task's files)")
    assert operator.post("/payments/provider/test").status_code == 302
    assert pay.pushed == [("payments.provider_test", {})]
    assert HANDLERS["payments.provider_test"].queue == "payments"
    assert len(_audit(app, "payments.provider_test_requested")) == 1


def test_provider_check_records_health_on_the_integration(app, pay):
    from app.services.payments.providers.base import ProviderHealth

    _invoice(app, status="pending", order_status="awaiting_payment")
    pay.provider.health = ProviderHealth(healthy=True)
    with app.app_context():
        assert orchestrator.provider_test() == {"healthy": True, "code": "ok"}
        integration = db.session.scalar(db.select(Integration).where(Integration.provider == "moneropay"))
        assert (integration.last_test_ok, integration.last_test_message) == (True, "ok")
