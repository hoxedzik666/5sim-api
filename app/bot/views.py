"""Short plain-text screens for a private checkout conversation."""
from __future__ import annotations

from datetime import UTC
from typing import Any

from flask import current_app

from app.common import crypto
from app.common.i18n import t_for
from app.extensions import db
from app.jobs.core import now
from app.models import DeliveryLink, Order, PaymentInvoice
from app.services import orders
from app.services.payments.policy import format_xmr


def label(lang: str, key: str, **kwargs: Any) -> str:
    return str(t_for(lang, f"bot.{key}", **kwargs))


def mask_address(address: str) -> str:
    """The only form of a refund address a reply may show: at most the first and last 4 characters."""
    return f"{address[:4]}…{address[-4:]}" if len(address) >= 16 else "…"


def button(text: str, action: str) -> dict[str, str]:
    return {"text": text, "callback_data": f"v1:{action}"}


def keyboard(*rows: list[dict[str, str]]) -> dict[str, Any]:
    return {"inline_keyboard": list(rows)}


def order_view(order: Order, lang: str) -> tuple[str, dict[str, Any]]:
    invoice = db.session.scalar(db.select(PaymentInvoice).where(PaymentInvoice.order_id == order.id)
                                .order_by(PaymentInvoice.id.desc()).limit(1))
    lines = [order.product.name[:120], order.public_ref, ""]
    rows = []
    if order.status == "fulfilled":
        link = db.session.get(DeliveryLink, order.delivery_link_id) if order.delivery_link_id is not None else None
        if link is not None and link.status == "active" and link.expires_at > now() and link.token_enc:
            base_url = str(current_app.config.get("PUBLIC_BASE_URL") or "").rstrip("/")
            if base_url:
                token = crypto.decrypt(link.token_enc)
                lines.append(label(lang, "order.delivered"))
                rows.append([{"text": label(lang, "open_delivery"), "url": f"{base_url}/d/{token}"}])
            else:
                lines.append(label(lang, "order.fulfilled"))
        else:
            lines.append(label(lang, "order.fulfilled"))
    elif order.status in {"cancelled", "manual_review", "paid"}:
        lines.append(label(lang, f"order.{order.status}"))
    elif invoice is None or invoice.status == "created":
        lines.append(label(lang, "order.preparing"))
    elif invoice.status == "pending" and invoice.address:
        amount = format_xmr(invoice.amount_expected_atomic)
        lines.extend([f"{amount} XMR", "", label(lang, "order.pay_to"), invoice.address,
                      "", f"{label(lang, 'order.expires')} {invoice.expires_at.astimezone(UTC):%Y-%m-%d %H:%M UTC}"])
        if invoice.expires_at > now():
            rows.append([button(label(lang, "scan_qr"), f"qr:{order.public_ref}")])
        if current_app.config.get("MONERO_NETWORK") == "stagenet":
            lines.append(label(lang, "order.stagenet"))
    elif invoice.status in {"detected", "confirming", "partially_paid"}:
        lines.append(label(lang, f"invoice.{invoice.status}"))
        if invoice.status == "partially_paid" and invoice.address:
            remaining = max(0, invoice.amount_expected_atomic - invoice.amount_received_atomic)
            lines.extend([f"{label(lang, 'order.remaining')} {format_xmr(remaining)} XMR", invoice.address])
            lines.append(f"{label(lang, 'order.expires')} {invoice.expires_at.astimezone(UTC):%Y-%m-%d %H:%M UTC}")
    else:
        lines.append(label(lang, "order.unavailable"))
    if orders.refund_address_state(order) == "open":
        rows.append([button(label(lang, "refund_address"), f"rfa:{order.public_ref}")])
    rows.append([button(label(lang, "refresh"), f"order:{order.public_ref}"),
                 button(label(lang, "my_orders"), "orders")])
    return "\n".join(lines), keyboard(*rows)
