"""Read the host status files written by infra/host/platform-status.sh (contract section 6).

Only three fixed file names are read from HOST_STATUS_DIR; nothing from a request ever becomes a
path. Symlinks are not followed, non-regular files and files over the size cap are ignored, and the
JSON is rebuilt from an allow-list of fields so an unexpected field (for example key material added
by mistake on the host) is never forwarded. Missing or invalid -> None (JSON null).
"""

from __future__ import annotations

import json
import logging
import os
import stat
from collections.abc import Callable
from typing import Any

log = logging.getLogger("panels.infra_status")

HOST_FILE_MAX_BYTES = 256 * 1024
MAX_ENTRIES = 1000
_STR_CAP = 256

HOST_FILES = ("wireguard", "backups", "certs")


def _no_nan(value: str) -> Any:
    raise ValueError("non-finite number")


def _read_capped(path: str) -> bytes | None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        log.warning("host_status unreadable file=%s reason=%s", os.path.basename(path), type(exc).__name__)
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            log.warning("host_status not_regular file=%s", os.path.basename(path))
            return None
        if info.st_size > HOST_FILE_MAX_BYTES:
            log.warning("host_status too_large file=%s", os.path.basename(path))
            return None
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 64 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > HOST_FILE_MAX_BYTES:
                log.warning("host_status too_large file=%s", os.path.basename(path))
                return None
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError as exc:
        log.warning("host_status unreadable file=%s reason=%s", os.path.basename(path), type(exc).__name__)
        return None
    finally:
        os.close(fd)


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _str(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = "".join(ch for ch in value if ch.isprintable())
    return cleaned[:_STR_CAP]


def _entries(value: Any, build: Callable[[dict[str, Any]], dict[str, Any]]) -> list[dict[str, Any]] | None:
    if not isinstance(value, list):
        return None
    return [build(item) for item in value[:MAX_ENTRIES] if isinstance(item, dict)]


def _wireguard(doc: dict[str, Any]) -> dict[str, Any] | None:
    peers = _entries(
        doc.get("peers"),
        lambda p: {
            "name": _str(p.get("name")),
            "public_key": _str(p.get("public_key")),
            "latest_handshake": _int(p.get("latest_handshake")),
            "rx": _int(p.get("rx")),
            "tx": _int(p.get("tx")),
        },
    )
    if peers is None:
        return None
    return {"generated_at": _int(doc.get("generated_at")), "peers": peers}


_SNAPSHOT_CHARS = frozenset("0123456789abcdef")


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value < 0:
        return None
    if isinstance(value, float) and value == float("inf"):
        return None
    return value


def _bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _snapshot(value: Any) -> str | None:
    if isinstance(value, str) and 8 <= len(value) <= 64 and set(value) <= _SNAPSHOT_CHARS:
        return value
    return None


def _offsite(value: Any) -> dict[str, Any] | None:
    """Off-site (restic) backup state, D10: times, ok flags, snapshot id and a short error code only."""
    if not isinstance(value, dict):
        return None
    error = _str(value.get("last_run_error"))
    return {
        "last_backup_ok": _int(value.get("last_backup_ok")),
        "last_offsite_ok": _int(value.get("last_offsite_ok")),
        "last_offsite_snapshot": _snapshot(value.get("last_offsite_snapshot")),
        "last_check_ok": _int(value.get("last_check_ok")),
        "last_restore_ok": _bool(value.get("last_restore_ok")),
        "last_restore_test": _int(value.get("last_restore_test")),
        "last_restore_duration_s": _num(value.get("last_restore_duration_s")),
        "last_run_ok": _bool(value.get("last_run_ok")),
        "last_run_finished_at": _int(value.get("last_run_finished_at")),
        "last_run_error": error[:120] if error else None,
    }


def _backups(doc: dict[str, Any]) -> dict[str, Any] | None:
    backups = _entries(
        doc.get("backups"),
        lambda b: {
            "database": _str(b.get("database")),
            "file": _str(b.get("file")),
            "size": _int(b.get("size")),
            "mtime": _int(b.get("mtime")),
        },
    )
    if backups is None:
        return None
    return {
        "generated_at": _int(doc.get("generated_at")),
        "backups": backups,
        "last_restore_test": _int(doc.get("last_restore_test")),
        "offsite": _offsite(doc.get("offsite")),
    }


def _certs(doc: dict[str, Any]) -> dict[str, Any] | None:
    certs = _entries(
        doc.get("certs"),
        lambda c: {
            "name": _str(c.get("name")),
            "subject": _str(c.get("subject")),
            "not_after": _int(c.get("not_after")),
        },
    )
    if certs is None:
        return None
    return {"generated_at": _int(doc.get("generated_at")), "certs": certs}


_BUILDERS: dict[str, Callable[[dict[str, Any]], dict[str, Any] | None]] = {
    "wireguard": _wireguard,
    "backups": _backups,
    "certs": _certs,
}


def read_host_file(directory: str, kind: str) -> dict[str, Any] | None:
    builder = _BUILDERS[kind]  # kind is one of HOST_FILES, never request data
    raw = _read_capped(os.path.join(directory, f"{kind}.json"))
    if raw is None:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"), parse_constant=_no_nan)
    except (UnicodeDecodeError, ValueError, RecursionError):
        log.warning("host_status invalid_json file=%s.json", kind)
        return None
    if not isinstance(doc, dict):
        log.warning("host_status invalid_shape file=%s.json", kind)
        return None
    result = builder(doc)
    if result is None:
        log.warning("host_status invalid_shape file=%s.json", kind)
    return result


def host_status(directory: str) -> dict[str, Any]:
    return {kind: read_host_file(directory, kind) for kind in HOST_FILES}
