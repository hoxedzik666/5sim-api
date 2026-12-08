"""Login rate limit backed by the panel's own `<schema>.auth_throttle` table.

The panels have no writable Redis (the WAF panel's Redis user may only read the config key, the
infra admin has none), so attempts are counted in Postgres with one atomic upsert per key. Keys are
SHA-256 hashes, so the table holds no e-mail addresses or client IPs. Counting happens before the
credential check, so parallel attempts cannot exceed the limit.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta

import sqlalchemy as sa
from flask import current_app

from panels.common import migration_ops, runtime
from panels.common.extensions import db
from panels.common.models import utcnow

_UPSERT_SQL = """
INSERT INTO {schema}.auth_throttle AS t (key, count, reset_at)
VALUES (:k, 1, :reset)
ON CONFLICT (key) DO UPDATE SET
    count = CASE WHEN t.reset_at <= :now THEN 1 ELSE t.count + 1 END,
    reset_at = CASE WHEN t.reset_at <= :now THEN :reset ELSE t.reset_at END
RETURNING count
"""

def _key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()[:64]


def hit(raw_key: str, limit: int, window_s: int) -> bool:
    """Count one attempt; True while the count is within `limit` for the current window."""
    table = runtime.models().Throttle.__table__
    now = utcnow()
    reset = now + timedelta(seconds=window_s)
    # The schema name is a code constant from the model, quoted as an identifier; values are bound.
    schema = migration_ops.ident(table.schema)
    stmt = sa.text(_UPSERT_SQL.replace("{schema}", schema))
    count = db.session.execute(stmt, {"k": _key(raw_key), "reset": reset, "now": now}).scalar_one()
    db.session.commit()
    return int(count) <= limit


def clear(*raw_keys: str) -> None:
    table = runtime.models().Throttle.__table__
    db.session.execute(sa.delete(table).where(table.c.key.in_([_key(k) for k in raw_keys])))
    db.session.commit()


def login_allowed(account: str, ip: str) -> bool:
    cfg = current_app.config
    account_ok = hit(f"acct:{account}", cfg["PANEL_LOGIN_MAX_ATTEMPTS"], cfg["PANEL_LOGIN_WINDOW_S"])
    ip_ok = hit(f"ip:{ip}", cfg["PANEL_LOGIN_IP_MAX_ATTEMPTS"], cfg["PANEL_LOGIN_WINDOW_S"])
    return account_ok and ip_ok
