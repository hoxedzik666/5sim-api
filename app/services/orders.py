"""Order state changes. Acquire the order row lock before any associated invoice row lock."""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Any, Literal, cast

from flask import current_app
from sqlalchemy import exists, func, text
from sqlalchemy.exc import IntegrityError

from app.common import audit, crypto
from app.common.errors import ApiError
from app.extensions import db
from app.jobs.core import HANDLERS, PermanentJobError, create_job, now
from app.models import (
    INVOICE_OPEN,
    BotCustomer,
    Job,
    Order,
    PaymentEvent,
    PaymentInvoice,
    PaymentRefund,
    Product,
    StockItem,
)
from app.services import delivery, notify
from app.services.payments import IllegalTransition, LimitExceeded, ledger, refunds
from app.services.payments import policy as payment_policy

ORDER_TRANSITIONS = frozenset({
    ("awaiting_payment", "paid"), ("awaiting_payment", "cancelled"), ("awaiting_payment", "manual_review"),
    ("cancelled", "manual_review"), ("manual_review", "paid"), ("manual_review", "cancelled"),
    ("paid", "fulfilled"), ("paid", "manual_review"),
})
_INTAKE_LOCK = 5_317_014
_REF_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


@dataclass(frozen=True)
class PlacedOrder:
    order_id: int
    public_ref: str
    access_token: str | None


def _cas_order(order_id: int, frm: str, to: str, **values: Any) -> bool:
    """Apply a legal edge and increment the order version in the caller's transaction."""
    if (frm, to) not in ORDER_TRANSITIONS or {"status", "version"}.intersection(values):
        raise IllegalTransition("order", frm, to)
    updated = db.session.scalar(
        db.update(Order).where(Order.id == order_id, Order.status == frm)
        .values(status=to, version=Order.version + 1, **values).returning(Order.id)
    )
    if updated is None:
        return False
    db.session.add(PaymentEvent(order_id=order_id, kind="order.transition", from_status=frm, to_status=to))
    return True


def _insert_order(**values: Any) -> Order:
    for _ in range(4):
        order = Order(public_ref="HB-" + "".join(secrets.choice(_REF_ALPHABET) for _ in range(8)), **values)
        try:
            with db.session.begin_nested():
                db.session.add(order)
            return order
        except IntegrityError as exc:
            if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != "orders_public_ref_key":
                raise
    raise LimitExceeded("reference_unavailable")


def find_by_ref(public_ref: str) -> Order | None:
    """Look up a display reference. The caller must enforce ownership before disclosure."""
    return db.session.scalar(db.select(Order).where(Order.public_ref == public_ref))


RefundAddressState = Literal["open", "locked", "not_needed"]
#: A refund request in one of these states holds its own copy of the address (01 D-6): no more changes.
REFUND_REQUEST_LOCKING = ("requested", "approved", "sent")
_CUSTOMER_ADDRESS_SOURCES = frozenset({"customer_bot", "customer_web"})


def _refund_request_exists(order_id: int) -> Any:
    return exists().where(PaymentRefund.order_id == order_id, PaymentRefund.status.in_(REFUND_REQUEST_LOCKING))


def refund_address_state(order: Order) -> RefundAddressState:
    """May the customer give (or change) a refund address for this order?

    `locked`: a refund request exists. `open`: money is owed (`refund_liability`), or funds wait in
    `suspense` for an admin decision on an order that no longer collects payment (underpaid or late
    payment under manual review, 01 D-13; R-15). Otherwise `not_needed`. Read-only, no float.
    """
    if db.session.scalar(db.select(_refund_request_exists(order.id))):
        return "locked"
    if ledger.refund_liability_credit(order.id) > 0:
        return "open"
    if order.status != "awaiting_payment" and -ledger.balance("suspense", order_id=order.id) > 0:
        return "open"
    return "not_needed"


def is_invoice_address(address: str) -> bool:
    """True for any of our own invoice addresses (a refund there would credit an invoice, not the customer)."""
    return bool(db.session.scalar(db.select(exists().where(PaymentInvoice.address == address))))


def _same_address(ciphertext: str, address: str) -> bool:
    if not ciphertext:
        return False
    try:
        return crypto.decrypt(ciphertext) == address
    except crypto.InvalidToken:
        return False


def store_refund_address(order_id: int, address: str, *, source: str) -> None:
    """The customer gives a refund address; it is stored Fernet-encrypted on the order. Own commit.

    No refund request is created: an operator files it later (two-person rule, 01 D-6). Refused with
    ApiError `invalid_refund_address`, `order_not_found`, `refund_own_address`, `refund_locked` (a refund
    request exists) or `refund_not_needed` (nothing owed and nothing in suspense). Saving the address
    already stored is a no-op. The address never goes into an error, the audit log or a payment event.
    """
    if source not in _CUSTOMER_ADDRESS_SOURCES:
        raise ValueError("Invalid refund address source")
    network = cast(refunds.Network, current_app.config["MONERO_NETWORK"])
    try:
        address = refunds.validate_address(address, network=network)
    except refunds.AddressError:
        raise ApiError("invalid_refund_address", "This is not a valid refund address", 422) from None
    try:
        order = db.session.get(Order, order_id, with_for_update=True, populate_existing=True)
        if order is None:
            raise ApiError("order_not_found", "Order not found", 404)
        if is_invoice_address(address):
            raise ApiError("refund_own_address", "A refund cannot go to an invoice address", 422)
        state = refund_address_state(order)
        if state == "locked":
            raise ApiError("refund_locked", "A refund request already exists for this order", 409)
        if state == "not_needed":
            raise ApiError("refund_not_needed", "Nothing is owed for this order", 409)
        if order.refund_address_source == source and _same_address(order.refund_address_enc, address):
            db.session.rollback()
            return
        # Compare-and-set: a refund request filed meanwhile (it also locks the order row) wins.
        updated = db.session.scalar(
            db.update(Order).where(Order.id == order.id, ~_refund_request_exists(order.id))
            .values(refund_address_enc=crypto.encrypt(address), refund_address_source=source)
            .returning(Order.id)
        )
        if updated is None:
            raise ApiError("refund_locked", "A refund request already exists for this order", 409)
        db.session.add(PaymentEvent(order_id=order.id, kind="order.refund_address_set", data={"source": source},
                                    actor_label=source))
        audit.record("order.refund_address_set", "order", order.id, {"order_id": order.id, "source": source},
                     actor_label=source)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


def place(product_id: int, *, channel: str, bot_customer_id: int | None = None,
          external_ref: str | None = None, actor_label: str) -> PlacedOrder:
    """Create the order, invoice, reservation and outbox row atomically."""
    from app.services.payments.providers.registry import select_integration

    payment_policy.ensure_enabled()
    if channel not in {"telegram", "web", "api", "xmrbazaar"} or (channel == "telegram") != (bot_customer_id is not None):
        raise ValueError("Invalid order channel or customer")
    if external_ref is not None and (not external_ref.strip() or len(external_ref) > 100):
        raise ValueError("Invalid external reference")
    deferred: list[Job] = []
    try:
        # A product lock alone cannot enforce the installation-wide invoice cap.
        db.session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _INTAKE_LOCK})
        if external_ref is not None:
            existing = db.session.scalar(db.select(Order).where(Order.channel == channel,
                                                                Order.external_ref == external_ref))
            if existing is not None:
                if existing.bot_customer_id != bot_customer_id or existing.product_id != product_id:
                    raise ApiError("order_reference_conflict", "This reference belongs to another order", 409)
                result = PlacedOrder(existing.id, existing.public_ref, None)
                db.session.rollback()
                return result
        timestamp = now()
        policy = payment_policy.load()
        if payment_policy.node_health(timestamp).intake_paused:
            raise LimitExceeded("intake_paused")
        if bot_customer_id is not None:
            customer = db.session.get(BotCustomer, bot_customer_id, with_for_update=True)
            if customer is None or customer.blocked:
                raise LimitExceeded("blocked")
        product = db.session.scalar(db.select(Product).where(Product.id == product_id).with_for_update(read=True))
        if product is None:
            raise ApiError("product_not_found", "Product not found", 404)
        reason = payment_policy.sellable(product, policy, channel=channel)
        if reason is not None or product.kind not in {"secret_bundle", "action_only"}:
            raise ApiError(reason or "kind_not_sellable", "This product is unavailable for payment", 409)
        assert product.price_usd is not None
        opened = db.select(func.count()).select_from(PaymentInvoice).where(PaymentInvoice.status.in_(INVOICE_OPEN))
        if (db.session.scalar(opened) or 0) >= policy.max_open_invoices:
            raise LimitExceeded("global_open_invoices")
        if bot_customer_id is not None and (db.session.scalar(opened.join(Order).where(
            Order.bot_customer_id == bot_customer_id,
        )) or 0) >= policy.max_open_invoices_per_customer:
            raise LimitExceeded("customer_open_invoices")
        rate = payment_policy.current_rate(policy, timestamp)
        amount = payment_policy.quote_atomic(product.price_usd, rate.rate_usd)
        integration = select_integration()

        item = None
        if product.kind == "secret_bundle":
            available = db.select(StockItem).where(StockItem.product_id == product_id, StockItem.status == "available")
            if product.bundle_mode == "pool":
                reserved = db.session.scalar(db.select(func.count()).select_from(StockItem).where(
                    StockItem.product_id == product_id, StockItem.reserved_order_id.is_not(None))) or 0
                available_count = db.session.scalar(db.select(func.count()).select_from(available.subquery())) or 0
                limit = max(1, (available_count + reserved) * policy.max_reserved_pct_per_product // 100)
                if reserved >= limit:
                    raise LimitExceeded("product_reservation_limit")
                item = db.session.scalar(available.order_by(StockItem.id).limit(1).with_for_update(skip_locked=True))
                if item is None:
                    raise ApiError("out_of_stock", "This product is out of stock", 409)
            elif db.session.scalar(available.with_only_columns(StockItem.id).limit(1)) is None:
                raise ApiError("out_of_stock", "This product is out of stock", 409)

        token = secrets.token_urlsafe(delivery.TOKEN_BYTES) if channel == "web" else None
        order = _insert_order(channel=channel, bot_customer_id=bot_customer_id, product_id=product_id,
                              price_usd=product.price_usd, external_ref=external_ref,
                              access_token_hash=delivery.hash_token(token) if token is not None else None)
        expiry = timestamp + policy.invoice_ttl
        invoice = PaymentInvoice(order_id=order.id, provider=integration.provider, integration_id=integration.id,
                                 amount_expected_atomic=amount, price_usd=product.price_usd, rate_usd=rate.rate_usd,
                                 rate_fetched_at=rate.fetched_at, confirmations_required=policy.confirmations_required,
                                 expires_at=expiry, watch_until=expiry + policy.late_watch)
        db.session.add(invoice)
        if item is not None:
            item.status = "reserved"
            item.reserved_order_id = order.id
        db.session.flush()
        if item is not None and not delivery.stock_counts(product_id)["available"]:
            notify.stock_empty(product, deferred=deferred)
        db.session.add_all([
            PaymentEvent(order_id=order.id, kind="order.created", to_status="awaiting_payment", actor_label=actor_label),
            PaymentEvent(order_id=order.id, invoice_id=invoice.id, kind="invoice.created", to_status="created"),
        ])
        audit.record("order.created", "order", order.id, {"channel": channel, "product_id": product_id},
                     actor_label=actor_label)
        job, created = create_job("payments.open_invoice", {"order_id": order.id},
                                  idempotency_key=f"payments.open_invoice:{order.id}")
        if created:
            deferred.append(job)
        result = PlacedOrder(order.id, order.public_ref, token)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    notify.push_deferred(deferred)
    return result


def release_reservation(order_id: int) -> int:
    product_id = db.session.scalar(db.update(StockItem).where(
        StockItem.reserved_order_id == order_id, StockItem.status == "reserved",
    ).values(status="available", reserved_order_id=None).returning(StockItem.product_id))
    if product_id is None:
        return 0
    product = db.session.get(Product, product_id)
    if product is not None:
        notify.stock_refilled(product)
    return 1


def notify_customer(order: Order, event: str, deferred: list[Job]) -> None:
    if order.channel != "telegram" or "bot.notify" not in HANDLERS:
        return
    job, created = create_job("bot.notify", {"order_id": order.id, "event": event},
                              idempotency_key=f"bot.notify:{order.id}:{event}:{order.version}")
    if created:
        deferred.append(job)


def apply_invoice_outcome(order: Order, invoice: PaymentInvoice, effect: str | None, deferred: list[Job]) -> None:
    if effect is None or (order.status, effect) not in ORDER_TRANSITIONS:
        return
    values = {"paid_at": now()} if effect == "paid" else {"cancelled_at": now()} if effect == "cancelled" else {}
    if not _cas_order(order.id, order.status, effect, **values):
        raise IllegalTransition("order", order.status, effect)
    if effect == "paid":
        job, created = create_job("order.fulfill", {"order_id": order.id},
                                  idempotency_key=f"order.fulfill:{order.id}:{order.fulfill_attempts}")
        order.fulfill_job_id = job.id
        if created:
            deferred.append(job)
    elif effect == "cancelled":
        release_reservation(order.id)
    audit.record("order.status_changed", "order", order.id, {"status": effect, "invoice_id": invoice.id})
    notify_customer(order, "invoice_expired" if effect == "cancelled" else effect, deferred)


def fulfill(order_id: int) -> dict[str, Any]:
    deferred: list[Job] = []
    order = db.session.get(Order, order_id, with_for_update=True, populate_existing=True)
    if order is None:
        raise PermanentJobError("order_not_found")
    if order.delivery_link_id is not None:
        return {"status": "already_fulfilled"}
    if order.status != "paid":
        return {"status": "skipped", "order_status": order.status}
    item_id = db.session.scalar(db.select(StockItem.id).where(StockItem.reserved_order_id == order.id)
                                .with_for_update())
    policy = payment_policy.load()
    try:
        with db.session.begin_nested():
            product = order.product
            if not product.is_active or product.kind not in {"secret_bundle", "action_only"}:
                raise ApiError("product_inactive", "This product is unavailable for delivery", 409)
            link, _ = delivery._build_link(product, stock_item_id=item_id, order_id=order.id,
                                           ttl_h=policy.order_link_ttl_h, deferred=deferred,
                                           actor_label=f"order:{order.public_ref}")
    except ApiError as exc:
        if exc.code not in {"product_inactive", "out_of_stock", "reservation_lost"}:
            raise
        deferred.clear()
        _cas_order(order.id, "paid", "manual_review")
        notify.emit("order", order.id, "Order needs review", exc.code, "critical", deferred=deferred)
        notify_customer(order, "manual_review", deferred)
        db.session.commit()
        notify.push_deferred(deferred)
        raise PermanentJobError(exc.code) from None
    if not _cas_order(order.id, "paid", "fulfilled", delivery_link_id=link.id, fulfilled_at=now()):
        raise IllegalTransition("order", "paid", "fulfilled")
    audit.record("order.fulfilled", "order", order.id, {"link_id": link.id})
    notify_customer(order, "fulfilled", deferred)
    result = {"status": "fulfilled", "link_id": link.id}
    db.session.commit()
    notify.push_deferred(deferred)
    return result
