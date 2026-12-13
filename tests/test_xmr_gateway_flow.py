"""The gateway's persistent workflow with fake provider and queue I/O."""
from datetime import timedelta
from decimal import Decimal

from app.extensions import db
from app.jobs.core import HANDLERS, now
from app.models import (
    AppSetting,
    Integration,
    Job,
    LedgerJournal,
    Order,
    PaymentInvoice,
    PaymentWitnessCheck,
    Product,
    StockItem,
)
from app.services import notify, orders
from app.services.payments import orchestrator, policy
from app.services.payments.providers import registry
from app.services.payments.providers.base import ProviderInvoice, ProviderInvoiceState, ProviderTx
from tests.test_delivery import add_stock, make_product

ADDRESS = "5" + "A" * 94
TX_HASH = "b" * 64


class FakeProvider:
    id = "moneropay"

    def __init__(self):
        self.opens = 0
        self.transfers = ()

    def create_invoice(self, *, amount_atomic, reference):
        self.opens += 1
        assert amount_atomic == 10**12
        return ProviderInvoice(ADDRESS, ADDRESS)

    def get_invoice(self, external_id):
        assert external_id == ADDRESS
        return ProviderInvoiceState(ADDRESS, self.transfers)


def _setup(app, monkeypatch):
    monkeypatch.setitem(app.config, "PAYMENTS_ENABLED", True)
    monkeypatch.setitem(app.config, "MONERO_NETWORK", "stagenet")
    pending = []
    provider = FakeProvider()
    monkeypatch.setattr(notify, "push_deferred", lambda jobs: pending.extend(job.type for job in jobs))
    monkeypatch.setattr(registry, "active", lambda integration_id: provider)
    product = make_product(app)
    item = add_stock(app, product)[0]
    with app.app_context():
        db.session.get(Product, product).price_usd = Decimal(25)
        stamp = now()
        db.session.add_all([
            Integration(name="fixture", provider="moneropay", auth_type="none", base_url="http://moneropay:5000",
                        status="active"),
            AppSetting(key=policy.NODE_STATE_KEY, value={"status": "healthy", "intake_paused": False,
                       "witness_available": True, "checked_at": stamp.isoformat(),
                       "healthy_since": (stamp - timedelta(minutes=10)).isoformat(), "primary_height": 100}),
            AppSetting(key=policy.XMR_RATE_KEY, value={"rate": "25", "fetched_at": stamp.isoformat()}),
        ])
        db.session.commit()
        integration_id = db.session.scalar(db.select(Integration.id))
    monkeypatch.setattr(registry, "select_integration", lambda: db.session.get(Integration, integration_id))
    return product, item, provider, pending


def test_stagenet_flow_delivers_once_only_after_independent_witness(app, monkeypatch):
    product, item_id, provider, pending = _setup(app, monkeypatch)
    with app.app_context():
        placed = orders.place(product, channel="api", external_ref="order-test-1", actor_label="test")
        repeated = orders.place(product, channel="api", external_ref="order-test-1", actor_label="test")
        assert repeated == placed
        assert pending.count("payments.open_invoice") == 1
        item = db.session.get(StockItem, item_id)
        assert (item.status, item.reserved_order_id) == ("reserved", placed.order_id)
        invoice_id = orchestrator.open_invoice(placed.order_id)
        assert orchestrator.open_invoice(placed.order_id) == invoice_id and provider.opens == 1
        invoice = db.session.get(PaymentInvoice, invoice_id)
        assert (invoice.status, invoice.expires_at_height) == ("pending", 115)
        provider.transfers = (ProviderTx(TX_HASH, ADDRESS, 10**12, 10, 100, locked=False),)
        assert orchestrator.refresh_invoice(invoice_id) == "changed"
        assert db.session.get(PaymentInvoice, invoice_id).status == "confirming"
        assert db.session.get(Order, placed.order_id).delivery_link_id is None
        assert db.session.scalar(db.select(db.func.count()).select_from(LedgerJournal)) == 0
        db.session.add(PaymentWitnessCheck(
            invoice_id=invoice_id, node_id="witness-a", operator="other", transport="tor",
            method="block_inclusion", verdict="agree", reason="included",
            txs=[{"tx_hash": TX_HASH, "primary_height": 100, "witness_confirmations": 10, "verdict": "agree"}],
        ))
        db.session.commit()

        assert orchestrator.refresh_invoice(invoice_id) == "changed"
        assert orchestrator.refresh_invoice(invoice_id) == "unchanged"
        assert pending.count("order.fulfill") == 1
        result = orders.fulfill(placed.order_id)
        assert orders.fulfill(placed.order_id) == {"status": "already_fulfilled"}
        assert result["status"] == "fulfilled"
        assert db.session.get(StockItem, item_id).reserved_link_id == result["link_id"]
        assert db.session.get(StockItem, item_id).reserved_order_id is None
        assert db.session.get(PaymentInvoice, invoice_id).status == "confirmed"
        assert db.session.get(Order, placed.order_id).status == "fulfilled"
        assert set(db.session.scalars(db.select(LedgerJournal.kind))) == {"receipt", "settle"}
        assert list(db.session.scalars(db.select(Job.params).where(Job.type == "order.fulfill"))) == [
            {"order_id": placed.order_id},
        ]


def test_all_provider_jobs_are_bound_to_payment_queue():
    for kind in ("open_invoice", "check_invoice", "cancel_invoice", "reconcile"):
        assert HANDLERS[f"payments.{kind}"].queue == "payments"
    assert HANDLERS["order.fulfill"].queue is None
