from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.services.payments.chain.types import NodeHealth, TxWitness, WitnessEvidence
from app.services.payments.orchestrator import INVOICE_TRANSITIONS
from app.services.payments.providers.base import ProviderInvoiceState, ProviderTx
from app.services.payments.verification import InvoiceSnapshot, evaluate

NOW = datetime(2026, 12, 13, tzinfo=UTC)
ADDRESS = "fake-subaddress"
INVOICE = InvoiceSnapshot(1, 2, "pending", ADDRESS, 100, 10, NOW + timedelta(minutes=5), 110,
                          NOW + timedelta(days=7), frozenset(), (), frozenset(), subaddr_index=7)
TX = ProviderTx("a" * 64, ADDRESS, 100, 10, 100, locked=False)
POLICY = SimpleNamespace(witness_required=True, witness_min_agree=1, witness_max_age=timedelta(minutes=5),
                         underpay_tolerance_atomic=0)
HEALTH = NodeHealth("healthy", False, None, True)


def _evidence(**changes):
    match = replace(TxWitness(TX.tx_hash, 100, "agree", "found", 10), **changes)
    return WitnessEvidence(NOW, ("node-b",), {TX.tx_hash: match})


def _eval(*txs, invoice=INVOICE, evidence=None, health=HEALTH, policy=POLICY, **options):
    decision = evaluate(invoice, ProviderInvoiceState(ADDRESS, txs), policy, evidence, health, NOW, **options)
    path = (invoice.status, *decision.path)
    assert all(edge in INVOICE_TRANSITIONS for edge in zip(path, path[1:], strict=False))
    for op in decision.ledger_ops:
        assert sum(amount for _, amount in op.entries) == 0
    return decision


def test_fully_confirmed_payment_follows_all_edges_and_books_once():
    decision = _eval(TX, TX, evidence=_evidence())
    assert decision.path == ("detected", "confirming", "confirmed")
    assert decision.order_effect == "paid"
    assert [op.kind for op in decision.ledger_ops] == ["receipt", "settle"]


@pytest.mark.parametrize("evidence", [None, _evidence(primary_height=99),
                                      replace(_evidence(), checked_at=NOW - timedelta(minutes=6))])
def test_missing_or_outdated_proof_never_settles(evidence):
    decision = _eval(TX, evidence=evidence)
    assert decision.path == ("detected", "confirming")
    assert decision.witness_tx_hashes == (TX.tx_hash,)
    assert not decision.ledger_ops


def test_witness_cannot_be_disabled_for_remote_primary():
    policy = SimpleNamespace(**(vars(POLICY) | {"witness_required": False}))
    assert _eval(TX, policy=policy).order_effect is None


def test_mainnet_requires_amount_and_matching_subaddress():
    assert _eval(TX, evidence=_evidence(), network="mainnet").order_effect is None
    for options in ({"witness_amount_atomic": 99, "subaddr_index": 7},
                    {"witness_amount_atomic": 100, "subaddr_index": 8}):
        decision = _eval(TX, evidence=_evidence(assurance="amount", **options), network="mainnet")
        assert decision.review_reason == "witness_conflict"
        assert not decision.ledger_ops
    assert _eval(TX, evidence=_evidence(assurance="amount", witness_amount_atomic=100, subaddr_index=7),
                 network="mainnet").order_effect == "paid"


@pytest.mark.parametrize(("tx", "reason"), [
    (replace(TX, double_spend_seen=True), "double_spend"),
    (replace(TX, confirmations=0, unlock_time=1), "unlock_time"),
    (replace(TX, address="other-address"), "mismatch"),
])
def test_suspicious_transfers_go_to_review(tx, reason):
    decision = _eval(tx)
    assert decision.path == ("manual_review",)
    assert decision.review_reason == reason
    assert not decision.ledger_ops


def test_unhealthy_chain_defers_expiry_and_fork_defers_settlement():
    invoice = replace(INVOICE, expires_at=NOW - timedelta(seconds=1))
    assert _eval(invoice=invoice, health=NodeHealth("unknown", True, None, False)).path == ()
    assert _eval(invoice=invoice).path == ("expired",)
    decision = _eval(TX, evidence=_evidence(), health=NodeHealth("forked", True, "fork", True))
    assert decision.path == ("detected", "confirming")
    assert "node_degraded" in decision.flags_add
    assert not decision.ledger_ops


def test_late_payment_in_watch_window_does_not_release_stock_or_settle():
    invoice = replace(INVOICE, status="expired", expires_at=NOW - timedelta(minutes=10), expires_at_height=90)
    decision = _eval(TX, invoice=invoice, evidence=_evidence())
    assert decision.review_reason == "late"
    assert decision.path == ("manual_review",)
    assert [op.kind for op in decision.ledger_ops] == ["receipt"]
    assert not decision.release_reservation


def test_amount_conflict_and_reorg_keep_previously_counted_snapshot():
    initial = _eval(TX, evidence=_evidence()).tx_upserts
    invoice = replace(INVOICE, status="confirming", known_txs=initial, receipts_posted=frozenset({TX.tx_hash}))
    for tx in (replace(TX, amount_atomic=95), replace(TX, height=101), replace(TX, confirmations=9)):
        decision = _eval(tx, invoice=invoice)
        assert decision.review_reason == "regression"
        assert not decision.tx_upserts
        assert not decision.ledger_ops


def test_overpayment_and_later_topup_use_separate_idempotent_entries():
    higher = replace(TX, amount_atomic=120)
    decision = _eval(higher, evidence=_evidence())
    assert [op.kind for op in decision.ledger_ops] == ["receipt", "settle", "overpay"]
    invoice = replace(INVOICE, status="confirmed", known_txs=decision.tx_upserts,
                      receipts_posted=frozenset({TX.tx_hash}))
    topup = replace(TX, tx_hash="b" * 64, amount_atomic=15)
    proof = replace(_evidence(), txs={topup.tx_hash: replace(_evidence().txs[TX.tx_hash], tx_hash=topup.tx_hash)})
    extra = _eval(higher, topup, invoice=invoice, evidence=proof)
    assert [op.kind for op in extra.ledger_ops] == ["receipt", "extra"]
    assert extra.path == ()


def test_conflict_counts_even_after_the_primary_moves_the_tx_height():
    """Security review: a conflict recorded at height 100 must not vanish when the primary now
    reports the tx at another height."""
    moved = replace(TX, height=101)
    decision = _eval(moved, evidence=_evidence(verdict="conflict"))
    assert decision.review_reason == "witness_conflict"
    assert not decision.ledger_ops
