"""Grants for schema `infra` (contract section 3: `infra_admin` gets everything it needs in `infra`
only), applied by `python -m panels.migrate` after every upgrade, only for roles that exist.

Narrower than "everything": the audit table stays SELECT/INSERT (it is append-only by trigger too)
and onboarding requests are never deleted (cancelled instead), so the role has no DELETE there.
"""

from __future__ import annotations

from panels.common.migration_ops import table_grants

SCHEMA = "infra"

GRANTS: dict[str, list[str]] = {
    "infra_admin": [
        *table_grants(["users", "auth_throttle", "stepup_grants"], "SELECT, INSERT, UPDATE, DELETE"),
        *table_grants(["audit_events"], "SELECT, INSERT"),
        *table_grants(["onboarding_requests"], "SELECT, INSERT, UPDATE"),
        "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {schema} TO {role}",
    ],
}
