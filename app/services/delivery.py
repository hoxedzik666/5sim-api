"""Delivery Hub service (ADR-009): stock, one-time links, claims and buyer views.

Invariants
- A link is looked up by the SHA-256 hash of its token; claim tokens are stored as a hash only.
- The link token itself is also kept Fernet-encrypted (`token_enc`) so an admin can re-display the
  buyer URL once more (`reveal_link_token`, audited). It is wiped as soon as the token is useless
  (revoked, expired, purged), and a database dump without APP_ENCRYPTION_KEY does not expose it.
- Nothing is consumed by GET: delivery happens in `claim()`, a compare-and-set on the link status.
- A pool item is reserved when its link is created (FOR UPDATE SKIP LOCKED), so a link never exists
  without stock and two links never share a pool item.
- Payloads are Fernet-encrypted JSON; they are decrypted only for a buyer holding the claim cookie
  (within `max_views`) or for an admin through `reveal_stock`, both audited.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import re
import secrets
from datetime import timedelta
from typing import Any, Literal

from flask import current_app, request
from sqlalchemy import func, or_

from app.common import audit, crypto
from app.common.errors import ApiError
from app.extensions import db, get_redis
from app.jobs.core import create_job, now, push
from app.models import AppSetting, DeliveryLink, Job, Order, PaymentEvent, Product, ProductAction, StockItem
from app.services import file_delivery, notify

log = logging.getLogger(__name__)

TOKEN_BYTES = 32
MAX_KEY_BYTES = 64 * 1024
HISTORY_LIMIT = 50
MAX_RESULT_CHARS = 2000
_PGP_BLOCK = re.compile(r"-----BEGIN PGP (PUBLIC|PRIVATE) KEY BLOCK-----.+-----END PGP \1 KEY BLOCK-----", re.S)
RELEASABLE = ("active",)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _setting(key: str, default: Any) -> Any:
    row = db.session.get(AppSetting, key)
    return row.value if row is not None else default


def setting(key: str, default: Any) -> Any:
    """One owner setting (Settings page, `app_settings`), or `default` when it was never saved."""
    return _setting(key, default)


def _invalid(field: str, code: str) -> ApiError:
    return ApiError("validation_error", "Validation failed", 422, fields={field: code})


# ── Stock ────────────────────────────────────────────────────────────────────
def bundle_payload(key_asc: str, password: str, files_url: str = "") -> dict[str, str]:
    """Validate one PGP bundle. The key must be an ASCII-armoured PGP key block."""
    key_asc = (key_asc or "").strip().replace("\r\n", "\n")
    if not key_asc:
        raise _invalid("key_asc", "required")
    if len(key_asc.encode()) > MAX_KEY_BYTES:
        raise _invalid("key_asc", "too_long")
    if not _PGP_BLOCK.search(key_asc):
        raise _invalid("key_asc", "invalid_pgp_key")
    password = password or ""
    if len(password) > 500:
        raise _invalid("password", "too_long")
    files_url = (files_url or "").strip()
    if files_url and not re.match(r"^https?://[^\s@]+$", files_url):
        raise _invalid("files_url", "invalid_url")
    return {"key_asc": key_asc + "\n", "password": password, "files_url": files_url[:500]}


def add_stock(product: Product, label: str, payload: dict[str, str]) -> StockItem:
    if product.kind not in ("secret_bundle",):
        raise ApiError("not_allowed", "This product type has no stock", 409)
    label = (label or "").strip()[:120]
    if not label:
        raise _invalid("label", "required")
    item = StockItem(product_id=product.id, label=label, status="available",
                     payload_enc=crypto.encrypt(json.dumps(payload)), meta={"source": "manual"},
                     created_by=_user_id())
    db.session.add(item)
    db.session.flush()
    audit.record("stock.added", "stock_item", item.id, {"product_id": product.id})
    notify.stock_refilled(product)
    return item


def add_file_stock(product: Product, label: str, payload: dict[str, Any]) -> StockItem:
    """Store a bounded, Fernet-encrypted source file for a `file` product."""
    if product.kind != "file":
        raise ApiError("not_allowed", "This product type does not accept file stock", 409)
    label = (label or "").strip()[:120]
    if not label:
        raise _invalid("label", "required")
    # Validate that the JSON payload is internally consistent before encrypting it at rest.
    data = file_delivery.stock_bytes(payload)
    payload = {"file_b64": payload["file_b64"], "file_name": file_delivery.safe_filename(payload.get("file_name")),
               "file_size": len(data)}
    item = StockItem(product_id=product.id, label=label, status="available",
                     payload_enc=crypto.encrypt(file_delivery.encode_json(payload)), meta={"source": "manual"},
                     created_by=_user_id())
    db.session.add(item)
    db.session.flush()
    audit.record("stock.added", "stock_item", item.id, {"product_id": product.id, "kind": "file"})
    notify.stock_refilled(product)
    return item


def add_tg_stock(product: Product, label: str, phone: str,
                 session_string: str, password_2fa: str,
                 created_by: int | None) -> StockItem:
    """Add a Telegram account stock item. The session string is stored encrypted; never logged."""
    if product.kind != "telegram_account":
        raise ApiError("not_allowed", "Not a telegram_account product", 409)
    if product.bundle_mode == "shared":
        raise ApiError("not_allowed", "telegram_account products cannot use shared mode", 409)
    label = (label or "").strip()[:120]
    if not label:
        label = f"tg-{phone[-4:]}" if phone else "tg-import"
    payload = {"phone": phone, "session_string": session_string, "password_2fa": password_2fa}
    # Only the last 4 digits go to `meta`: enough for the panel to identify the account without
    # decrypting the payload, and never the whole number.
    item = StockItem(
        product_id=product.id,
        label=label,
        status="available",
        payload_enc=crypto.encrypt(json.dumps(payload)),
        meta={"source": "telegram", "phone_tail": phone_tail(phone)},
        created_by=created_by,
    )
    db.session.add(item)
    db.session.flush()
    audit.record("stock.added", "stock_item", item.id, {"product_id": product.id})
    notify.stock_refilled(product)
    return item


def import_bundles(product: Product, rows: Any) -> int:
    """Bulk import: a JSON list of {label, key_asc, password, files_url}. All rows or none."""
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        raise _invalid("file", "invalid_format")
    if len(rows) > 1000:
        raise _invalid("file", "too_large")
    for index, row in enumerate(rows):
        try:
            add_stock(product, str(row.get("label", "")), bundle_payload(str(row.get("key_asc", "")),
                      str(row.get("password", "")), str(row.get("files_url", ""))))
        except ApiError as exc:
            db.session.rollback()
            field = next(iter(exc.fields or {"file": ""}))
            raise _invalid(f"rows[{index}].{field}", (exc.fields or {}).get(field, exc.code)) from None
    return len(rows)


def set_stock_status(item: StockItem, status: str) -> None:
    if status not in ("available", "disabled") or item.status not in ("available", "disabled"):
        raise ApiError("not_allowed", "Only available or disabled items can be switched", 409)
    item.status = status
    audit.record(f"stock.{'enabled' if status == 'available' else 'disabled'}", "stock_item", item.id)


def reveal_stock(item: StockItem) -> dict[str, str]:
    """Admin-only, audited view of one item's secret (e.g. to answer a complaint)."""
    if not item.payload_enc:
        raise ApiError("purged", "The secret of this item was already purged", 410)
    if item.product.kind == "file":
        stored = json.loads(crypto.decrypt(item.payload_enc))
        revealed = {"file_name": file_delivery.safe_filename(str(stored.get("file_name") or "file")),
                    "file_size": str(int(stored.get("file_size") or 0))}
        audit.record("stock.revealed", "stock_item", item.id, {"kind": "file", "metadata_only": True})
        db.session.commit()
        return revealed
    audit.record("stock.revealed", "stock_item", item.id)
    db.session.commit()
    return json.loads(crypto.decrypt(item.payload_enc))


def phone_tail(phone: str) -> str:
    """The last 4 digits of a phone number. Nothing else of the number is ever stored or shown."""
    digits = re.sub(r"\D", "", phone or "")
    return digits[-4:]


def masked_phone(item: StockItem) -> str:
    """`••••1234` for a Telegram account, or an empty string when the tail is unknown.

    Read from `meta` only: the full number stays inside the encrypted payload.
    """
    tail = str((item.meta or {}).get("phone_tail") or "")
    return f"••••{tail}" if tail else ""


def session_backup_name(item: StockItem) -> str:
    """Filename (never a path) of the encrypted backup session file, or an empty string."""
    return str((item.meta or {}).get("session_file") or "")


def backup_files_enabled() -> bool:
    """Setting `sessions.backup_files` (default on): write encrypted backup session files."""
    return bool(_setting("sessions.backup_files", True))


def store_session_backup(item: StockItem, phone: str, session_string: str, *, force: bool = False) -> str | None:
    """Write an encrypted backup session file and record its *filename* in `item.meta`.

    Best effort: the account is already saved in `payload_enc`, so a read-only mount or a full
    disk must not lose it. Failures are logged by exception type only — never with the session.
    Skipped when the setting `sessions.backup_files` is off, unless `force` (an explicit operator
    action on one item).
    """
    from app.services import tg_sessions

    if not force and not backup_files_enabled():
        return None
    try:
        filename = tg_sessions.write_session_file(current_app.config, phone, session_string)
        item.meta = {**(item.meta or {}), "session_file": filename}
        db.session.commit()
    except Exception as exc:  # read-only mount, no space, missing key: keep the account
        db.session.rollback()
        log.warning("backup session file was not written for stock item %s: %s", item.id, type(exc).__name__)
        return None
    return filename


def stock_history(item_id: int, limit: int = HISTORY_LIMIT) -> list[Any]:
    """Audit events for one stock item, newest first. The audit log is the only history store."""
    from app.models import AuditEvent

    return list(db.session.scalars(
        db.select(AuditEvent)
        .where(AuditEvent.target_type == "stock_item", AuditEvent.target_id == str(item_id))
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(limit)))


def stock_counts(product_id: int) -> dict[str, int]:
    rows = db.session.execute(db.select(StockItem.status, db.func.count(StockItem.id))
                              .where(StockItem.product_id == product_id).group_by(StockItem.status)).all()
    counts = dict.fromkeys(("available", "reserved", "delivered", "disabled", "failed"), 0)
    counts.update({status: int(n) for status, n in rows})
    return counts


def stock_status_counts(product_id: int | None = None) -> dict[str, int]:
    """Items per status (plus `all`) for the warehouse status filter."""
    query = db.select(StockItem.status, db.func.count(StockItem.id))
    if product_id is not None:
        query = query.where(StockItem.product_id == product_id)
    rows = db.session.execute(query.group_by(StockItem.status)).all()
    counts = dict.fromkeys(("available", "reserved", "delivered", "disabled", "failed"), 0)
    counts.update({status: int(n) for status, n in rows})
    return {"all": sum(counts.values()), **counts}


def write_item_session_backup(item: StockItem) -> str | None:
    """Explicit operator action: write the backup file for an existing Telegram item.

    Only for a `telegram_account` item that still has its payload and no backup file yet; the
    session is decrypted in memory only and written encrypted. Ignores `sessions.backup_files`.
    Returns the filename, or None when the file could not be written.
    """
    if (item.product.kind != "telegram_account" or not item.payload_enc
            or session_backup_name(item)):
        raise ApiError("backup_not_possible", "This item has no session to back up or already has a backup", 409)
    payload = json.loads(crypto.decrypt(item.payload_enc))
    session_string = str(payload.get("session_string") or "")
    phone = str(payload.get("phone") or "")
    del payload
    if not session_string:
        raise ApiError("backup_not_possible", "This item has no session to back up", 409)
    name = store_session_backup(item, phone, session_string, force=True)
    del session_string
    audit.record("stock.session_backup_written", "stock_item", item.id, {"ok": name is not None})
    db.session.commit()
    return name


# ── Products ─────────────────────────────────────────────────────────────────
HANDOFF_LINK_STATUSES = ("claimed", "handoff")


def product_delete_impact(product: Product) -> dict[str, int]:
    """What deleting a product would remove (counts only)."""
    rows = db.session.execute(db.select(DeliveryLink.status, db.func.count(DeliveryLink.id))
                              .where(DeliveryLink.product_id == product.id).group_by(DeliveryLink.status)).all()
    links = {status: int(n) for status, n in rows}
    stock = stock_counts(product.id)
    return {
        "orders": int(db.session.scalar(db.select(db.func.count()).select_from(Order)
                                        .where(Order.product_id == product.id)) or 0),
        "links": sum(links.values()),
        "active_links": links.get("active", 0),
        "claimed_links": sum(links.get(s, 0) for s in HANDOFF_LINK_STATUSES),
        "stock": sum(stock.values()),
        "stock_available": stock["available"],
        "stock_reserved": stock["reserved"],
        "stock_delivered": stock["delivered"],
    }


def delete_product(product: Product) -> dict[str, int]:
    """Delete a product with all its links and stock items, in one transaction.

    Refused (409 `product_handoff_in_progress`) while a buyer holds a claimed link: that delivery
    is still running. Active links are revoked first (token wiped, item released), then every
    link and stock item of the product is deleted — encrypted payloads go with them. Product
    actions cascade in the database. Encrypted backup session files on disk are kept.
    Permission and confirmation checks belong to the caller.
    """
    # Take the lock that conflicts with the FK check on new orders before checking their existence.
    product_id = product.id
    found = db.session.scalar(db.select(Product.id).where(Product.id == product_id).with_for_update())
    if found is None:
        raise ApiError("not_found", "Product not found", 404)
    if db.session.scalar(db.select(db.exists().where(Order.product_id == product_id))):
        raise ApiError("product_has_orders", "A product with orders cannot be deleted", 409)
    links = db.session.scalars(db.select(DeliveryLink).where(DeliveryLink.product_id == product.id)
                               .with_for_update()).all()
    if any(link.status in HANDOFF_LINK_STATUSES for link in links):
        db.session.rollback()
        raise ApiError("product_handoff_in_progress", "A buyer is still receiving an item of this product", 409)
    stock = stock_counts(product.id)
    revoked = 0
    for link in links:
        if link.status in RELEASABLE and _transition(link.id, RELEASABLE, status="revoked", token_enc=""):
            _release_item(link)
            audit.record("link.revoked", "delivery_link", link.id, {"reason": "product_deleted"})
            revoked += 1
    for link in links:
        db.session.expunge(link)
    db.session.execute(db.delete(DeliveryLink).where(DeliveryLink.product_id == product.id)
                       .execution_options(synchronize_session=False))
    db.session.execute(db.delete(StockItem).where(StockItem.product_id == product.id)
                       .execution_options(synchronize_session=False))
    counts = {"links": len(links), "active_links_revoked": revoked, "stock": sum(stock.values()),
              "stock_available": stock["available"], "stock_reserved": stock["reserved"],
              "stock_delivered": stock["delivered"]}
    audit.record("product.deleted", "product", product.id, counts)
    db.session.delete(product)
    return counts


# ── Links ────────────────────────────────────────────────────────────────────
def public_url(token: str) -> str:
    base = current_app.config.get("PUBLIC_BASE_URL") or request.host_url.rstrip("/")
    return f"{base}/d/{token}"


def create_link(product: Product, *, ttl_h: int | None = None, max_views: int | None = None,
                note: str = "", actor_label: str | None = None,
                recipient_public_key: str = "") -> tuple[DeliveryLink, str]:
    """`actor_label` names a non-session caller in the audit log (e.g. `api_token:<id>`)."""
    deferred: list[Job] = []
    link, token = _build_link(product, deferred=deferred, ttl_h=ttl_h, max_views=max_views, note=note,
                              actor_label=actor_label, recipient_public_key=recipient_public_key)
    db.session.commit()
    notify.push_deferred(deferred)
    return link, token


def _build_link(product: Product, *, deferred: list[Job], stock_item_id: int | None = None,
                order_id: int | None = None, reissue_from_link_id: int | None = None,
                ttl_h: int | None = None, max_views: int | None = None, note: str = "",
                actor_label: str | None = None, recipient_public_key: str = "") -> tuple[DeliveryLink, str]:
    """Build and audit a link in the caller's transaction, collecting any stock alert job.

    An explicit item transfers the reservation from exactly one order or previous link.
    Roll back the transaction or savepoint if building the link raises.
    """
    if not product.is_active:
        raise ApiError("product_inactive", "This product is not active", 409)
    if product.kind == "file":
        recipient_public_key = file_delivery.validate_recipient_public_key(recipient_public_key)
    elif recipient_public_key:
        raise _invalid("recipient_public_key", "not_applicable")
    token = secrets.token_urlsafe(TOKEN_BYTES)
    link = DeliveryLink(product_id=product.id, token_hash=hash_token(token), token_enc=crypto.encrypt(token),
                        note=(note or "")[:300],
                        status="active", expires_at=now() + timedelta(hours=ttl_h or product.default_ttl_h),
                        max_views=max_views or product.default_max_views, created_by=_user_id())
    item = None
    if stock_item_id is not None:
        if (order_id is None) == (reissue_from_link_id is None):
            raise ApiError("reservation_lost", "The stock reservation is no longer available", 409)
        item = db.session.scalar(db.select(StockItem).where(
            StockItem.id == stock_item_id, StockItem.product_id == product.id,
            StockItem.status == "reserved", StockItem.reserved_order_id == order_id,
            StockItem.reserved_link_id == reissue_from_link_id).with_for_update())
        if item is None:
            raise ApiError("reservation_lost", "The stock reservation is no longer available", 409)
    elif product.kind in ("secret_bundle", "telegram_account", "file"):
        query = db.select(StockItem).where(StockItem.product_id == product.id, StockItem.status == "available")
        if product.bundle_mode == "pool":
            item = db.session.scalar(query.order_by(StockItem.id).limit(1).with_for_update(skip_locked=True))
        else:  # shared: every link of the product hands out the newest available bundle
            item = db.session.scalar(query.order_by(StockItem.id.desc()).limit(1))
        if item is None:
            raise ApiError("out_of_stock", "No stock available for this product", 409)
    if item is not None:
        link.stock_item_id = item.id
        if product.kind == "file":
            if not item.payload_enc:
                raise ApiError("stock_corrupt", "The stored file is unavailable", 409)
            source = json.loads(crypto.decrypt(item.payload_enc))
            ciphertext, passphrase = file_delivery.encrypt_for_recipient(
                file_delivery.stock_bytes(source), recipient_public_key)
            file_payload = file_delivery.ciphertext_payload(ciphertext, source, passphrase)
            link.file_enc = crypto.encrypt(file_delivery.encode_json(file_payload))
    db.session.add(link)
    db.session.flush()
    if stock_item_id is not None:
        result = db.session.execute(db.update(StockItem).where(
            StockItem.id == stock_item_id,
            StockItem.product_id == product.id,
            StockItem.status == "reserved",
            StockItem.reserved_order_id == order_id,
            StockItem.reserved_link_id == reissue_from_link_id,
        ).values(reserved_link_id=link.id, reserved_order_id=None))
        if result.rowcount != 1:  # type: ignore[attr-defined]
            raise ApiError("reservation_lost", "The stock reservation is no longer available", 409)
    elif item is not None and product.bundle_mode == "pool":
        item.status, item.reserved_link_id = "reserved", link.id
        # Warn when this link took the last one: the next buyer would find an empty shelf.
        if not db.session.scalar(db.select(StockItem.id).where(
                StockItem.product_id == product.id, StockItem.status == "available").limit(1)):
            notify.stock_empty(product, deferred=deferred)
    details = {"product_id": product.id, "expires_at": link.expires_at.isoformat(), "max_views": link.max_views}
    if reissue_from_link_id is not None:
        order_id = _order_id_for_link(reissue_from_link_id)
    if order_id is not None:
        details["order_id"] = order_id
    audit.record("link.created", "delivery_link", link.id, details, actor_label=actor_label)
    return link, token


def reveal_link_token(link: DeliveryLink) -> str:
    """Admin-only, audited re-display of one link's buyer URL (no new token is minted).

    Raises 410 for a link created before migration 0006 and for one whose token was wiped
    (revoked, expired, purged): there is nothing to show, so mint a new link instead.
    """
    if not link.token_enc:
        raise ApiError("token_not_stored", "The address of this link cannot be shown again", 410)
    audit.record("link.revealed", "delivery_link", link.id)  # never record the token itself
    db.session.commit()
    return public_url(crypto.decrypt(link.token_enc))


def find_link(token: str) -> DeliveryLink | None:
    if not token or len(token) > 100:
        return None
    return db.session.scalar(db.select(DeliveryLink).where(DeliveryLink.token_hash == hash_token(token)))


def _transition(link_id: int, from_status: tuple[str, ...], extra=None, **values: Any) -> bool:
    stmt = db.update(DeliveryLink).where(DeliveryLink.id == link_id, DeliveryLink.status.in_(from_status))
    if extra is not None:
        stmt = stmt.where(extra)
    result = db.session.execute(stmt.values(**values).execution_options(synchronize_session=False))
    return result.rowcount == 1  # type: ignore[attr-defined]


def _order_id_for_link(link_id: int) -> int | None:
    return db.session.scalar(db.select(Order.id).where(Order.delivery_link_id == link_id))


def _release_item(link: DeliveryLink) -> bool:
    """Return False for an order link so its reservation stays available for reissue."""
    if _order_id_for_link(link.id) is not None:
        return False
    if link.stock_item_id is None:
        return True
    db.session.execute(db.update(StockItem).where(StockItem.id == link.stock_item_id, StockItem.status == "reserved",
                                                  StockItem.reserved_link_id == link.id)
                       .values(status="available", reserved_link_id=None).execution_options(synchronize_session=False))
    return True


def _mark_delivery_lapsed(link_id: int, flag: Literal["delivery_expired", "delivery_revoked"]) -> None:
    order_id = db.session.scalar(db.update(Order).where(
        Order.delivery_link_id == link_id, ~Order.flags.contains([flag]),
    ).values(flags=func.array_append(Order.flags, flag)).returning(Order.id))
    if order_id is not None:
        db.session.add(PaymentEvent(order_id=order_id, kind=f"order.{flag}", data={"link_id": link_id}))


def claim(link: DeliveryLink) -> str | None:
    """Claim and deliver atomically. Returns the claim token for the buyer's cookie, or None if the link
    was not active (already claimed, expired or revoked)."""
    claim_token = secrets.token_urlsafe(TOKEN_BYTES)
    current = now()
    if not _transition(link.id, RELEASABLE, DeliveryLink.expires_at > current, status="claimed",
                       claim_hash=hash_token(claim_token), claimed_at=current):
        db.session.rollback()
        return None
    audit.record("link.claimed", "delivery_link", link.id, actor_label="buyer")
    db.session.refresh(link)
    product = link.product
    # Telegram accounts stay "reserved" until the handoff (or session download) actually delivers them.
    if (link.stock_item_id is not None and product.bundle_mode == "pool"
            and product.kind != "telegram_account"):
        days = int(_setting("retention.delivered_secret_days", 14))
        db.session.execute(db.update(StockItem).where(StockItem.id == link.stock_item_id)
                           .values(status="delivered", delivered_at=current, purge_after=current + timedelta(days=days))
                           .execution_options(synchronize_session=False))
    # Telegram account products: set waiting status in Redis; stay "claimed".
    # The buyer triggers handoff via POST /d/<token>/start-handoff (or downloads session directly).
    if product.kind == "telegram_account":
        r = get_redis()
        r.setex(f"tg:status:{link.id}", 1200, "waiting")
        db.session.commit()
        return claim_token

    _transition(link.id, ("claimed",), status="delivered", delivered_at=current)
    audit.record("link.delivered", "delivery_link", link.id, {"product_id": product.id}, actor_label="buyer")
    notify.delivery_delivered(link)
    jobs = []
    actions = db.session.scalars(db.select(ProductAction).where(ProductAction.product_id == product.id,
                                                                ProductAction.enabled.is_(True))
                                 .order_by(ProductAction.position, ProductAction.id)).all()
    for action in actions:
        job, created = create_job("delivery.action", {"link_id": link.id, "action_id": action.id},
                                  idempotency_key=f"delivery:{link.id}:action:{action.id}")
        if created:
            jobs.append(job)
    db.session.commit()
    for job in jobs:
        # If the queue is down the job row is marked failed and shows on the overview; delivery stands.
        with contextlib.suppress(ApiError):
            push(job)
    db.session.refresh(link)
    return claim_token


def holds_claim(link: DeliveryLink, claim_token: str | None) -> bool:
    return bool(claim_token and link.claim_hash and hmac.compare_digest(link.claim_hash, hash_token(claim_token)))


def open_view(link: DeliveryLink, claim_token: str | None) -> dict[str, Any] | None:
    """Count one buyer view and return what to show, or None when the views are used up / no claim."""
    if link.status != "delivered" or not holds_claim(link, claim_token) or link.expires_at <= now():
        return None
    if not _transition(link.id, ("delivered",), DeliveryLink.views < DeliveryLink.max_views,
                       views=DeliveryLink.views + 1):
        db.session.rollback()
        return None
    audit.record("link.viewed", "delivery_link", link.id, actor_label="buyer")
    db.session.commit()
    db.session.refresh(link)
    return buyer_content(link)


TG_VIEW_STATUSES = ("claimed", "handoff", "delivered")
TG_STATES = ("waiting", "listening", "code_shown", "delivered", "timeout")


def handoff_timeout_min() -> int:
    """Setting `telegram.handoff_timeout_min` (3..15, default 10): the buyer's window per attempt."""
    try:
        value = int(_setting("telegram.handoff_timeout_min", 10))
    except (TypeError, ValueError):
        value = 10
    return min(max(value, 3), 15)


def _redis_text(raw: Any) -> str:
    if raw is None:
        return ""
    return raw.decode() if isinstance(raw, bytes) else str(raw)


def telegram_view(link: DeliveryLink, claim_token: str | None) -> dict[str, Any] | None:
    """What the buyer page of a claimed Telegram account shows, or None (no claim / expired).

    Never includes the session string. Does not consume `max_views`: the page is polled while the
    buyer logs in. `code` is set only while the relay shows it (status `code_shown`).
    """
    if (link.product.kind != "telegram_account" or link.status not in TG_VIEW_STATUSES
            or not holds_claim(link, claim_token) or link.expires_at <= now()):
        return None
    status, code = "waiting", None
    try:
        r = get_redis()
        status = _redis_text(r.get(f"tg:status:{link.id}")) or "waiting"
        if status == "code_shown":
            code = _redis_text(r.get(f"tg:code:{link.id}")) or None
    except Exception:  # Redis down: the page still renders (the rate limiter fails closed first)
        log.warning("telegram view: status unavailable for link %s", link.id)
    delivered = link.status == "delivered"
    if delivered:
        status, code = "delivered", None
    elif status not in TG_STATES:
        status = "waiting"
    item = link.stock_item
    purged = item is None or not item.payload_enc
    phone, password_2fa = "", ""
    if not purged and item is not None:
        full = json.loads(crypto.decrypt(item.payload_enc))
        phone, password_2fa = str(full.get("phone") or ""), str(full.get("password_2fa") or "")
        del full  # holds the session string: drop it at once
    return {"phone": phone, "password_2fa": password_2fa, "status": status, "code": code,
            "delivered": delivered, "purged": purged}


def can_download(link: DeliveryLink, claim_token: str | None) -> bool:
    return (link.status == "delivered" and holds_claim(link, claim_token) and link.expires_at > now()
            and link.views <= link.max_views)


def buyer_content(link: DeliveryLink) -> dict[str, Any]:
    item = link.stock_item
    if link.product.kind == "telegram_account":
        r = get_redis()
        tg_status = (r.get(f"tg:status:{link.id}") or b"waiting").decode()
        tg_code = None
        if tg_status == "code_shown":
            raw = r.get(f"tg:code:{link.id}")
            tg_code = raw.decode() if raw else None
        tg_payload: dict = {}
        if item is not None and item.payload_enc:
            full = json.loads(crypto.decrypt(item.payload_enc))
            # session_string is NEVER included in buyer_content
            tg_payload = {"phone": full.get("phone", ""), "password_2fa": full.get("password_2fa", "")}
        return {"telegram": True, "tg_status": tg_status, "tg_code": tg_code,
                "payload": tg_payload, "results": link_results(link), "purged": False}
    if link.product.kind == "file":
        file_payload = link_file_payload(link)
        metadata = file_delivery.buyer_metadata(file_payload) if file_payload else {}
        return {"payload": metadata, "file_available": bool(file_payload), "results": link_results(link),
                "purged": not bool(file_payload)}
    payload: dict[str, Any] = {}
    if item is not None and item.payload_enc:
        payload = json.loads(crypto.decrypt(item.payload_enc))
    return {"payload": payload, "results": link_results(link), "purged": item is not None and not item.payload_enc}


def link_file_payload(link: DeliveryLink) -> dict[str, Any] | None:
    """Decrypt only the small Fernet envelope for the link's PGP ciphertext."""
    if link.product.kind != "file" or not link.file_enc:
        return None
    try:
        payload = json.loads(crypto.decrypt(link.file_enc))
    except (crypto.InvalidToken, ValueError, TypeError):
        raise ApiError("file_delivery_corrupt", "The encrypted file is unavailable", 410) from None
    if not isinstance(payload, dict):
        raise ApiError("file_delivery_corrupt", "The encrypted file is unavailable", 410)
    return payload


def file_for_download(link: DeliveryLink) -> tuple[bytes, str]:
    payload = link_file_payload(link)
    if payload is None:
        raise ApiError("file_delivery_missing", "The encrypted file is unavailable", 410)
    return file_delivery.ciphertext_bytes(payload)




def link_results(link: DeliveryLink) -> list[str]:
    if not link.result_enc:
        return []
    return list(json.loads(crypto.decrypt(link.result_enc)))


def append_result(link_id: int, text: str) -> None:
    link = db.session.scalar(db.select(DeliveryLink).where(DeliveryLink.id == link_id).with_for_update())
    if link is None:
        return
    results = link_results(link)
    results.append(text[:MAX_RESULT_CHARS])
    link.result_enc = crypto.encrypt(json.dumps(results))


def action_progress(link: DeliveryLink) -> dict[str, int]:
    rows = db.session.execute(db.select(Job.status, db.func.count(Job.id))
                              .where(Job.idempotency_key.like(f"delivery:{link.id}:action:%")).group_by(Job.status)).all()
    counts = {status: int(n) for status, n in rows}
    return {"pending": counts.get("queued", 0) + counts.get("running", 0),
            "done": counts.get("succeeded", 0), "failed": counts.get("failed", 0) + counts.get("cancelled", 0)}


def revoke(link: DeliveryLink) -> None:
    # Lock the order before changing its link, in the same order as fulfillment and reissue.
    db.session.scalar(db.select(Order.id).where(Order.delivery_link_id == link.id).with_for_update())
    # token_enc="" : a revoked link can never be used again, so stop keeping its token at all.
    if not _transition(link.id, RELEASABLE, status="revoked", token_enc="", file_enc=""):
        raise ApiError("not_revocable", "Only active links can be revoked", 409)
    if not _release_item(link):
        _mark_delivery_lapsed(link.id, "delivery_revoked")
    audit.record("link.revoked", "delivery_link", link.id)
    db.session.commit()
    db.session.refresh(link)


def extend(link: DeliveryLink, hours: int) -> None:
    if not 1 <= hours <= 24 * 90:
        raise _invalid("hours", "too_large" if hours > 1 else "too_small")
    expires = now() + timedelta(hours=hours)
    if not _transition(link.id, ("active", "delivered"), expires_at=expires):
        raise ApiError("not_extendable", "Only active or delivered links can be extended", 409)
    audit.record("link.extended", "delivery_link", link.id, {"expires_at": expires.isoformat()})
    db.session.commit()
    db.session.refresh(link)


# ── Maintenance (scheduled jobs) ─────────────────────────────────────────────
def expire_due() -> int:
    due = (DeliveryLink.status == "active", DeliveryLink.expires_at <= now())
    # Skip busy orders first, then lock their links and due links with no order.
    order_link_ids = db.session.scalars(db.select(DeliveryLink.id).join(Order, Order.delivery_link_id == DeliveryLink.id)
                                        .where(*due).with_for_update(of=Order, skip_locked=True)).all()
    belongs_to_order = db.exists().where(Order.delivery_link_id == DeliveryLink.id)
    links = db.session.scalars(db.select(DeliveryLink).where(
        *due, or_(~belongs_to_order, DeliveryLink.id.in_(order_link_ids)))
                               .with_for_update(skip_locked=True)).all()
    for link in links:
        if _transition(link.id, RELEASABLE, status="expired", token_enc="", file_enc=""):
            if not _release_item(link):
                _mark_delivery_lapsed(link.id, "delivery_expired")
            audit.record("link.expired", "delivery_link", link.id, actor_label="system")
    db.session.commit()
    return len(links)


def purge_delivered() -> dict[str, int]:
    """Remove delivered secrets after the retention period; metadata and audit stay."""
    current = now()
    days = int(_setting("retention.delivered_secret_days", 14))
    items = db.session.execute(db.update(StockItem).where(StockItem.status == "delivered", StockItem.payload_enc != "",
                                                          StockItem.purge_after <= current)
                               .values(payload_enc="").execution_options(synchronize_session=False)).rowcount  # type: ignore[attr-defined]
    links = db.session.execute(db.update(DeliveryLink)
                               .where(or_(DeliveryLink.result_enc != "", DeliveryLink.token_enc != "",
                                          DeliveryLink.file_enc != ""),
                                      DeliveryLink.delivered_at <= current - timedelta(days=days))
                               .values(result_enc="", token_enc="", file_enc="")
                               .execution_options(synchronize_session=False)).rowcount  # type: ignore[attr-defined]
    db.session.commit()
    return {"stock_items": int(items or 0), "links": int(links or 0)}


def _user_id() -> int | None:
    from flask_login import current_user

    try:
        return current_user.id if current_user.is_authenticated else None
    except Exception:
        return None
