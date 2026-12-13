"""Client Hub (stage 7, ADR-012): the public catalogue, the contact section and the owner's public PGP key.

Read-only by design. The shop lists products the owner marked `shop_visible` (and active), says only
whether each is available (never how many), and links to the product's XMRBazaar offer when the
owner set one. There is no account, no cart and no payment here: XMRBazaar handles the order and
its escrow (`.docs/xmrbazaar-integration-assessment.md` §3); the hub never calls XMRBazaar.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlparse

from app.extensions import db
from app.models import Product, StockItem
from app.services import delivery

#: Product kinds the public catalogue may list. Telegram account listing follows ADR-011; file
#: products use per-link PGP encryption to the buyer's public key.
SHOP_KINDS = ("secret_bundle", "action_only", "telegram_account", "file")
#: Of those, the kinds whose availability depends on stock; `action_only` sells without stock.
STOCKED_KINDS = ("secret_bundle", "telegram_account", "file")
_ARMOR = re.compile(
    r"-----BEGIN PGP PUBLIC KEY BLOCK-----\n(?P<body>.+?)\n-----END PGP PUBLIC KEY BLOCK-----", re.S)
_HANDLE = re.compile(r"^@([A-Za-z0-9_]{4,32})$")
CONTACT_SCHEMES = ("https", "http", "mailto", "xmpp")
MAX_CONTACT_LINES = 12


# ── Catalogue ───────────────────────────────────────────────────────────────
def catalog() -> list[dict[str, Any]]:
    """Visible, active products with an availability flag: two queries whatever the catalogue size."""
    products = db.session.scalars(
        db.select(Product).where(Product.shop_visible.is_(True), Product.is_active.is_(True),
                                 Product.kind.in_(SHOP_KINDS))
        .order_by(Product.name, Product.id)).all()
    stocked = [p.id for p in products if p.kind in STOCKED_KINDS]
    in_stock: set[int] = set()
    if stocked:
        in_stock = set(db.session.scalars(
            db.select(StockItem.product_id).where(StockItem.product_id.in_(stocked), StockItem.status == "available")
            .group_by(StockItem.product_id)).all())
    return [{"product": p, "available": p.kind not in STOCKED_KINDS or p.id in in_stock,
             "offer_url": p.offer_url if is_offer_url(p.offer_url) else ""} for p in products]


def is_offer_url(value: str | None) -> bool:
    """Only absolute https links leave the shop; anything else is treated as "no offer link"."""
    parsed = urlparse(value or "")
    return parsed.scheme == "https" and bool(parsed.netloc) and not (parsed.username or parsed.password)


def settings() -> dict[str, str]:
    """The owner's shop texts (Settings → Shop), each a plain string ("" when never saved)."""
    keys = ("shop.title", "shop.intro", "shop.contact_links", "shop.pgp_public_key")
    return {key: str(delivery.setting(key, "") or "") for key in keys}


# ── Contact ─────────────────────────────────────────────────────────────────
def contact_links(text: str) -> list[dict[str, str]]:
    """Parse "Label | value" lines into contact entries.

    `value` becomes a link only for the schemes in CONTACT_SCHEMES or a Telegram "@handle"
    (→ https://t.me/handle); anything else is shown as plain text, never as a link.
    """
    entries: list[dict[str, str]] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        label, sep, value = line.partition("|")
        label, value = (label.strip(), value.strip()) if sep else ("", line)
        if not value:
            continue
        href = ""
        handle = _HANDLE.match(value)
        if handle:
            href = f"https://t.me/{handle.group(1)}"
        else:
            parsed = urlparse(value)
            if parsed.scheme in CONTACT_SCHEMES and (parsed.netloc or parsed.scheme in ("mailto", "xmpp")) \
                    and not (parsed.username or parsed.password):
                href = value
        shown = value.split(":", 1)[1] if href and href.startswith(("mailto:", "xmpp:")) else value
        entries.append({"label": label[:60], "value": shown[:200], "href": href})
        if len(entries) == MAX_CONTACT_LINES:
            break
    return entries


# ── Public PGP key ──────────────────────────────────────────────────────────
def normalize_key(text: str | None) -> str:
    return (text or "").strip().replace("\r\n", "\n").replace("\r", "\n")


def pgp_public_key_info(text: str | None) -> dict[str, str]:
    """Check an ASCII-armoured PGP **public** key and return {"fingerprint": "ABCD 1234 …"}.

    Raises ValueError with an i18n error code: `pgp_private_key` (a secret key must never be stored
    here), `invalid_pgp_key` (not one armoured public key block). The fingerprint is computed for
    version 4 and 6 keys (RFC 4880 §12.2, RFC 9580 §5.5.4); other versions give an empty fingerprint.
    """
    key = normalize_key(text)
    if "PRIVATE KEY BLOCK" in key:
        raise ValueError("pgp_private_key")
    match = _ARMOR.fullmatch(key)
    if match is None:
        raise ValueError("invalid_pgp_key")
    lines = match.group("body").split("\n")
    if "" in lines:  # armour headers ("Comment: …") end at the first blank line
        lines = lines[lines.index("") + 1:]
    data_lines = [line.strip() for line in lines if line.strip() and not line.startswith("=")]
    try:
        data = base64.b64decode("".join(data_lines), validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("invalid_pgp_key") from None
    try:
        packets = list(_packets(data))
    except IndexError:  # a length that runs past the end of the data
        raise ValueError("invalid_pgp_key") from None
    if any(tag in (5, 7) for tag, _ in packets):  # a secret key or secret subkey anywhere in the block
        raise ValueError("pgp_private_key")
    tag, body = packets[0]
    if tag != 6 or not body:
        raise ValueError("invalid_pgp_key")
    return {"fingerprint": _fingerprint(body)}


def _packets(data: bytes) -> Iterator[tuple[int, bytes]]:
    """Every (tag, body) of the block: a secret packet hidden after the public key must be seen too."""
    pos = 0
    while pos < len(data):
        tag, body, pos = _packet_at(data, pos)
        yield tag, body
    if pos == 0:
        raise ValueError("invalid_pgp_key")


def _packet_at(data: bytes, pos: int) -> tuple[int, bytes, int]:
    if len(data) - pos < 2 or not data[pos] & 0x80:
        raise ValueError("invalid_pgp_key")
    head = data[pos]
    pos += 1
    if head & 0x40:  # new format
        tag = head & 0x3F
        first = data[pos]
        pos += 1
        if first < 192:
            length = first
        elif first < 224:
            length = ((first - 192) << 8) + data[pos] + 192
            pos += 1
        elif first == 255:
            length = int.from_bytes(data[pos:pos + 4], "big")
            pos += 4
        else:  # partial body lengths never appear on a key packet
            raise ValueError("invalid_pgp_key")
    else:  # old format
        tag = (head >> 2) & 0x0F
        size = {0: 1, 1: 2, 2: 4}.get(head & 0x03)
        if size is None:
            raise ValueError("invalid_pgp_key")
        length = int.from_bytes(data[pos:pos + size], "big")
        pos += size
    body = data[pos:pos + length]
    if len(body) != length:
        raise ValueError("invalid_pgp_key")
    return tag, body, pos + length


def _fingerprint(body: bytes) -> str:
    version = body[0]
    if version == 4:
        digest = hashlib.sha1(b"\x99" + len(body).to_bytes(2, "big") + body, usedforsecurity=False).hexdigest()
    elif version == 6:
        digest = hashlib.sha256(b"\x9b" + len(body).to_bytes(4, "big") + body).hexdigest()
    else:
        return ""
    digest = digest.upper()
    return " ".join(digest[i:i + 4] for i in range(0, len(digest), 4))
