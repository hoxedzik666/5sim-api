"""Grants for schema `waf` (contract section 3), applied by `python -m panels.migrate` after every
upgrade, only for roles that exist (created by `infra/waf-db/initdb/10-roles.sh`).

Deviations from the letter of section 3, required by the contract's own behaviour (to be recorded in
INFRA_V2_CONTRACTS.md by its owner):
- `waf_publisher` INSERTs into `published_snapshots` (the serial must be stored in the database).
- `event_sink` has SELECT on its three tables and UPDATE on `payloads`: PostgreSQL requires SELECT
  for `DELETE/UPDATE ... WHERE` and for `INSERT ... ON CONFLICT DO UPDATE`, and payload entries are
  re-pushed with new counts (section 4), which is an upsert; retention also clears payload excerpts.
"""

from __future__ import annotations

from panels.common.migration_ops import table_grants

SCHEMA = "waf"
_SEQ = "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {schema} TO {role}"

GRANTS: dict[str, list[str]] = {
    "waf_panel": [
        *table_grants(["users", "auth_throttle", "stepup_grants"], "SELECT, INSERT, UPDATE, DELETE"),
        *table_grants(["audit_events", "config_versions", "publish_requests"], "SELECT, INSERT"),
        *table_grants(["published_snapshots", "events", "payloads", "ip_reputation"], "SELECT"),
        _SEQ,
    ],
    "waf_publisher": [
        *table_grants(["config_versions", "publish_requests", "published_snapshots"], "SELECT"),
        "GRANT UPDATE (status, processed_at, serial, error_code) ON {schema}.publish_requests TO {role}",
        *table_grants(["published_snapshots", "audit_events"], "INSERT"),
        # SQLAlchemy inserts with RETURNING id: the returned column needs SELECT (only that column).
        "GRANT SELECT (id) ON {schema}.audit_events TO {role}",
        _SEQ,
    ],
    "event_sink": [
        *table_grants(["events"], "SELECT, INSERT, DELETE"),
        "GRANT UPDATE (client_ip) ON {schema}.events TO {role}",
        *table_grants(["payloads", "ip_reputation"], "SELECT, INSERT, UPDATE, DELETE"),
        _SEQ,
    ],
}
