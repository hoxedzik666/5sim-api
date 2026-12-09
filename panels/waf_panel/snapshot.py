"""Config snapshot bytes, Ed25519 envelope and verification (INFRA_V2_CONTRACTS section 5)."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from panels.waf_panel.configdoc import SETTINGS_DEFAULTS

REDIS_KEY = "waf:config:current"
ENVELOPE_VERSION = 1
VALIDITY_S = 72 * 3600
RESIGN_AFTER_S = 24 * 3600
MAX_FUTURE_S = 300


class SnapshotError(ValueError):
    pass


def canonical_json(obj: Any) -> bytes:
    """Sorted keys, separators `,` `:`, ASCII-only (a subset of UTF-8) — the signed byte format."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("utf-8")


def build_snapshot(doc: dict[str, Any], *, serial: int, issued_at: int, key_id: str, version_label: str) -> dict[str, Any]:
    apps = copy.deepcopy(doc["apps"])
    apps["version"] = version_label[:64]
    settings = {**SETTINGS_DEFAULTS, **copy.deepcopy(doc.get("settings") or {})}
    settings = {k: settings[k] for k in SETTINGS_DEFAULTS}  # unknown fields are rejected by the gateway
    return {
        "serial": int(serial),
        "issued_at": int(issued_at),
        "expires_at": int(issued_at) + VALIDITY_S,
        "key_id": key_id,
        "apps": apps,
        "rules": copy.deepcopy(doc.get("rules")),
        "settings": settings,
    }


def sign(snapshot: dict[str, Any], private_key: Ed25519PrivateKey, key_id: str) -> tuple[bytes, bytes]:
    """Returns (envelope bytes for Redis, snapshot bytes)."""
    if snapshot.get("key_id") != key_id:
        raise SnapshotError("snapshot key_id differs from the signing key id")
    body = canonical_json(snapshot)
    signature = private_key.sign(body)
    envelope = {
        "v": ENVELOPE_VERSION,
        "key_id": key_id,
        "snapshot_b64": base64.b64encode(body).decode("ascii"),
        "sig_b64": base64.b64encode(signature).decode("ascii"),
    }
    return canonical_json(envelope), body


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_private_key(pem: str | bytes) -> Ed25519PrivateKey:
    data = pem.encode() if isinstance(pem, str) else pem
    try:
        key = serialization.load_pem_private_key(data, password=None)
    except (ValueError, TypeError):
        raise SnapshotError("SIGNING_KEY_FILE is not an unencrypted PKCS#8 PEM private key") from None
    if not isinstance(key, Ed25519PrivateKey):
        raise SnapshotError("SIGNING_KEY_FILE is not an Ed25519 key")
    return key


def public_key_line(public_key: Ed25519PublicKey) -> str:
    """`waf/keys/<key_id>.pub` format: base64 of the raw 32-byte public key."""
    raw = public_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")


def parse_public_key_line(line: str) -> Ed25519PublicKey:
    raw = base64.b64decode(line.strip(), validate=True)
    if len(raw) != 32:
        raise SnapshotError("public key must be 32 raw bytes")
    return Ed25519PublicKey.from_public_bytes(raw)


def read_envelope_serial(envelope: bytes | str | None) -> int | None:
    """Serial of an envelope already in Redis, without verifying (used only as a monotonic floor)."""
    if not envelope:
        return None
    try:
        env = json.loads(envelope)
        snap = json.loads(base64.b64decode(env["snapshot_b64"], validate=True))
        serial = snap["serial"]
        return serial if isinstance(serial, int) and not isinstance(serial, bool) else None
    except (ValueError, KeyError, TypeError):
        return None


def read_envelope_identity(envelope: bytes | str | None) -> tuple[int | None, str | None, str | None]:
    """(serial, envelope key_id, sha256 of the snapshot bytes) of an envelope in Redis, unverified.

    The publisher compares all three with its last published snapshot: an envelope that keeps the
    current serial but carries another body or key id was not written by it and is restored."""
    if not envelope:
        return None, None, None
    try:
        env = json.loads(envelope)
        body = base64.b64decode(env["snapshot_b64"], validate=True)
        key_id = env.get("key_id")
        serial = json.loads(body).get("serial")
    except (ValueError, KeyError, TypeError, AttributeError):
        return None, None, None
    if not isinstance(serial, int) or isinstance(serial, bool):
        serial = None
    return serial, key_id if isinstance(key_id, str) else None, sha256_hex(body)


def verify_envelope(envelope: bytes | str, public_keys: dict[str, Ed25519PublicKey], now: int,
                    last_serial: int = 0, min_serial: int = 0) -> dict[str, Any]:
    """The gateway's checks in Python (tests and the panel's status page)."""
    try:
        env = json.loads(envelope)
    except ValueError:
        raise SnapshotError("envelope_json") from None
    if not isinstance(env, dict) or env.get("v") != ENVELOPE_VERSION or set(env) != {"v", "key_id", "snapshot_b64", "sig_b64"}:
        raise SnapshotError("envelope_shape")
    key = public_keys.get(env["key_id"])
    if key is None:
        raise SnapshotError("unknown_key")
    try:
        body = base64.b64decode(env["snapshot_b64"], validate=True)
        sig = base64.b64decode(env["sig_b64"], validate=True)
        key.verify(sig, body)  # before parsing the snapshot
    except (ValueError, InvalidSignature):
        raise SnapshotError("bad_signature") from None
    snap = json.loads(body)
    if snap.get("key_id") != env["key_id"]:
        raise SnapshotError("key_id_mismatch")
    if snap["serial"] <= last_serial or snap["serial"] < min_serial:
        raise SnapshotError("old_serial")
    if snap["issued_at"] > now + MAX_FUTURE_S:
        raise SnapshotError("future")
    if snap["expires_at"] <= now:
        raise SnapshotError("expired")
    return snap
