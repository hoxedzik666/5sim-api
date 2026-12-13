"""Hub notifications: one place where something that happened becomes an alert, and maybe a message.

Two layers, deliberately separate:

* the **feed** (`alerts`) always gets the event, so the panel can show it and the owner can
  acknowledge or resolve it;
* a **channel** (`notification_channels`) gets a message only when the event is at least as severe
  as that channel's `min_severity`, which defaults to `warning`. So routine `info` events stay in
  the panel and do not wake anyone up.

Every title and message here is built from **metadata only** — a product name, a link id, a job
type, a count. A delivery token, a stock payload, a bot token or a decrypted `secret_refs` value
must never reach `alerts.title` or `alerts.message`, because the feed is readable by any role with
`view` and the message is sent to an outside chat. `tests/test_notifications.py` enforces this.

Alert text is data, like `jobs.error`: it is stored once, in English, and shown as-is. It is not
UI chrome, so it does not go through `t()` — it also has to read correctly in a Telegram message,
where there is no browser locale.
"""
from __future__ import annotations

from collections.abc import Iterable
from contextlib import suppress

from app.common import audit
from app.common.errors import ApiError
from app.extensions import db
from app.models import Alert, DeliveryLink, Integration, Job, Order, PaymentInvoice, PaymentRefund, Product

#: Events at or above this severity are also sent to channels; below it they are feed-only.
NOTIFY_FROM = "warning"
SEVERITY_ORDER = {"info": 0, "warning": 1, "critical": 2}

#: Jobs whose failure must not open an alert, because the alert would try to notify through the
#: very path that just failed and fail again — an endless loop of notifications about notifications.
NO_ALERT_JOB_TYPES = frozenset({"alert.notify", "channel.test"})
CRITICAL_JOB_TYPES = frozenset({"delivery.action", "order.fulfill"})

# Only internal codes may appear in alerts. A provider response or free-form reason is never rendered.
_PAYMENT_REASONS = frozenset({
    "contract", "double_spend", "late", "mismatch", "node_degraded", "out_of_stock", "product_inactive",
    "regression", "reservation_lost", "underpaid", "unlock_time", "witness_conflict", "witness_pending",
})


# ── primitives ───────────────────────────────────────────────────────────────
def open_alert(source_type: str, source_id: int | None, title: str, message: str,
               severity: str = "warning") -> Alert | None:
    """Open one alert per (source_type, source_id) that is not resolved yet, or return None.

    De-duplicating on the source is what keeps a flapping integration or an empty product from
    filling the feed with the same line over and over.
    """
    existing = db.session.scalar(db.select(Alert).where(
        Alert.source_type == source_type, Alert.source_id == source_id, Alert.status != "resolved"))
    if existing is not None:
        return None
    alert = Alert(source_type=source_type, source_id=source_id, title=title[:200], message=message[:1000],
                  severity=severity, status="open")
    db.session.add(alert)
    db.session.flush()
    audit.record("alert.opened", "alert", alert.id, {"source": source_type, "severity": severity},
                 actor_label="system")
    return alert


def resolve_alerts(source_type: str, source_id: int | None) -> int:
    """Close the open alerts of one source: the condition that opened them is over."""
    from app.jobs.core import now

    alerts = db.session.scalars(db.select(Alert).where(
        Alert.source_type == source_type, Alert.source_id == source_id, Alert.status != "resolved")).all()
    for alert in alerts:
        alert.status = "resolved"
        alert.resolved_at = now()
        audit.record("alert.resolved", "alert", alert.id, {"auto": True}, actor_label="system")
    return len(alerts)


def notify_later(alert: Alert, *, deferred: list[Job] | None = None) -> None:
    """Create a job once per alert and severity. A supplied list leaves the transaction to the caller."""
    from app.jobs.core import create_job, push

    job, created = create_job("alert.notify", {"alert_id": alert.id},
                              idempotency_key=f"notify:{alert.id}:{alert.severity}")
    if deferred is not None:
        if created:
            deferred.append(job)
        return
    db.session.commit()
    if created:
        push(job)


def push_deferred(jobs: Iterable[Job]) -> None:
    """Push after commit. The queue persists its own failure without undoing the caller's work."""
    from app.jobs.core import push

    for job in jobs:
        with suppress(ApiError):
            push(job)


def emit(source_type: str, source_id: int | None, title: str, message: str, severity: str,
         *, deferred: list[Job] | None = None) -> Alert | None:
    """Record the event in the feed and, when it is severe enough, queue the outside message."""
    alert = open_alert(source_type, source_id, title, message, severity)
    if alert is None:
        return None
    if SEVERITY_ORDER.get(severity, 1) >= SEVERITY_ORDER[NOTIFY_FROM]:
        notify_later(alert, deferred=deferred)
    return alert


# ── the events the hub reports ───────────────────────────────────────────────
def delivery_delivered(link: DeliveryLink) -> None:
    """A buyer received their goods. Routine, so `info`: the feed shows it, no chat is pinged."""
    emit("delivery", link.id, f"Delivered: {link.product.name}",
         f"Link #{link.id} was claimed and delivered." + (f" Note: {link.note}" if link.note else ""),
         "info")


def stock_empty(product: Product, *, deferred: list[Job] | None = None) -> None:
    """The last available item of a product just went out. The next buyer would see nothing."""
    emit("stock", product.id, f"Out of stock: {product.name}",
         f"Product {product.name!r} (#{product.id}) has no available items left. "
         f"Add stock before creating another link.", "warning", deferred=deferred)


def stock_refilled(product: Product) -> None:
    resolve_alerts("stock", product.id)


def job_failed(job: Job) -> None:
    """Alert when a background job exhausts its attempts."""
    if job.type in NO_ALERT_JOB_TYPES:
        return
    severity = "critical" if job.type in CRITICAL_JOB_TYPES else "warning"
    title = ("Post-delivery action failed" if job.type == "delivery.action"
             else f"Job failed: {job.type}")
    # `job.error` is already redacted by `jobs.core._safe_error`.
    emit("job", job.id, title,
         f"Job #{job.id} ({job.type}) failed after {job.attempts} attempt(s): {job.error}", severity)


def integration_test_failed(integration: Integration, message: str) -> None:
    emit("integration", integration.id, f"Connection failed: {integration.name}",
         f"The {integration.provider} connection {integration.name!r} (#{integration.id}) did not "
         f"answer: {message}", "warning")


def integration_test_ok(integration: Integration) -> None:
    resolve_alerts("integration", integration.id)


def order_needs_review(order: Order, reason: str, *, deferred: list[Job]) -> None:
    code = reason if reason in _PAYMENT_REASONS else "unknown"
    emit("order_needs_review", order.id, "Order needs review",
         f"Order {order.public_ref} needs review ({code}).", "critical", deferred=deferred)


def payment_anomaly(invoice: PaymentInvoice, reason: str, *, deferred: list[Job]) -> None:
    code = reason if reason in _PAYMENT_REASONS else "unknown"
    emit("payment_anomaly", invoice.id, "Payment anomaly",
         f"Invoice #{invoice.id} needs review ({code}).", "critical", deferred=deferred)


def refund_approved(refund: PaymentRefund, *, deferred: list[Job]) -> None:
    emit("refund_approved", refund.id, "Refund approved",
         f"Refund #{refund.id} for order #{refund.order_id} was approved.", "warning", deferred=deferred)


def policy_changed(fields: list[str], *, deferred: list[Job]) -> None:
    from app.services.payments.policy import FIELDS

    names = ", ".join(sorted(set(fields).intersection(FIELDS)))
    message = f"Updated settings: {names}." if names else "Payment policy settings were updated."
    emit("payment_policy", None, "Payment policy updated", message, "critical", deferred=deferred)
