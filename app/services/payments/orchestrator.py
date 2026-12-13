"""Invoice state changes. Lock the owning order before locking its invoice."""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from flask import current_app
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import OperationalError

from app.common import audit
from app.extensions import db
from app.jobs.core import create_job, now
from app.models import (
    INVOICE_OPEN,
    DeliveryLink,
    Job,
    LedgerJournal,
    Order,
    PaymentEvent,
    PaymentInvoice,
    PaymentTransaction,
    StockItem,
    User,
)
from app.services import notify, orders
from app.services.payments import (
    IllegalTransition,
    LimitExceeded,
    ProviderContractError,
    ProviderUnavailable,
    ledger,
    policy,
)

if TYPE_CHECKING:
    from app.services.payments.verification import Decision, InvoiceSnapshot

INVOICE_TRANSITIONS = frozenset({
    ("created", "pending"), ("created", "failed"),
    ("pending", "detected"), ("pending", "expired"), ("pending", "cancelled"),
    ("detected", "partially_paid"), ("detected", "confirming"),
    ("partially_paid", "detected"), ("partially_paid", "underpaid"),
    ("confirming", "confirmed"),
    ("expired", "manual_review"), ("cancelled", "manual_review"),
    ("pending", "manual_review"), ("detected", "manual_review"), ("partially_paid", "manual_review"),
    ("confirming", "manual_review"), ("underpaid", "manual_review"),
    ("underpaid", "confirmed"), ("manual_review", "confirmed"),
    ("underpaid", "cancelled"), ("manual_review", "cancelled"),
})
LockMode = Literal["wait", "nowait", "skip"]


def _cas_invoice(invoice_id: int, frm: str, to: str, **values: Any) -> bool:
    """Apply a legal edge and append its event in the caller's transaction."""
    if (frm, to) not in INVOICE_TRANSITIONS or "status" in values:
        raise IllegalTransition("invoice", frm, to)
    order_id = db.session.scalar(
        db.update(PaymentInvoice).where(PaymentInvoice.id == invoice_id, PaymentInvoice.status == frm)
        .values(status=to, **values).returning(PaymentInvoice.order_id)
    )
    if order_id is None:
        return False
    db.session.add(PaymentEvent(invoice_id=invoice_id, order_id=order_id, kind="invoice.transition",
                                from_status=frm, to_status=to))
    return True


def _lock_order(order_id: int, lock: LockMode) -> Order | None:
    return db.session.scalar(db.select(Order).where(Order.id == order_id)
                             .with_for_update(nowait=lock == "nowait", skip_locked=lock == "skip")
                             .execution_options(populate_existing=True))


def _lock_pair(invoice_id: int, lock: LockMode) -> tuple[Order, PaymentInvoice] | None:
    order_id = db.session.scalar(db.select(PaymentInvoice.order_id).where(PaymentInvoice.id == invoice_id))
    if order_id is None:
        return None
    order = _lock_order(order_id, lock)
    if order is None:
        return None
    invoice = db.session.get(PaymentInvoice, invoice_id, with_for_update=True, populate_existing=True)
    if invoice is None:
        return None
    return order, invoice


def _queue(type_: str, params: dict[str, int], key: str, deferred: list[Job]) -> None:
    job, created = create_job(type_, params, idempotency_key=key)
    if created:
        deferred.append(job)


def _fail_opening(invoice: PaymentInvoice, order: Order, deferred: list[Job]) -> None:
    if not _cas_invoice(invoice.id, "created", "failed"):
        raise IllegalTransition("invoice", invoice.status, "failed")
    orders.apply_invoice_outcome(order, invoice, "cancelled", deferred)
    orders.notify_customer(order, "invoice_failed", deferred)


def open_invoice(order_id: int, *, last_attempt: bool = False) -> int:
    """Open the reserved invoice on the isolated queue, with replay protection under the order lock."""
    from app.services.payments.providers import registry

    policy.ensure_enabled()
    deferred: list[Job] = []
    try:
        order = _lock_order(order_id, "wait")
        if order is None:
            raise ProviderContractError("order_missing")
        invoice = db.session.scalar(db.select(PaymentInvoice).where(
            PaymentInvoice.order_id == order_id,
        ).order_by(PaymentInvoice.id.desc()).limit(1).with_for_update())
        if invoice is None:
            raise ProviderContractError("invoice_missing")
        invoice_id = invoice.id
        if invoice.status != "created" or order.status != "awaiting_payment":
            db.session.rollback()
            return invoice_id
        timestamp = now()
        try:
            if timestamp >= invoice.expires_at:
                raise ProviderContractError("invoice_creation_expired")
            if policy.node_health(timestamp).intake_paused:
                raise ProviderUnavailable("intake_paused")
            incoming = registry.active(invoice.integration_id).create_invoice(
                amount_atomic=invoice.amount_expected_atomic, reference=order.public_ref,
            )
        except (ProviderUnavailable, ProviderContractError) as exc:
            invoice.last_provider_error = exc.code
            if last_attempt or isinstance(exc, ProviderContractError):
                _fail_opening(invoice, order, deferred)
            db.session.commit()
            notify.push_deferred(deferred)
            raise

        # Health is published by the independent probe. Without a trusted sample, use timestamps.
        height = policy.primary_height(timestamp)
        remaining = max(timedelta(0), invoice.expires_at - timestamp)
        blocks = -(-remaining // timedelta(seconds=120))
        if not _cas_invoice(invoice_id, "created", "pending", address=incoming.address,
                            external_id=incoming.external_id, last_provider_error="",
                            expires_at_height=height + blocks if height is not None else None):
            raise IllegalTransition("invoice", invoice.status, "pending")
        orders.notify_customer(order, "invoice_ready", deferred)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    notify.push_deferred(deferred)
    return invoice_id


def _snapshot(invoice: PaymentInvoice) -> InvoiceSnapshot:
    from app.services.payments.verification import InvoiceSnapshot, TxSnapshot

    known = db.session.scalars(db.select(PaymentTransaction).where(PaymentTransaction.invoice_id == invoice.id)).all()
    posted = db.session.scalars(db.select(LedgerJournal.tx_hash).where(
        LedgerJournal.invoice_id == invoice.id, LedgerJournal.kind == "receipt",
    )).all()
    if invoice.address is None:
        raise ProviderContractError("address_missing")
    return InvoiceSnapshot(
        invoice.id, invoice.order_id, invoice.status, invoice.address, invoice.amount_expected_atomic,
        invoice.confirmations_required, invoice.expires_at, invoice.expires_at_height, invoice.watch_until,
        frozenset(invoice.flags), tuple(
            TxSnapshot(row.tx_hash, row.address, row.amount_atomic, row.confirmations, row.height,
                       row.block_timestamp, row.unlock_time, row.locked, row.double_spend_seen, row.first_seen_at)
            for row in known
        ), frozenset(key for key in posted if key is not None),
    )


def _apply(invoice: PaymentInvoice, order: Order, decision: Decision, deferred: list[Job], timestamp: datetime) -> None:
    for tx in decision.tx_upserts:
        command = insert(PaymentTransaction).values(
            invoice_id=invoice.id, provider=invoice.provider, tx_hash=tx.tx_hash, address=tx.address,
            amount_atomic=tx.amount_atomic, confirmations=tx.confirmations, height=tx.height,
            block_timestamp=tx.block_timestamp, unlock_time=tx.unlock_time, locked=tx.locked,
            double_spend_seen=tx.double_spend_seen, first_seen_at=tx.first_seen_at or timestamp, last_seen_at=timestamp,
        )
        new = command.excluded
        updated = db.session.scalar(command.on_conflict_do_update(
            constraint="uq_payment_tx_provider_hash_address",
            set_={"confirmations": new.confirmations, "height": new.height, "block_timestamp": new.block_timestamp,
                  "locked": new.locked, "last_seen_at": new.last_seen_at},
            where=(PaymentTransaction.invoice_id == invoice.id)
            & (PaymentTransaction.amount_atomic == new.amount_atomic)
            & (PaymentTransaction.confirmations <= new.confirmations),
        ).returning(PaymentTransaction.id))
        if updated is None:
            raise ProviderContractError("transaction_conflict")
    for status in decision.path:
        if not _cas_invoice(invoice.id, invoice.status, status):
            raise IllegalTransition("invoice", invoice.status, status)
    for operation in decision.ledger_ops:
        ledger.post(operation)
    invoice.flags = sorted((set(invoice.flags) - decision.flags_remove) | decision.flags_add)
    invoice.amount_received_atomic = decision.amount_received_atomic
    invoice.amount_confirmed_atomic = decision.amount_confirmed_atomic
    if decision.review_reason is not None and decision.review_reason != invoice.review_reason:
        invoice.review_reason = decision.review_reason
        db.session.add(PaymentEvent(order_id=order.id, invoice_id=invoice.id, kind="invoice.anomaly",
                                    data={"reason": decision.review_reason}))
        notify.payment_anomaly(invoice, decision.review_reason, deferred=deferred)
    effect = decision.order_effect
    if decision.review_reason is not None and order.status == "paid" and effect is None:
        effect = "manual_review"
    orders.apply_invoice_outcome(order, invoice, effect, deferred)
    if decision.path and decision.path[-1] in {"partially_paid", "confirming"}:
        orders.notify_customer(order, "partial" if decision.path[-1] == "partially_paid" else "progress", deferred)


def refresh_invoice(invoice_id: int, *, lock: LockMode = "nowait") -> str:
    from app.jobs.core import HANDLERS
    from app.services.payments.chain.witness_store import latest_evidence
    from app.services.payments.providers import registry
    from app.services.payments.verification import evaluate, review

    policy.ensure_enabled()
    deferred: list[Job] = []
    try:
        pair = _lock_pair(invoice_id, lock)
        if pair is None:
            db.session.rollback()
            return "busy"
        order, invoice = pair
        timestamp = now()
        if invoice.external_id is None or (invoice.status not in INVOICE_OPEN and timestamp > invoice.watch_until):
            db.session.rollback()
            return "terminal"
        snapshot = _snapshot(invoice)
        pol = policy.load()
        health = policy.node_health(timestamp)
        try:
            state = registry.active(invoice.integration_id).get_invoice(invoice.external_id)
        except ProviderUnavailable as error:
            invoice.last_checked_at = timestamp
            invoice.last_provider_error = error.code
            db.session.commit()
            return "provider_error"
        except ProviderContractError as error:
            decision = review(snapshot, "contract")
            invoice.last_provider_error = error.code
        else:
            evidence = latest_evidence(invoice.id, cutoff=timestamp - pol.witness_max_age)
            if not policy.expiry_safe(timestamp, pol):
                health = replace(health, intake_paused=True)
            decision = evaluate(snapshot, state, pol, evidence, health, timestamp,
                                network=current_app.config["MONERO_NETWORK"])
            invoice.last_provider_error = ""
        _apply(invoice, order, decision, deferred, timestamp)
        if decision.needs_witness and "payments.witness_check" in HANDLERS:
            window = (timestamp - datetime(1970, 1, 1, tzinfo=UTC)) // pol.witness_retry
            _queue("payments.witness_check", {"invoice_id": invoice.id}, f"payments.witness:{invoice.id}:{window}",
                   deferred)
        invoice.last_checked_at = timestamp
        db.session.commit()
    except OperationalError as error:
        db.session.rollback()
        if getattr(error.orig, "pgcode", None) == "55P03":
            return "busy"
        raise
    except Exception:
        db.session.rollback()
        raise
    notify.push_deferred(deferred)
    return "changed" if decision.path or decision.tx_upserts or decision.ledger_ops else "unchanged"


def cancel_invoice(invoice_id: int) -> str:
    """Cancel only after a recent provider poll and a healthy independent view of the network."""
    from app.services.payments.providers import registry

    policy.ensure_enabled()
    deferred: list[Job] = []
    try:
        pair = _lock_pair(invoice_id, "wait")
        if pair is None:
            raise ProviderContractError("invoice_missing")
        order, invoice = pair
        if invoice.status == "cancelled":
            db.session.rollback()
            return "cancelled"
        if invoice.status != "pending" or not invoice.external_id or not policy.expiry_safe(now(), policy.load()):
            raise ProviderContractError("cancel_refused")
        snapshot = _snapshot(invoice)
        state = registry.active(invoice.integration_id).get_invoice(invoice.external_id)
        if snapshot.known_txs or state.transactions or state.address != invoice.address:
            raise ProviderContractError("cancel_refused")
        if not _cas_invoice(invoice.id, invoice.status, "cancelled"):
            raise IllegalTransition("invoice", invoice.status, "cancelled")
        orders.apply_invoice_outcome(order, invoice, "cancelled", deferred)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    notify.push_deferred(deferred)
    return "cancelled"


def reconcile(*, batch: int = 50) -> dict[str, int]:
    """Recover lost queue pushes and poll outstanding invoices, one transaction per invoice."""
    policy.ensure_enabled()
    timestamp = now()
    existing = db.session.execute(db.select(PaymentInvoice.id, PaymentInvoice.order_id, PaymentInvoice.status)
                                  .where(PaymentInvoice.status != "failed", PaymentInvoice.watch_until >= timestamp)
                                  .order_by(PaymentInvoice.last_checked_at.asc().nulls_first(), PaymentInvoice.id)
                                  .limit(batch)).all()
    db.session.rollback()
    counts: dict[str, int] = {}
    for invoice_id, order_id, status in existing:
        if status == "created":
            counts["opening"] = counts.get("opening", 0) + _recover_opening(order_id, timestamp)
            continue
        result = refresh_invoice(invoice_id, lock="skip")
        counts[result] = counts.get(result, 0) + 1
    counts["fulfillment"] = _recover_fulfillment(timestamp, batch)
    return counts


def _recover_opening(order_id: int, timestamp: datetime) -> int:
    return _recover_job("payments.open_invoice", "order_id", order_id, timestamp)


def _recover_job(job_type: str, key: str, entity_id: int, timestamp: datetime) -> int:
    previous = db.session.scalar(db.select(Job).where(
        Job.type == job_type, Job.params[key].as_integer() == entity_id,
    ).order_by(Job.id.desc()).limit(1))
    if previous is not None and previous.status == "running":
        return 0
    if previous is not None and previous.status == "queued":
        anchor = previous.started_at if previous.attempts else previous.queued_at
        threshold = timedelta(minutes=15 if previous.attempts else 5)
        if anchor is not None and timestamp - anchor >= threshold:
            notify.push_deferred([previous])
            return 1
        return 0
    if previous is not None and previous.status == "failed" and previous.attempts > 0:
        return 0
    deferred: list[Job] = []
    attempt = previous.id if previous is not None else 0
    _queue(job_type, {key: entity_id}, f"recover:{job_type}:{entity_id}:{attempt}", deferred)
    db.session.commit()
    notify.push_deferred(deferred)
    return len(deferred)


def _recover_fulfillment(timestamp: datetime, batch: int) -> int:
    ids = list(db.session.scalars(db.select(Order.id).where(Order.status == "paid").order_by(Order.id).limit(batch)))
    count = 0
    for order_id in ids:
        order = _lock_order(order_id, "skip")
        if order is None or order.status != "paid":
            db.session.rollback()
            continue
        job = db.session.get(Job, order.fulfill_job_id) if order.fulfill_job_id is not None else None
        if job is not None and job.status in {"queued", "running"}:
            db.session.rollback()
            count += _recover_job("order.fulfill", "order_id", order_id, timestamp)
            continue
        deferred: list[Job] = []
        if order.fulfill_attempts >= 5:
            orders._cas_order(order.id, "paid", "manual_review")
            notify.order_needs_review(order, "fulfillment_exhausted", deferred=deferred)
        else:
            if job is None or job.attempts:
                order.fulfill_attempts += 1
            job, created = create_job("order.fulfill", {"order_id": order.id},
                                      idempotency_key=f"recover:order.fulfill:{order.id}:{order.fulfill_job_id or 0}")
            order.fulfill_job_id = job.id
            if created:
                deferred.append(job)
        db.session.commit()
        notify.push_deferred(deferred)
        count += len(deferred)
    return count


# ── Panel actions (plan tasks 8.3-8.5). The web process never calls MoneroPay: anything that needs a
# fresh provider read is a job on the isolated `payments` queue. ─────────────────────────────────────
SETTLE_REASONS = ("operator_review", "witness_unavailable")
COMMENT_MIN, COMMENT_MAX = 10, 500
#: A fresh read showing one of these refuses a manual settlement outright (no single-admin override).
_SETTLE_BLOCKERS = frozenset({"mismatch", "contract", "double_spend", "unlock_time", "regression", "witness_conflict"})
_LAPSED = ("delivery_expired", "delivery_revoked")


def _minute_window() -> int:
    return (now() - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(minutes=1)


def _push_after_commit(jobs: list[Job]) -> None:
    db.session.commit()
    notify.push_deferred(jobs)


def comment_problem(comment: str) -> str | None:
    text = (comment or "").strip()
    if len(text) < COMMENT_MIN:
        return "too_short"
    if len(text) > COMMENT_MAX:
        return "too_long"
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in text):
        return "invalid_format"
    return None


def cancel_problem(order_status: str, invoice: PaymentInvoice) -> str | None:
    if invoice.status != "pending" or order_status != "awaiting_payment" or invoice.amount_received_atomic:
        return "payments_state_changed"
    known = db.session.scalar(db.select(PaymentTransaction.id).where(PaymentTransaction.invoice_id == invoice.id)
                              .limit(1))
    return "payments_state_changed" if known is not None else None


def request_cancel(invoice_id: int, *, actor: User) -> Job:
    """Queue `payments.cancel_invoice` for an invoice without payments (the worker re-checks with MoneroPay)."""
    policy.ensure_enabled()
    try:
        pair = _lock_pair(invoice_id, "wait")
        if pair is None:
            raise ProviderContractError("invoice_missing")
        order, invoice = pair
        problem = cancel_problem(order.status, invoice)
        if problem is not None:
            raise LimitExceeded(problem)
        job, created = create_job("payments.cancel_invoice", {"invoice_id": invoice_id}, owner_id=actor.id,
                                  idempotency_key=f"panel.cancel_invoice:{invoice_id}:{_minute_window()}")
        audit.record("payments.cancel_requested", "invoice", invoice_id, {"job_id": job.id}, actor=actor)
    except Exception:
        db.session.rollback()
        raise
    _push_after_commit([job] if created else [])
    return job


def _latest_invoice(order_id: int) -> PaymentInvoice | None:
    return db.session.scalar(db.select(PaymentInvoice).where(PaymentInvoice.order_id == order_id)
                             .order_by(PaymentInvoice.id.desc()).limit(1))


def fulfillment_problem(order: Order, invoice_status: str | None, job_status: str | None) -> str | None:
    if order.delivery_link_id is not None:
        return "payments_state_changed"
    if order.status == "paid":
        return "fulfillment_in_progress" if job_status in ("queued", "running") else None
    if order.status == "manual_review" and invoice_status == "confirmed":
        return None  # settled money, delivery failed (inactive product, no stock): try again
    return "payments_state_changed"


def retry_fulfillment(order_id: int, *, actor: User) -> Job:
    """Queue one more `order.fulfill` attempt; a second click while it is queued is refused."""
    try:
        order = _lock_order(order_id, "wait")
        if order is None:
            raise ProviderContractError("order_missing")
        invoice = _latest_invoice(order_id)
        job = db.session.get(Job, order.fulfill_job_id) if order.fulfill_job_id is not None else None
        problem = fulfillment_problem(order, invoice.status if invoice else None, job.status if job else None)
        if problem is not None:
            raise LimitExceeded(problem)
        if order.status == "manual_review" and not orders._cas_order(order.id, "manual_review", "paid"):
            raise IllegalTransition("order", order.status, "paid")
        order.fulfill_attempts += 1
        job, created = create_job("order.fulfill", {"order_id": order.id}, owner_id=actor.id,
                                  idempotency_key=f"order.fulfill:{order.id}:{order.fulfill_attempts}")
        order.fulfill_job_id = job.id
        audit.record("payments.fulfillment_retried", "order", order.id, {"job_id": job.id}, actor=actor)
    except Exception:
        db.session.rollback()
        raise
    _push_after_commit([job] if created else [])
    return job


def reissue_problem(order: Order, link_status: str | None) -> str | None:
    if order.status != "fulfilled" or not set(order.flags or ()) & set(_LAPSED) or link_status not in ("expired", "revoked"):
        return "payments_state_changed"
    return None


def reissue_link(order_id: int, *, actor: User) -> tuple[DeliveryLink, str]:
    """New link on the same stock item for a delivered order whose link expired or was revoked unclaimed.

    01 §3.5 places this in `orders.reissue_link`; it lives here while that file has another owner.
    The raw token goes back to the panel view only (shown once, like `create_link`), never to a job,
    the audit log or a payment event.
    """
    from app.services import delivery

    deferred: list[Job] = []
    try:
        order = _lock_order(order_id, "wait")
        if order is None:
            raise ProviderContractError("order_missing")
        old = db.session.get(DeliveryLink, order.delivery_link_id, with_for_update=True) \
            if order.delivery_link_id is not None else None
        problem = reissue_problem(order, old.status if old is not None else None)
        if problem is not None or old is None:
            raise LimitExceeded(problem or "payments_state_changed")
        item_id = db.session.scalar(db.select(StockItem.id).where(
            StockItem.reserved_link_id == old.id, StockItem.status == "reserved").with_for_update())
        product = order.product
        if item_id is None and product.kind != "action_only":
            raise LimitExceeded("reservation_lost")  # never hand out a second item for one payment
        link, token = delivery._build_link(
            product, deferred=deferred, stock_item_id=item_id,
            reissue_from_link_id=old.id if item_id is not None else None,
            ttl_h=policy.load().order_link_ttl_h, actor_label=f"order:{order.public_ref}")
        db.session.execute(db.update(Order).where(Order.id == order.id).values(
            delivery_link_id=link.id, version=Order.version + 1,
            flags=[flag for flag in order.flags if flag not in _LAPSED]))
        details = {"link_id": link.id, "previous_link_id": old.id}
        db.session.add(PaymentEvent(order_id=order.id, kind="order.link_reissued", data=details,
                                    actor_id=actor.id, actor_label=actor.email))
        audit.record("order.link_reissued", "order", order.id, details, actor=actor)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    notify.push_deferred(deferred)
    return link, token


def _confirmed_amount(invoice: PaymentInvoice) -> int:
    """Confirmed, unlocked amount the last poll stored (a pre-check; the worker decides on a fresh read)."""
    total = db.session.scalar(db.select(func.coalesce(func.sum(PaymentTransaction.amount_atomic), 0)).where(
        PaymentTransaction.invoice_id == invoice.id, PaymentTransaction.locked.is_(False),
        PaymentTransaction.double_spend_seen.is_(False), PaymentTransaction.unlock_time == 0,
        PaymentTransaction.confirmations >= invoice.confirmations_required))
    return int(total or 0)


def _settle_state_problem(order: Order, invoice: PaymentInvoice, reason: Any) -> str | None:
    if reason not in SETTLE_REASONS:
        return "invalid_choice"
    if invoice.status in ("underpaid", "manual_review"):
        return None if order.status == "manual_review" else "payments_state_changed"
    if (invoice.status == "confirming" and reason == "witness_unavailable" and "witness_pending" in invoice.flags
            and order.status == "awaiting_payment"):
        return None
    return "payments_state_changed"


def settlement_problem(order: Order, invoice: PaymentInvoice, reason: str) -> str | None:
    """Why the panel refuses a settle request up front (before step-up), or None."""
    problem = _settle_state_problem(order, invoice, reason)
    if problem is not None:
        return problem
    counted = _confirmed_amount(invoice) if reason == "witness_unavailable" else ledger.suspense_credit(invoice.id)
    # D-18 / K-8: full amount only. A short amount would need a second person, which the MVP does not have.
    return "second_person_required" if counted < invoice.amount_expected_atomic else None


def request_settlement(invoice_id: int, *, actor: User, comment: str, reason: str) -> Job:
    """Record the admin's decision and queue `payments.settle_manually` (after step-up, in the panel)."""
    problem = comment_problem(comment)
    if problem is not None:
        raise ValueError(problem)
    policy.ensure_enabled()
    try:
        pair = _lock_pair(invoice_id, "wait")
        if pair is None:
            raise ProviderContractError("invoice_missing")
        order, invoice = pair
        problem = settlement_problem(order, invoice, reason)
        if problem is not None:
            raise LimitExceeded(problem)
        event = PaymentEvent(order_id=order.id, invoice_id=invoice.id, kind="invoice.settle_requested",
                             data={"reason": reason, "comment": comment.strip()}, actor_id=actor.id,
                             actor_label=actor.email)
        db.session.add(event)
        db.session.flush()
        job, created = create_job("payments.settle_manually", {"invoice_id": invoice.id, "request_id": event.id},
                                  owner_id=actor.id, idempotency_key=f"payments.settle:{invoice.id}:{event.id}")
        audit.record("payments.settle_requested", "invoice", invoice.id,
                     {"reason": reason, "request_id": event.id, "job_id": job.id}, actor=actor)
    except Exception:
        db.session.rollback()
        raise
    _push_after_commit([job] if created else [])
    return job


def _refuse_settlement(invoice_id: int, order_id: int, request_id: int, code: str) -> LimitExceeded:
    """Undo the attempt, keep a trace of the refusal, and build the error to raise."""
    db.session.rollback()
    db.session.add(PaymentEvent(order_id=order_id, invoice_id=invoice_id, kind="invoice.settle_refused",
                                data={"code": code, "request_id": request_id}))
    notify.emit("payment_settlement", invoice_id, "Manual settlement refused",
                f"Invoice #{invoice_id}: manual settlement refused ({code}).", "warning")
    db.session.commit()
    return LimitExceeded(code)


def settle_manually(invoice_id: int, request_id: int) -> dict[str, str]:
    """Body of `payments.settle_manually` (payments queue): settle a reviewed invoice for its full amount.

    Under the order and invoice locks: a fresh `get_invoice` and `evaluate`; anomalies in that read
    refuse. The counted amount is what the suspense account holds (witnessed receipts), plus, only for
    the D-13 escape hatch `witness_unavailable`, the confirmed transfers the witness never vouched
    for (posted now as receipts by the admin). Short of the invoice total -> `second_person_required`.
    Idempotent per request (`manual:{invoice}:{request}`). Refusals raise LimitExceeded after recording.
    """
    from app.common.auth import permissions_for
    from app.services.payments.chain.witness_store import latest_evidence
    from app.services.payments.providers import registry
    from app.services.payments.verification import evaluate

    policy.ensure_enabled()
    deferred: list[Job] = []
    try:
        pair = _lock_pair(invoice_id, "wait")
        if pair is None:
            raise ProviderContractError("invoice_missing")
        order, invoice = pair
        request = db.session.get(PaymentEvent, request_id)
        if (request is None or request.invoice_id != invoice.id or request.kind != "invoice.settle_requested"
                or request.actor_id is None):
            raise ProviderContractError("settle_request_invalid")
        key = f"manual:{invoice.id}:{request.id}"
        if db.session.scalar(db.select(LedgerJournal.id).where(LedgerJournal.idem_key == key)) is not None:
            db.session.rollback()
            return {"status": "settled"}
        actor = db.session.get(User, request.actor_id)
        reason = (request.data or {}).get("reason")
        if actor is None or not actor.is_active or "payments.settle" not in permissions_for(actor):
            raise _refuse_settlement(invoice.id, order.id, request.id, "settle_actor_revoked")
        problem = _settle_state_problem(order, invoice, reason)
        if problem is not None or invoice.external_id is None:
            raise _refuse_settlement(invoice.id, order.id, request.id, problem or "payments_state_changed")

        state = registry.active(invoice.integration_id).get_invoice(invoice.external_id)
        timestamp = now()
        pol = policy.load()
        snapshot = _snapshot(invoice)
        evidence = latest_evidence(invoice.id, cutoff=timestamp - pol.witness_max_age)
        decision = evaluate(snapshot, state, pol, evidence, policy.node_health(timestamp), timestamp,
                            network=current_app.config["MONERO_NETWORK"])
        if decision.review_reason in _SETTLE_BLOCKERS:
            raise _refuse_settlement(invoice.id, order.id, request.id, str(decision.review_reason))
        if decision.path and decision.path[-1] == "confirmed":
            # The witness answered meanwhile: the ordinary automatic settlement applies.
            _apply(invoice, order, decision, deferred, timestamp)
            db.session.add(PaymentEvent(order_id=order.id, invoice_id=invoice.id, kind="invoice.settle_superseded",
                                        data={"request_id": request.id}))
            invoice.last_checked_at = timestamp
            db.session.commit()
            notify.push_deferred(deferred)
            return {"status": "settled_automatically"}

        new_receipts = sum(sum(amount for _, amount in op.entries if amount > 0)
                           for op in decision.ledger_ops if op.kind == "receipt")
        posted = set(snapshot.receipts_posted) | {op.tx_hash for op in decision.ledger_ops if op.kind == "receipt"}
        unwitnessed = [tx for tx in state.transactions
                       if reason == "witness_unavailable" and tx.tx_hash not in posted and tx.amount_atomic > 0
                       and not tx.locked and tx.confirmations >= invoice.confirmations_required]
        counted = ledger.suspense_credit(invoice.id) + new_receipts + sum(tx.amount_atomic for tx in unwitnessed)
        expected = invoice.amount_expected_atomic
        if counted < expected:
            raise _refuse_settlement(invoice.id, order.id, request.id, "second_person_required")

        _apply(invoice, order, decision, deferred, timestamp)
        for tx in unwitnessed:
            ledger.post(ledger.LedgerOp(f"receipt:{invoice.id}:{tx.tx_hash}", "receipt",
                                        (("customer_receipts", tx.amount_atomic), ("suspense", -tx.amount_atomic)),
                                        invoice.id, order.id, tx.tx_hash), created_by=actor.id)
        ledger.post(ledger.LedgerOp(key, "manual_settlement", (("suspense", expected), ("revenue", -expected)),
                                    invoice.id, order.id, memo=str(reason)), created_by=actor.id)
        flags = set(invoice.flags) - {"witness_pending"}
        if counted > expected:
            extra = counted - expected
            ledger.post(ledger.LedgerOp(f"overpay:{invoice.id}", "overpay",
                                        (("suspense", extra), ("refund_liability", -extra)), invoice.id, order.id),
                        created_by=actor.id)
            flags.add("overpaid")
        if not _cas_invoice(invoice.id, invoice.status, "confirmed"):
            raise IllegalTransition("invoice", invoice.status, "confirmed")
        invoice.flags = sorted(flags)
        invoice.amount_confirmed_atomic = ledger.balance("customer_receipts", invoice_id=invoice.id)
        invoice.last_checked_at = timestamp
        db.session.add(PaymentEvent(order_id=order.id, invoice_id=invoice.id, kind="invoice.settled_manually",
                                    data={"reason": reason, "request_id": request.id}, actor_id=actor.id,
                                    actor_label=actor.email))
        orders.apply_invoice_outcome(order, invoice, "paid", deferred)
        audit.record("payments.settled_manually", "invoice", invoice.id,
                     {"invoice_id": invoice.id, "reason": reason, "request_id": request.id}, actor=actor)
        notify.emit("payment_settlement", invoice.id, "Invoice settled manually",
                    f"Invoice #{invoice.id} was settled by an administrator ({reason}).", "critical",
                    deferred=deferred)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    notify.push_deferred(deferred)
    return {"status": "settled"}


def reject_problem(order: Order, invoice: PaymentInvoice) -> str | None:
    if invoice.status not in ("underpaid", "manual_review") or order.status in ("paid", "fulfilled"):
        return "payments_state_changed"
    return None


def reject_review(invoice_id: int, *, actor: User, comment: str) -> None:
    """Reject a reviewed invoice (after step-up): held funds move suspense -> refund_liability (D-13),
    invoice and order are cancelled and the reservation is released. No provider call is needed."""
    problem = comment_problem(comment)
    if problem is not None:
        raise ValueError(problem)
    deferred: list[Job] = []
    try:
        pair = _lock_pair(invoice_id, "wait")
        if pair is None:
            raise ProviderContractError("invoice_missing")
        order, invoice = pair
        problem = reject_problem(order, invoice)
        if problem is not None:
            raise LimitExceeded(problem)
        event = PaymentEvent(order_id=order.id, invoice_id=invoice.id, kind="invoice.review_rejected",
                             data={"comment": comment.strip()}, actor_id=actor.id, actor_label=actor.email)
        db.session.add(event)
        db.session.flush()
        held = ledger.suspense_credit(invoice.id)
        if held > 0:
            # One key per rejection: a late transfer can reopen a cancelled invoice for a second review.
            ledger.post(ledger.LedgerOp(f"reject:{invoice.id}:{event.id}", "reject",
                                        (("suspense", held), ("refund_liability", -held)), invoice.id, order.id),
                        created_by=actor.id)
        if not _cas_invoice(invoice.id, invoice.status, "cancelled"):
            raise IllegalTransition("invoice", invoice.status, "cancelled")
        orders.apply_invoice_outcome(order, invoice, "cancelled", deferred)
        audit.record("payments.review_rejected", "invoice", invoice.id,
                     {"invoice_id": invoice.id, "moved_atomic": held}, actor=actor)
        notify.emit("payment_settlement", invoice.id, "Invoice rejected after review",
                    f"Invoice #{invoice.id} was rejected; held funds await a refund.", "warning", deferred=deferred)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    notify.push_deferred(deferred)


def request_provider_test(*, actor: User) -> Job:
    """Queue the MoneroPay health check on the payments worker (web has no route to MoneroPay)."""
    window = (now() - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(seconds=30)
    try:
        job, created = create_job("payments.provider_test", {}, owner_id=actor.id,
                                  idempotency_key=f"payments.provider_test:{window}")
        audit.record("payments.provider_test_requested", "integration", "", {"job_id": job.id}, actor=actor)
    except Exception:
        db.session.rollback()
        raise
    _push_after_commit([job] if created else [])
    return job


def provider_test() -> dict[str, Any]:
    """Body of `payments.provider_test`: MoneroPay `/health`, recorded on the active integration."""
    from app.services.payments.providers import registry

    integration = registry.select_integration()
    try:
        healthy = registry.active(integration.id).check_health().healthy
        code = "ok" if healthy else "provider_unhealthy"
    except (ProviderUnavailable, ProviderContractError) as error:
        healthy, code = False, error.code
    integration.last_tested_at = now()
    integration.last_test_ok = healthy
    integration.last_test_message = code
    audit.record("integration.tested", "integration", integration.id, {"ok": healthy}, actor_label="system")
    db.session.commit()
    return {"healthy": healthy, "code": code}
