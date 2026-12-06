"""Session files on disk for Telegram account import and backup (ADR-011).

The canonical store for a session stays `StockItem.payload_enc` (Fernet). Next to it, a successful
manual login or generator run writes a **backup file** into `SESSIONS_DIR` whose payload is
Fernet-encrypted as well (`write_session_file`); its filename is recorded in `StockItem.meta`.
A session string never reaches a file in plaintext, the application log or an API response.

File formats read by `read_session_file`:
- new (written here):  {"v": 1, "enc": "<Fernet(JSON)>"} — the JSON inside holds phone/session/saved_at
- old (legacy tools):  {"phone": ..., "session": ..., "saved_at": ...} in plaintext

Path handling: every operator-supplied path is resolved with `os.path.realpath` (which collapses
`..` and follows symlinks) and must stay inside `SESSIONS_DIR`, so a symlink planted in the folder
cannot read files elsewhere on the server. Only filenames (never server paths) leave this module
towards the browser.
"""
from __future__ import annotations

import json
import os
import re
import secrets as pysecrets
from datetime import datetime, timezone
from typing import Any

from app.common import crypto
from app.common.errors import ApiError

MAX_FILES = 200
MAX_FILE_BYTES = 256 * 1024
FILE_VERSION = 1


def _invalid(code: str, status: int = 422) -> ApiError:
    return ApiError(code, "Invalid session file", status, fields={"session_path": code})


def sessions_dir(cfg: dict) -> str:
    """Absolute, existing SESSIONS_DIR (created on demand with mode 0700)."""
    path = str(cfg.get("SESSIONS_DIR") or "")
    if not path:
        raise _invalid("sessions_dir_not_configured", 500)
    if not os.path.isdir(path):
        try:
            os.makedirs(path, mode=0o700, exist_ok=True)
            os.chmod(path, 0o700)  # makedirs' mode is masked by umask; 0700 is owner-only
        except OSError as exc:
            raise _invalid("sessions_dir_unavailable", 500) from exc
    return os.path.realpath(path)


def resolve(value: str, cfg: dict) -> str:
    """Validate an operator-supplied path or filename and return the real path inside SESSIONS_DIR."""
    raw = (value or "").strip()
    if not raw:
        raise _invalid("required")
    if "\x00" in raw:
        raise _invalid("bad_path")
    base = sessions_dir(cfg)
    candidate = raw if os.path.isabs(raw) else os.path.join(base, raw)
    real = os.path.realpath(candidate)
    if not real.startswith(base + os.sep):
        raise _invalid("outside_sessions_dir", 403)
    if not os.path.isfile(real):
        raise _invalid("not_a_file", 404)
    return real


def write_session_file(cfg: dict, phone: str, session_string: str) -> str:
    """Write one encrypted backup session file and return its filename (never a path).

    The payload is Fernet-encrypted, so the file is useless without `APP_ENCRYPTION_KEY`. Raises
    on any filesystem problem; callers treat the backup as best effort and keep the stock item.
    """
    base = sessions_dir(cfg)
    tail = re.sub(r"\D", "", phone or "")[-4:] or "unknown"
    stamp = datetime.now(timezone.utc)
    name = f"tg-{tail}-{stamp.strftime('%Y%m%dT%H%M%SZ')}-{pysecrets.token_hex(3)}.json"
    body = json.dumps({
        "v": FILE_VERSION,
        "enc": crypto.encrypt(json.dumps({"phone": phone, "session": session_string,
                                          "saved_at": stamp.isoformat()})),
    })
    path = os.path.join(base, name)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(body)
    return name


def _decode(data: dict[str, Any]) -> dict[str, Any]:
    """Unwrap the encrypted envelope, or pass a legacy plaintext document through unchanged."""
    if not data.get("enc"):
        return data
    try:
        inner = json.loads(crypto.decrypt(str(data["enc"])))
    except Exception as exc:  # wrong key, tampered or truncated file
        raise _invalid("unreadable") from exc
    if not isinstance(inner, dict):
        raise _invalid("invalid_format")
    return inner


def read_session_file(path: str) -> dict[str, Any]:
    """Read a session file in either format.

    Returns {"phone": str, "session": str, "saved_at": str|None}.
    """
    if os.path.getsize(path) > MAX_FILE_BYTES:
        raise _invalid("file_too_large")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise _invalid("unreadable") from exc
    if not isinstance(data, dict):
        raise _invalid("invalid_format")
    data = _decode(data)
    session = str(data.get("session") or "").strip()
    if not session:
        raise _invalid("no_session")
    return {
        "phone": str(data.get("phone") or "").strip(),
        "session": session,
        "saved_at": str(data.get("saved_at")) if data.get("saved_at") else None,
    }


def list_files(cfg: dict) -> list[dict[str, Any]]:
    """List `*.json` session files: filename, declared phone and save time. No paths, no sessions."""
    base = sessions_dir(cfg)
    items: list[dict[str, Any]] = []
    for name in sorted(os.listdir(base)):
        if not name.endswith(".json"):
            continue
        path = os.path.join(base, name)
        if os.path.realpath(path) != path or not os.path.isfile(path):
            continue  # symlink or special file: not offered for import
        entry: dict[str, Any] = {"filename": name, "phone": "", "saved_at": None}
        try:
            data = read_session_file(path)
        except ApiError:
            entry["readable"] = False
        else:
            entry.update({"phone": data["phone"], "saved_at": data["saved_at"], "readable": True})
        items.append(entry)
        if len(items) >= MAX_FILES:
            break
    return items


# ── Secret handoff to the import job ─────────────────────────────────────────
# A pasted session string and a 2FA password must never reach `jobs.params`: that column is
# rendered as JSON on the job page to anyone with `view`. They travel through Redis instead,
# read once by the job and expired shortly after.
IMPORT_TTL = 900


def import_key(job_id: int) -> str:
    return f"tg:import:{job_id}"


def stash_import(r: Any, job_id: int, payload: dict[str, str]) -> None:
    r.setex(import_key(job_id), IMPORT_TTL, json.dumps(payload))


def take_import(r: Any, job_id: int) -> dict[str, str]:
    raw = r.get(import_key(job_id))
    if raw is None:
        return {}
    r.delete(import_key(job_id))
    if isinstance(raw, bytes):
        raw = raw.decode()
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, dict) else {}
