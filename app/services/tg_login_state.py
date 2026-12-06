"""Progress state for an interactive Telegram login (ADR-011).

Two Redis keys per job:
  `tg:login:{job_id}`  JSON {stage, delivery, attempts, error, phone_tail, log: [{ts, level, msg}]}
  `tg:input:{job_id}`  JSON {type, value} — one operator answer, deleted as soon as the job reads it

Redis (not an in-process event) carries the operator's answer, so the web process and the worker
need no shared memory and an answer that arrives before the job starts waiting is not lost.

Invariants:
- Only the last 4 digits of the phone are stored (`phone_tail`); never the full number.
- Codes and 2FA passwords live only in `tg:input:*`, are read once and never written to the state
  document, the log, the database or the application log.
- Every TTL is at least as long as the wait window it covers.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any

from app.services.telegram import CODE_WAIT_S, MAX_CODE_ATTEMPTS, PASSWORD_WAIT_S

STAGES = ("queued", "sending_code", "awaiting_code", "signing_in", "awaiting_2fa", "done", "failed")
FINAL_STAGES = ("done", "failed")
# Everything that can appear as `error` or in a log line; the progress page has a label for each.
ERROR_CODES = ("code_invalid", "code_expired", "code_timeout", "password_timeout", "password_invalid",
               "flood_wait", "phone_banned", "phone_unoccupied", "login_failed", "save_failed")
EVENT_CODES = STAGES + ERROR_CODES
INPUT_KINDS = ("code", "password")
# Which answer each stage expects; anything else is rejected by the API.
STAGE_INPUT = {"awaiting_code": "code", "awaiting_2fa": "password"}

# The whole flow: code request + up to MAX_CODE_ATTEMPTS code waits + one password wait, with slack.
STATE_TTL = MAX_CODE_ATTEMPTS * CODE_WAIT_S + PASSWORD_WAIT_S + 300
INPUT_TTL = max(CODE_WAIT_S, PASSWORD_WAIT_S) + 60
LOG_MAX = 40
VALUE_MAX = 512


def state_key(job_id: int) -> str:
    return f"tg:login:{job_id}"


def input_key(job_id: int) -> str:
    return f"tg:input:{job_id}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read(r: Any, job_id: int) -> dict[str, Any] | None:
    raw = r.get(state_key(job_id))
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def start(r: Any, job_id: int, *, phone_tail: str) -> dict[str, Any]:
    """Create the state document for a queued login. `phone_tail` is the last 4 digits only."""
    doc: dict[str, Any] = {
        "stage": "queued",
        "delivery": None,
        "attempts": 0,
        "error": None,
        "phone_tail": phone_tail[-4:],
        "log": [],
        "updated_at": _now_iso(),
    }
    _append(doc, "queued")
    r.setex(state_key(job_id), STATE_TTL, json.dumps(doc))
    return doc


def _append(doc: dict[str, Any], msg: str, level: str = "info") -> None:
    log = doc.setdefault("log", [])
    log.append({"ts": _now_iso(), "level": level, "msg": msg})
    del log[:-LOG_MAX]


def set_stage(r: Any, job_id: int, stage: str, **data: Any) -> dict[str, Any]:
    """Merge a stage change into the state document and append one log line."""
    doc = read(r, job_id) or {"stage": "queued", "attempts": 0, "phone_tail": "", "log": []}
    doc["stage"] = stage
    if "delivery" in data and data["delivery"]:
        doc["delivery"] = data["delivery"]
    if "attempts" in data:
        doc["attempts"] = int(data.get("attempts") or 0)
    doc["error"] = data.get("error") or (doc.get("error") if stage == "failed" else None)
    doc["updated_at"] = _now_iso()
    if stage == "failed":
        _append(doc, doc.get("error") or "login_failed", "error")
    elif data.get("error"):
        _append(doc, str(data["error"]), "warning")
        _append(doc, stage)
    else:
        _append(doc, stage)
    ttl = STATE_TTL if stage not in FINAL_STAGES else 1800
    r.setex(state_key(job_id), ttl, json.dumps(doc))
    return doc


def put_input(r: Any, job_id: int, kind: str, value: str) -> None:
    """Store one operator answer. Never logged; read once by the waiting job."""
    r.setex(input_key(job_id), INPUT_TTL, json.dumps({"type": kind, "value": value}))


def take_input(r: Any, job_id: int, kind: str) -> str | None:
    """Pop the pending answer if it is of the expected kind. An answer of another kind is dropped."""
    raw = r.get(input_key(job_id))
    if not raw:
        return None
    r.delete(input_key(job_id))
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("type") != kind:
        return None
    value = str(data.get("value") or "").strip()
    return value or None


def wait_input(r: Any, job_id: int, kind: str, timeout: int, *, interval: float = 1.0) -> str | None:
    """Block until the operator answers `kind` or `timeout` seconds pass (runs in a worker thread)."""
    deadline = time.monotonic() + timeout
    while True:
        value = take_input(r, job_id, kind)
        if value:
            return value
        if time.monotonic() >= deadline:
            return None
        time.sleep(interval)


def awaiting(doc: dict[str, Any] | None) -> str | None:
    """The input kind the job is waiting for right now, or None."""
    if not doc:
        return None
    return STAGE_INPUT.get(str(doc.get("stage") or ""))
