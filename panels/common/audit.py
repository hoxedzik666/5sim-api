"""Append-only audit log: `record(action, target, before, after)`.

Adds a row to the panel's `<schema>.audit_events` in the current transaction (the caller commits).
Every row carries the actor, the client-certificate CN forwarded by the mgmt-gateway, the gateway
request id and the client address. `before`/`after` are scrubbed: keys that look like secrets are
dropped, strings are capped, nesting is bounded. The table rejects UPDATE/DELETE/TRUNCATE.
"""

from __future__ import annotations

import re
from typing import Any

from flask import g, has_request_context, request
from flask_login import current_user

from panels.common import runtime
from panels.common.extensions import db

_SECRET_KEY_RE = re.compile(
    r"(secret|token|password|passwd|api[_-]?key|hash|session|otp|totp|code|cookie|auth|excerpt|seed|pem)", re.I
)
_MAX_STR = 300
_MAX_ITEMS = 50
_MAX_DEPTH = 4


def scrub(value: Any, depth: int = 0) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if depth >= _MAX_DEPTH:
        return "…"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for i, (k, v) in enumerate(value.items()):
            if i >= _MAX_ITEMS:
                out["…"] = f"{len(value) - _MAX_ITEMS} more"
                break
            key = str(k)[:80]
            if _SECRET_KEY_RE.search(key):
                continue
            out[key] = scrub(v, depth + 1)
        return out
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        out_list = [scrub(v, depth + 1) for v in items[:_MAX_ITEMS]]
        if len(items) > _MAX_ITEMS:
            out_list.append(f"… {len(items) - _MAX_ITEMS} more")
        return out_list
    return str(value)[:_MAX_STR]


def request_meta() -> dict[str, str]:
    if not has_request_context():
        return {"request_id": "", "ip": "", "client_cert_cn": ""}
    return {
        "request_id": str(g.get("request_id", ""))[:64],
        "ip": (request.remote_addr or "")[:64],
        "client_cert_cn": str(g.get("client_cert_cn") or "")[:128],
    }


def record(
    action: str,
    target: str = "",
    before: Any = None,
    after: Any = None,
    *,
    actor: Any = None,
    actor_label: str | None = None,
) -> Any:
    """Add an audit event to the current transaction (caller commits)."""
    if actor is None and has_request_context() and getattr(current_user, "is_authenticated", False):
        actor = current_user
    meta = request_meta()
    event = runtime.models().AuditEvent(
        actor_id=getattr(actor, "id", None),
        actor_label=(actor_label or getattr(actor, "email", None) or "system")[:254],
        action=action[:64],
        target=str(target or "")[:200],
        before=scrub(before),
        after=scrub(after),
        client_cert_cn=meta["client_cert_cn"] or None,
        request_id=meta["request_id"],
        ip=meta["ip"],
    )
    db.session.add(event)
    return event
