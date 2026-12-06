import re
from typing import Any

from flask import g, has_request_context, request
from flask_login import current_user

from app.extensions import db
from app.models import AuditEvent

_SECRET_KEY_RE = re.compile(r"(secret|token|password|passwd|api[_-]?key|hash|session|otp|code|cookie|auth)", re.I)
_MAX_VALUE = 200


def _scrub(details: dict[str, Any] | None) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for key, value in (details or {}).items():
        if _SECRET_KEY_RE.search(str(key)):
            continue
        if isinstance(value, (int, float, bool)) or value is None:
            clean[key] = value
        elif isinstance(value, (list, tuple)):
            clean[key] = [str(v)[:_MAX_VALUE] for v in list(value)[:20]]
        else:
            clean[key] = str(value)[:_MAX_VALUE]
    return clean


def record(
    action: str,
    target_type: str = "",
    target_id: Any = "",
    details: dict[str, Any] | None = None,
    actor: Any = None,
    actor_label: str | None = None,
) -> AuditEvent:
    """Add an audit event to the current transaction (caller commits)."""
    if actor is None and has_request_context() and getattr(current_user, "is_authenticated", False):
        actor = current_user
    event = AuditEvent(
        actor_id=getattr(actor, "id", None),
        actor_label=actor_label or getattr(actor, "email", None) or "system",
        action=action,
        target_type=target_type,
        target_id=str(target_id or ""),
        ip=(request.remote_addr or "")[:64] if has_request_context() else "",
        request_id=(g.get("request_id", "") if has_request_context() else ""),
        details=_scrub(details),
    )
    db.session.add(event)
    return event


def changed_fields(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    return sorted(k for k in after if before.get(k) != after.get(k))
