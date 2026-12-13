"""Merchant checkout routes for authenticated Telegram private chat updates."""
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any, cast

from flask import current_app
from sqlalchemy.dialects.postgresql import insert

from app.bot.qr import qr_png
from app.bot.views import button, keyboard, label, order_view
from app.common import crypto, ratelimit
from app.common.errors import ApiError
from app.extensions import db, get_redis
from app.jobs.core import now
from app.models import BotCustomer, Order, PaymentInvoice, Product
from app.services import orders
from app.services.payments import PaymentsError, policy, refunds

if TYPE_CHECKING:
    from app.bot.telegram import BotApi, TgResult

_PAGE_SIZE = 8
_CALLBACK = re.compile(r"v1:(catalog|buy|confirm|orders|order|qr|rfa|rfy)(?::([A-Z0-9-]{1,20}))?\Z")
_COMMANDS = {"/start": "catalog", "/catalog": "catalog", "/orders": "orders", "/cancel": "cancel"}
# Refund address conversation (02 §4.5): UI state only, the database stays the truth.
_STEP_TTL_S = 600
_STEPS = frozenset({"refund_addr", "refund_confirm"})
_RFA_LIMIT = 5
_RFA_WINDOW_S = 3600
_MAX_TEXT = 4096
# store_refund_address codes -> screens; every one ends the step.
_REFUND_ERRORS = {"refund_locked": "refund.locked", "refund_not_needed": "refund.not_needed",
                  "refund_own_address": "refund.own_address", "invalid_refund_address": "refund.invalid"}


def _private_chat(message: Any, sender: Any) -> int | None:
    if not isinstance(message, dict) or not isinstance(sender, dict):
        return None
    chat = message.get("chat")
    if not isinstance(chat, dict) or chat.get("type") != "private":
        return None
    chat_id = chat.get("id")
    if type(chat_id) is not int or not 0 < chat_id < 1 << 52 or sender.get("id") != chat_id:
        return None
    return chat_id


def _customer(chat_id: int, sender: dict[str, Any]) -> BotCustomer:
    language = sender.get("language_code")
    preferred = "pl" if isinstance(language, str) and language.split("-")[0] == "pl" else "en"
    statement = insert(BotCustomer).values(telegram_user_id=chat_id, language=preferred, last_seen_at=now())
    return db.session.scalars(statement.on_conflict_do_update(
        index_elements=[BotCustomer.telegram_user_id], set_={"last_seen_at": statement.excluded.last_seen_at},
    ).returning(BotCustomer)).one()


def _catalog(api: BotApi, chat_id: int, lang: str, after: int) -> None:
    products = list(db.session.scalars(db.select(Product).where(
        Product.id > after, Product.is_active, Product.bot_visible, Product.price_usd > 0,
        Product.kind.in_(("secret_bundle", "action_only")),
    ).order_by(Product.id).limit(_PAGE_SIZE + 1)))
    rows = [[button(f"{product.name[:40]} · {product.price_usd} USD", f"buy:{product.id}")]
            for product in products[:_PAGE_SIZE]]
    if len(products) > _PAGE_SIZE:
        rows.append([button(label(lang, "next"), f"catalog:{products[_PAGE_SIZE - 1].id}")])
    rows.append([button(label(lang, "my_orders"), "orders")])
    status = "catalog" if products else "catalog_empty"
    api.send_message(chat_id, label(lang, status), reply_markup=keyboard(*rows))


def _conv_key(uid: int) -> str:
    return f"bot:{current_app.config['RQ_QUEUE']}:conv:{uid}"


def _rfa_key(uid: int) -> str:
    return f"bot:{current_app.config['RQ_QUEUE']}:rfa:{uid}"


def _network() -> refunds.Network:
    return cast(refunds.Network, current_app.config["MONERO_NETWORK"])


def _load_step(uid: int) -> dict[str, str] | None:
    raw = get_redis().get(_conv_key(uid))
    if raw is None:
        return None
    try:
        state = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(state, dict) or state.get("step") not in _STEPS or not isinstance(state.get("ref"), str):
        return None
    return state


def _save_step(uid: int, state: dict[str, str]) -> None:
    get_redis().set(_conv_key(uid), json.dumps(state), ex=_STEP_TTL_S)


def _clear_step(uid: int) -> None:
    get_redis().delete(_conv_key(uid))


def _owned_order(customer: BotCustomer, ref: str) -> Order | None:
    """IDOR guard: another customer's order is reported exactly like a missing one."""
    order = orders.find_by_ref(ref) if ref else None
    if order is None or order.channel != "telegram" or order.bot_customer_id != customer.id:
        return None
    return order


def _refund_start(api: BotApi, customer: BotCustomer, order: Order) -> None:
    lang, uid, ref = customer.language, customer.telegram_user_id, order.public_ref
    if ratelimit.is_blocked(_rfa_key(uid), limit=_RFA_LIMIT):
        _clear_step(uid)
        api.send_message(uid, label(lang, "refund.too_many"))
        return
    state = orders.refund_address_state(order)
    if state != "open":
        _clear_step(uid)
        api.send_message(uid, label(lang, "refund.locked" if state == "locked" else "refund.not_needed", ref=ref))
        return
    _save_step(uid, {"step": "refund_addr", "ref": ref})
    api.send_message(uid, label(lang, "refund.ask", network=_network(), ref=ref))


def _refund_text(api: BotApi, customer: BotCustomer, text: str) -> None:
    """The customer's reply in the `refund_addr` step. The address is never logged or echoed in full."""
    lang, uid = customer.language, customer.telegram_user_id
    state = _load_step(uid)
    if state is None or state["step"] != "refund_addr":
        return
    key = _rfa_key(uid)
    if ratelimit.is_blocked(key, limit=_RFA_LIMIT):
        _clear_step(uid)
        api.send_message(uid, label(lang, "refund.too_many"))
        return
    network = _network()
    try:
        address = refunds.validate_address(text, network=network)
    except refunds.AddressError:
        # Every code gets the same reply: which check failed is not disclosed.
        ratelimit.hit(key, limit=_RFA_LIMIT, window=_RFA_WINDOW_S)
        api.send_message(uid, label(lang, "refund.invalid", network=network))
        return
    if orders.is_invoice_address(address):
        ratelimit.hit(key, limit=_RFA_LIMIT, window=_RFA_WINDOW_S)  # also limits probing for invoice addresses
        api.send_message(uid, label(lang, "refund.own_address"))
        return
    ref = state["ref"]
    _save_step(uid, {"step": "refund_confirm", "ref": ref, "addr_enc": crypto.encrypt(address)})
    api.send_message(uid, label(lang, "refund.confirm", ref=ref, address=address),
                     reply_markup=keyboard([button(label(lang, "refund_save"), f"rfy:{ref}")],
                                           [button(label(lang, "refund_retry"), f"rfa:{ref}")]))


def _refund_save(api: BotApi, customer: BotCustomer, order: Order) -> None:
    lang, uid, ref = customer.language, customer.telegram_user_id, order.public_ref
    state = _load_step(uid)
    ciphertext = state.get("addr_enc") if state is not None else None
    if state is None or state["step"] != "refund_confirm" or state["ref"] != ref or not isinstance(ciphertext, str):
        api.send_message(uid, label(lang, "refund.expired"))
        return
    try:
        address = crypto.decrypt(ciphertext)
    except crypto.InvalidToken:
        _clear_step(uid)
        api.send_message(uid, label(lang, "refund.expired"))
        return
    try:
        orders.store_refund_address(order.id, address, source="customer_bot")
    except ApiError as exc:
        _clear_step(uid)
        screen = _REFUND_ERRORS.get(exc.code, "order.unavailable")
        api.send_message(uid, label(lang, screen, ref=ref, network=_network()))
        return
    _clear_step(uid)
    api.send_message(uid, label(lang, "refund.saved", ref=ref))


def send_order(api: BotApi, order: Order, lang: str, chat_id: int) -> TgResult:
    text, markup = order_view(order, lang)
    return api.send_message(chat_id, text, reply_markup=markup)


def _handle(api: BotApi, customer: BotCustomer, action: str, value: str, message_id: Any) -> None:
    lang, chat_id = customer.language, customer.telegram_user_id
    if action == "cancel":
        _clear_step(chat_id)
        api.send_message(chat_id, label(lang, "refund.cancelled"))
        return
    if action == "text":
        _refund_text(api, customer, value)
        return
    if action in {"rfa", "rfy"}:
        order = _owned_order(customer, value)
        if order is None:
            api.send_message(chat_id, label(lang, "order.unavailable"))
        elif action == "rfa":
            _refund_start(api, customer, order)
        else:
            _refund_save(api, customer, order)
        return
    if action == "catalog":
        if value and (not value.isascii() or not value.isdecimal() or len(value) > 18):
            return
        _catalog(api, chat_id, lang, int(value or 0))
        return
    if action == "orders" and not value:
        own = db.session.scalars(db.select(Order).where(
            Order.bot_customer_id == customer.id, Order.channel == "telegram",
        ).order_by(Order.id.desc()).limit(_PAGE_SIZE)).all()
        rows = [[button(row.public_ref, f"order:{row.public_ref}")] for row in own]
        rows.append([button(label(lang, "catalog"), "catalog")])
        api.send_message(chat_id, label(lang, "my_orders" if own else "no_orders"), reply_markup=keyboard(*rows))
        return
    if action in {"order", "qr"}:
        order = db.session.scalar(db.select(Order).where(
            Order.public_ref == value, Order.bot_customer_id == customer.id, Order.channel == "telegram",
        ))
        if order is not None and action == "order":
            send_order(api, order, lang, chat_id)
            return
        if order is not None and order.status == "awaiting_payment":
            invoice = db.session.scalar(db.select(PaymentInvoice).where(
                PaymentInvoice.order_id == order.id, PaymentInvoice.status == "pending",
                PaymentInvoice.expires_at > now(),
            ).order_by(PaymentInvoice.id.desc()).limit(1))
            if invoice is not None and invoice.address:
                api.send_photo(chat_id, qr_png(invoice.address, invoice.amount_expected_atomic))
                return
        api.send_message(chat_id, label(lang, "order.unavailable"))
        return
    if action not in {"buy", "confirm"} or not value.isascii() or not value.isdecimal() or len(value) > 18:
        return
    product = db.session.get(Product, int(value))
    if product is None or product.kind not in {"secret_bundle", "action_only"} or policy.sellable(
        product, policy.load(), channel="telegram",
    ) is not None:
        api.send_message(chat_id, label(lang, "order.unavailable"))
        return
    if action == "buy":
        api.send_message(chat_id, f"{product.name[:120]}\n{product.price_usd} USD\n\n{label(lang, 'order.quote')}",
                         reply_markup=keyboard([button(label(lang, "create_invoice"), f"confirm:{product.id}")],
                                               [button(label(lang, "catalog"), "catalog")]))
        return
    if type(message_id) is not int or not 0 < message_id < 1 << 52:
        return
    try:
        placed = orders.place(product.id, channel="telegram", bot_customer_id=customer.id,
                              external_ref=f"tg:{chat_id}:{message_id}", actor_label="merchant_bot")
    except (PaymentsError, ApiError):
        db.session.rollback()
        api.send_message(chat_id, label(lang, "order.unavailable"))
        return
    order = db.session.get(Order, placed.order_id)
    if order is not None:
        send_order(api, order, lang, chat_id)


def dispatch(update: dict[str, Any], api: BotApi) -> None:
    callback = update.get("callback_query")
    if isinstance(callback, dict):
        message, sender = callback.get("message"), callback.get("from")
        raw = callback.get("data")
        match = _CALLBACK.fullmatch(raw) if isinstance(raw, str) and len(raw) <= 64 else None
        if match is None or _private_chat(message, sender) is None:
            return
        callback_id = callback.get("id")
        if isinstance(callback_id, str) and 0 < len(callback_id) <= 128:
            api.answer_callback_query(callback_id)
        action, value = match.group(1), match.group(2) or ""
    else:
        message = update.get("message")
        sender = message.get("from") if isinstance(message, dict) else None
        raw = message.get("text") if isinstance(message, dict) else None
        if not isinstance(raw, str) or not 0 < len(raw) <= _MAX_TEXT:
            return
        # Free text is only ever a refund address reply; its content is never logged.
        action, value = (_COMMANDS[raw], "") if raw in _COMMANDS else ("text", raw)
    chat_id = _private_chat(message, sender)
    if chat_id is None or not isinstance(sender, dict) or not isinstance(message, dict):
        return
    if action == "text" and _load_step(chat_id) is None:
        return  # outside a conversation step free text is ignored, without a customer row
    try:
        if not ratelimit.hit(f"merchant:{chat_id}", limit=40, window=60):
            return
    except ratelimit.LimiterUnavailable:
        return
    customer = _customer(chat_id, sender)
    db.session.commit()
    if not customer.blocked:
        _handle(api, customer, action, value, message.get("message_id"))
