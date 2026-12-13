"""Ledger service tests with an in-memory database and no Flask app startup."""
from __future__ import annotations

from dataclasses import replace
from uuid import UUID

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.services.payments import LedgerError, ledger
from app.services.payments.ledger import LedgerOp

RECEIPT = LedgerOp(
    idem_key="receipt:11:tx",
    kind="receipt",
    entries=(("customer_receipts", 100), ("suspense", -100)),
    invoice_id=11,
    order_id=1,
    tx_hash="a" * 64,
    memo="confirmed",
)


@pytest.fixture
def session(monkeypatch):
    engine = create_engine("sqlite://")
    try:
        with Session(engine) as session:
            session.execute(text("""
                CREATE TABLE ledger_journals (
                    id CHAR(32) PRIMARY KEY DEFAULT (lower(hex(randomblob(16)))),
                    idem_key TEXT NOT NULL UNIQUE,
                    kind TEXT NOT NULL,
                    invoice_id INTEGER,
                    order_id INTEGER NOT NULL,
                    tx_hash TEXT,
                    memo TEXT NOT NULL,
                    created_by INTEGER
                )
            """))
            session.execute(text("""
                CREATE TABLE ledger_entries (
                    journal_id CHAR(32) NOT NULL REFERENCES ledger_journals(id),
                    account TEXT NOT NULL,
                    amount_atomic INTEGER NOT NULL
                )
            """))
            session.commit()
            monkeypatch.setattr(ledger.db, "session", session)
            yield session
    finally:
        engine.dispose()


def test_post_writes_balanced_journal(session):
    journal_id = ledger.post(RECEIPT, created_by=7)

    assert isinstance(journal_id, UUID)
    header = session.execute(text("""
        SELECT id, idem_key, kind, invoice_id, order_id, tx_hash, memo, created_by
        FROM ledger_journals
    """)).one()
    assert header == (journal_id.hex, "receipt:11:tx", "receipt", 11, 1, RECEIPT.tx_hash, "confirmed", 7)
    entries = session.execute(text("SELECT account, amount_atomic FROM ledger_entries WHERE journal_id = :id"), {
        "id": journal_id.hex,
    }).all()
    assert set(entries) == set(RECEIPT.entries)
    assert len(entries) == len(RECEIPT.entries)
    assert sum(amount for _, amount in entries) == 0

    session.rollback()
    assert session.scalar(text("SELECT count(*) FROM ledger_journals")) == 0
    assert session.scalar(text("SELECT count(*) FROM ledger_entries")) == 0


def test_post_is_idempotent(session):
    assert ledger.post(RECEIPT) is not None
    assert ledger.post(RECEIPT) is None
    session.commit()

    assert ledger.post(RECEIPT) is None
    assert session.scalar(text("SELECT count(*) FROM ledger_journals")) == 1
    assert session.scalar(text("SELECT count(*) FROM ledger_entries")) == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"entries": ()},
        {"entries": (("suspense", -1),)},
        {"entries": (("customer_receipts", 100), ("suspense", -99))},
        {"entries": (("customer_receipts", 0), *RECEIPT.entries)},
        {"entries": (("customer_receipts", True), ("suspense", -1))},
        {"entries": (("customer_receipts", 1.0), ("suspense", -1))},
        {"entries": (("customer_receipts", 2**63), ("suspense", -(2**63)))},
        {"entries": (("customer_receipts", 2**63 - 1), ("suspense", -(2**63) - 1), ("write_off", 2))},
        {"entries": (("unknown", 100), ("suspense", -100))},
        {"idem_key": "unknown:11:tx"},
        {"idem_key": "receipt"},
        {"idem_key": "receipt:" + "a" * 153},
    ],
)
def test_post_validates_before_db(monkeypatch, changes):
    def unexpected_execute(*args, **kwargs):
        pytest.fail("invalid operation touched the database")

    monkeypatch.setattr(ledger.db.session, "execute", unexpected_execute)
    with pytest.raises(LedgerError):
        ledger.post(replace(RECEIPT, **changes))


def test_balances_per_invoice_and_order(session):
    assert ledger.post(RECEIPT) is not None
    assert ledger.post(replace(RECEIPT, idem_key="receipt:12:tx", invoice_id=12)) is not None
    assert ledger.post(replace(RECEIPT, idem_key="receipt:21:tx", invoice_id=21, order_id=2)) is not None
    reject = LedgerOp("reject:12", "reject", (("suspense", 100), ("refund_liability", -100)), 12, 1)
    assert ledger.post(reject) is not None
    refund_due = LedgerOp("refund_due:1", "refund_due", (("revenue", 25), ("refund_liability", -25)), None, 2)
    assert ledger.post(refund_due) is not None

    assert ledger.suspense_credit(11) == 100
    assert ledger.suspense_credit(12) == 0
    assert ledger.suspense_credit(99) == 0
    assert ledger.refund_liability_credit(1) == 100
    assert ledger.refund_liability_credit(2) == 25
    assert ledger.refund_liability_credit(99) == 0
    total = ledger.balance("customer_receipts")
    assert type(total) is int
    assert total == 300
    assert ledger.balance("customer_receipts", invoice_id=11, order_id=1) == 100
    assert ledger.balance("customer_receipts", invoice_id=11, order_id=2) == 0


@pytest.mark.parametrize(
    ("received", "operations", "expected_balances"),
    [
        pytest.param(100, [
            ("settle:11", "settle", (("suspense", 100), ("revenue", -100)), 0),
        ], (100, -100, 0), id="exact"),
        pytest.param(120, [
            ("settle:11", "settle", (("suspense", 100), ("revenue", -100)), 0),
            ("overpay:11", "overpay", (("suspense", 20), ("refund_liability", -20)), 20),
        ], (120, -100, 0), id="overpayment"),
        pytest.param(98, [
            ("settle:11", "settle", (("suspense", 98), ("write_off", 2), ("revenue", -100)), 0),
        ], (98, -100, 2), id="tolerance"),
        pytest.param(100, [
            ("settle:11", "settle", (("suspense", 100), ("revenue", -100)), 0),
            ("receipt:11:late", "receipt", (("customer_receipts", 30), ("suspense", -30)), 0),
            ("extra:11:late", "extra", (("suspense", 30), ("refund_liability", -30)), 30),
        ], (130, -100, 0), id="late-payment"),
        pytest.param(70, [
            ("reject:11", "reject", (("suspense", 70), ("refund_liability", -70)), 70),
            ("refund_sent:1", "refund_sent", (("refund_liability", 70), ("customer_receipts", -70)), 0),
        ], (0, 0, 0), id="reject-and-refund"),
        pytest.param(100, [
            ("settle:11", "settle", (("suspense", 100), ("revenue", -100)), 0),
            ("refund_due:1", "refund_due", (("revenue", 100), ("refund_liability", -100)), 100),
            ("refund_sent:1", "refund_sent", (("refund_liability", 60), ("customer_receipts", -60)), 40),
        ], (40, 0, 0), id="paid-order-refund"),
        pytest.param(70, [
            ("manual:11:1", "manual_settlement", (("suspense", 70), ("revenue", -70)), 0),
        ], (70, -70, 0), id="manual-settlement"),
    ],
)
def test_invariants_across_scenarios(session, received, operations, expected_balances):
    receipt = replace(RECEIPT, entries=(("customer_receipts", received), ("suspense", -received)))
    assert ledger.post(receipt) is not None
    assert ledger.suspense_credit(11) == received
    assert ledger.refund_liability_credit(1) == 0

    for key, kind, entries, pending_refunds in operations:
        assert ledger.post(LedgerOp(key, kind, entries, 11, 1)) is not None
        assert ledger.suspense_credit(11) >= 0
        assert ledger.refund_liability_credit(1) >= pending_refunds

    assert ledger.suspense_credit(11) == 0
    assert ledger.refund_liability_credit(1) == operations[-1][3]
    assert tuple(ledger.balance(account, order_id=1) for account in ("customer_receipts", "revenue", "write_off")) == expected_balances
