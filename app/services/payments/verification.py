"""Compute invoice transitions and ledger postings from normalized snapshots."""
from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from typing import Literal

from app.services.payments.chain.types import NodeHealth, WitnessEvidence
from app.services.payments.ledger import Account, LedgerOp
from app.services.payments.orchestrator import INVOICE_TRANSITIONS
from app.services.payments.policy import Policy
from app.services.payments.providers.base import ProviderInvoiceState, ProviderTx

OrderEffect = Literal["paid", "cancelled", "manual_review"]
_MEMPOOL_GRACE = timedelta(seconds=120)
_MAX_ATOMIC = (1 << 63) - 1


@dataclass(frozen=True)
class TxSnapshot(ProviderTx):
    first_seen_at: datetime | None = None


@dataclass(frozen=True)
class InvoiceSnapshot:
    id: int
    order_id: int
    status: str
    address: str
    amount_expected_atomic: int
    confirmations_required: int
    expires_at: datetime
    expires_at_height: int | None
    watch_until: datetime
    flags: frozenset[str]
    known_txs: tuple[TxSnapshot, ...]
    receipts_posted: frozenset[str]
    subaddr_index: int | None = None


@dataclass(frozen=True)
class Decision:
    path: tuple[str, ...] = ()
    review_reason: str | None = None
    flags_add: frozenset[str] = frozenset()
    tx_upserts: tuple[TxSnapshot, ...] = ()
    ledger_ops: tuple[LedgerOp, ...] = ()
    order_effect: OrderEffect | None = None
    release_reservation: bool = False
    alerts: tuple[str, ...] = ()
    amount_received_atomic: int = 0
    amount_confirmed_atomic: int = 0
    needs_witness: bool = False
    witness_tx_hashes: tuple[str, ...] = ()
    flags_remove: frozenset[str] = frozenset()


def _observation(tx: ProviderTx, first_seen: datetime) -> TxSnapshot:
    return TxSnapshot(**{field.name: getattr(tx, field.name) for field in fields(ProviderTx)},
                      first_seen_at=first_seen)


def _on_time(invoice: InvoiceSnapshot, tx: TxSnapshot) -> bool:
    if tx.first_seen_at is not None and tx.first_seen_at <= invoice.expires_at + _MEMPOOL_GRACE:
        return True
    if tx.height is not None and invoice.expires_at_height is not None:
        return tx.height <= invoice.expires_at_height
    return tx.block_timestamp is not None and tx.block_timestamp <= invoice.expires_at


def review(invoice: InvoiceSnapshot, reason: str) -> Decision:
    path = ("manual_review",) if (invoice.status, "manual_review") in INVOICE_TRANSITIONS else ()
    return Decision(
        path=path, review_reason=reason, alerts=(reason,),
        flags_add=frozenset({"witness_conflict"} if reason == "witness_conflict" else ()),
        order_effect="manual_review" if path else None,
        amount_received_atomic=sum(tx.amount_atomic for tx in invoice.known_txs),
        amount_confirmed_atomic=sum(tx.amount_atomic for tx in invoice.known_txs
                                    if tx.tx_hash in invoice.receipts_posted),
    )


def _posting(invoice: InvoiceSnapshot, kind: str, entries: tuple[tuple[Account, int], ...],
             tx_hash: str | None = None) -> LedgerOp:
    suffix = f":{tx_hash}" if tx_hash else ""
    return LedgerOp(f"{kind}:{invoice.id}{suffix}", kind, entries, invoice.id, invoice.order_id, tx_hash)


def _path(invoice: InvoiceSnapshot, *, received: int, confirmed: int, threshold: int,
          late: bool, forked: bool, may_expire: bool, now: datetime) -> tuple[str, ...]:
    status = invoice.status
    if status in {"expired", "cancelled"}:
        return ("manual_review",) if received and now <= invoice.watch_until else ()
    if late and (status, "manual_review") in INVOICE_TRANSITIONS:
        return ("manual_review",)
    if not received:
        return ("expired",) if status == "pending" and may_expire else ()
    path = []
    if status == "pending" or (status == "partially_paid" and received >= threshold):
        path.append("detected")
        status = "detected"
    if status == "detected":
        status = "confirming" if received >= threshold else "partially_paid"
        path.append(status)
    if status == "partially_paid" and may_expire:
        path.append("underpaid")
    elif status == "confirming" and confirmed >= threshold and not forked:
        path.append("confirmed")
    return tuple(path)


def evaluate(invoice: InvoiceSnapshot, state: ProviderInvoiceState | None, policy: Policy,
             evidence: WitnessEvidence | None, health: NodeHealth, now: datetime, *,
             network: str = "stagenet", trusted_primary: bool = False) -> Decision:
    """Assess one observation without I/O. Only a configured self-operated primary can waive proof."""
    may_expire = health.status == "healthy" and not health.intake_paused and now > invoice.expires_at
    if state is None:
        if may_expire and not invoice.known_txs and invoice.status == "pending":
            return Decision(path=("expired",), order_effect="cancelled", release_reservation=True)
        return Decision()
    if state.address != invoice.address:
        return review(invoice, "mismatch")
    if invoice.status in {"created", "failed"}:
        return Decision()
    # Do not process transfers after the agreed late-payment monitoring window.
    if invoice.status in {"expired", "cancelled"} and now > invoice.watch_until:
        return Decision()

    observations: dict[str, ProviderTx] = {}
    for tx in state.transactions:
        if tx.address != invoice.address:
            return review(invoice, "mismatch")
        if not 0 < tx.amount_atomic <= _MAX_ATOMIC:
            return review(invoice, "contract")
        if tx.tx_hash in observations and observations[tx.tx_hash] != tx:
            return review(invoice, "contract")
        observations[tx.tx_hash] = tx
    if any(tx.double_spend_seen for tx in observations.values()):
        return review(invoice, "double_spend")
    if any(tx.unlock_time for tx in observations.values()):
        return review(invoice, "unlock_time")
    known = {tx.tx_hash: tx for tx in invoice.known_txs}
    for tx_hash, previous in known.items():
        current = observations.get(tx_hash)
        if (current is None or current.amount_atomic != previous.amount_atomic
                or current.confirmations < previous.confirmations
                or (tx_hash in invoice.receipts_posted and current.height != previous.height)):
            return review(invoice, "regression")

    seen = {key: _observation(tx, (known[key].first_seen_at if key in known else None) or now)
            for key, tx in observations.items()}
    received = sum(tx.amount_atomic for tx in seen.values())
    if received > _MAX_ATOMIC:
        return review(invoice, "contract")
    fresh = evidence is not None and timedelta(0) <= now - evidence.checked_at <= policy.witness_max_age
    checks = evidence.txs if fresh and evidence is not None else {}
    forked = health.status == "forked"
    requires_proof = policy.witness_required or not trusted_primary
    ready: dict[str, int] = {}
    missing = []
    for key, tx in seen.items():
        proof = checks.get(key)
        # A conflict counts whatever height the primary reports now: a primary that moves the tx to
        # another height must not be able to make a recorded conflict disappear.
        if proof is not None and proof.verdict == "conflict":
            return review(invoice, "witness_conflict")
        if proof is not None and proof.primary_height != tx.height:
            proof = None
        if proof is not None and (
            proof.verdict == "agree" and proof.assurance == "amount" and (
                proof.witness_amount_atomic not in (None, tx.amount_atomic)
                or (invoice.subaddr_index is not None and proof.subaddr_index not in (None, invoice.subaddr_index))
            )
        ):
            return review(invoice, "witness_conflict")
        if not tx.amount_atomic or tx.locked or tx.confirmations < invoice.confirmations_required:
            continue
        if invoice.status == "confirmed" and key in invoice.receipts_posted:
            ready[key] = tx.amount_atomic
            continue
        if forked:
            continue
        if requires_proof:
            consistent = (proof is not None and proof.tx_hash == key and proof.verdict == "agree"
                          and proof.agreeing_nodes >= policy.witness_min_agree
                          and proof.witness_confirmations is not None
                          and proof.witness_confirmations >= invoice.confirmations_required)
            if network == "mainnet":
                consistent = (consistent and proof is not None and proof.assurance == "amount"
                              and proof.witness_amount_atomic == tx.amount_atomic
                              and invoice.subaddr_index is not None and proof.subaddr_index == invoice.subaddr_index)
            if not consistent:
                missing.append(key)
                continue
        ready[key] = tx.amount_atomic

    confirmed = sum(ready.values())
    flags = set()
    if missing:
        flags.add("witness_pending")
    if forked:
        flags.add("node_degraded")
    late = any(not _on_time(invoice, tx) for tx in seen.values())
    threshold = max(1, invoice.amount_expected_atomic - policy.underpay_tolerance_atomic)
    path = _path(invoice, received=received, confirmed=confirmed, threshold=threshold, late=late,
                 forked=forked, may_expire=may_expire, now=now)
    ops = []
    for key, amount in ready.items():
        if key in invoice.receipts_posted:
            continue
        ops.append(_posting(invoice, "receipt", (("customer_receipts", amount), ("suspense", -amount)), key))
        if invoice.status == "confirmed":
            ops.append(_posting(invoice, "extra", (("suspense", amount), ("refund_liability", -amount)), key))
            flags.add("overpaid")

    effect: OrderEffect | None = None
    review_reason = None
    if path and path[-1] == "confirmed":
        expected = invoice.amount_expected_atomic
        settle: tuple[tuple[Account, int], ...] = (("suspense", min(confirmed, expected)), ("revenue", -expected))
        if confirmed < expected:
            settle += (("write_off", expected - confirmed),)
        ops.append(_posting(invoice, "settle", settle))
        if confirmed > expected:
            extra = confirmed - expected
            ops.append(_posting(invoice, "overpay", (("suspense", extra), ("refund_liability", -extra))))
            flags.add("overpaid")
        effect = "paid"
    elif path and path[-1] in {"manual_review", "underpaid"}:
        effect = "manual_review"
        review_reason = "late" if path[-1] == "manual_review" else "underpaid"
        if review_reason == "late":
            flags.add("late")
    elif path == ("expired",):
        effect = "cancelled"
    return Decision(
        path=path, review_reason=review_reason, flags_add=frozenset(flags),
        tx_upserts=tuple(tx for key, tx in seen.items() if tx != known.get(key)), ledger_ops=tuple(ops),
        order_effect=effect, release_reservation=effect == "cancelled", alerts=(review_reason,) if review_reason else (),
        amount_received_atomic=received, amount_confirmed_atomic=confirmed, needs_witness=bool(missing),
        witness_tx_hashes=tuple(missing), flags_remove=(invoice.flags & {"witness_pending", "node_degraded"}) - flags,
    )
