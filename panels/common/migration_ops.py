"""DDL helpers for panel Alembic revisions and the grant step of `python -m panels.migrate`.

A panel's first revision creates the shared auth tables in its schema:

    from panels.common import migration_ops as mo

    def upgrade():
        mo.create_auth_tables(op, "infra")

`append_only(op, schema, table)` installs the trigger that forbids UPDATE, DELETE and TRUNCATE
(contract section 3: audit tables are append-only, same rule as the Hub's `audit_events`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def ident(name: str) -> str:
    """Validate a schema/table/role identifier (these are code constants, never user input)."""
    if not _IDENT.match(name):
        raise ValueError(f"invalid identifier {name!r}")
    return name


def create_auth_tables(op: Any, schema: str) -> None:
    s = ident(schema)
    op.create_table(
        "users",
        sa.Column("id", sa.Integer, sa.Identity(), primary_key=True),
        sa.Column("email", sa.String(254), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("role", sa.String(16), nullable=False, server_default="viewer"),
        sa.Column("is_enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("totp_secret_enc", sa.Text, nullable=True),
        sa.Column("totp_last_step", sa.BigInteger, nullable=True),
        sa.Column("session_version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("client_cert_cn", sa.String(128), nullable=True),
        sa.Column("must_change_password", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("role IN ('owner','operator','viewer')", name="users_role_check"),
        schema=s,
    )
    op.create_table(
        "audit_events",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("actor_id", sa.Integer, nullable=True),
        sa.Column("actor_label", sa.String(254), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("target", sa.String(200), nullable=False, server_default=""),
        sa.Column("before", pg.JSONB, nullable=True),
        sa.Column("after", pg.JSONB, nullable=True),
        sa.Column("client_cert_cn", sa.String(128), nullable=True),
        sa.Column("request_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("ip", sa.String(64), nullable=False, server_default=""),
        schema=s,
    )
    op.create_index(f"ix_{s}_audit_at", "audit_events", ["at"], schema=s)
    op.create_table(
        "stepup_grants",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey(f"{s}.users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("totp_step", sa.BigInteger, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consumed_for", sa.String(64), nullable=True),
        schema=s,
    )
    op.create_table(
        "auth_throttle",
        sa.Column("key", sa.String(80), primary_key=True),
        sa.Column("count", sa.Integer, nullable=False),
        sa.Column("reset_at", sa.DateTime(timezone=True), nullable=False),
        schema=s,
    )
    append_only(op, s, "audit_events")


def drop_auth_tables(op: Any, schema: str) -> None:
    s = ident(schema)
    for table in ("auth_throttle", "stepup_grants", "audit_events", "users"):
        op.drop_table(table, schema=s)
    op.execute(f"DROP FUNCTION IF EXISTS {s}.forbid_change()")


def append_only(op: Any, schema: str, table: str) -> None:
    s, t = ident(schema), ident(table)
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {s}.forbid_change() RETURNS trigger
        LANGUAGE plpgsql AS $fn$
        BEGIN
            RAISE EXCEPTION 'table %.% is append-only', TG_TABLE_SCHEMA, TG_TABLE_NAME
                USING ERRCODE = 'insufficient_privilege';
        END
        $fn$
        """
    )
    op.execute(
        f"CREATE TRIGGER {t}_append_only BEFORE UPDATE OR DELETE ON {s}.{t} "
        f"FOR EACH ROW EXECUTE FUNCTION {s}.forbid_change()"
    )
    op.execute(
        f"CREATE TRIGGER {t}_no_truncate BEFORE TRUNCATE ON {s}.{t} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {s}.forbid_change()"
    )


# ── grants (run by panels.migrate after every upgrade; idempotent) ─────────────────────────────

def role_exists(conn: sa.engine.Connection, role: str) -> bool:
    return bool(conn.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": ident(role)}).scalar())


def apply_grants(conn: sa.engine.Connection, schema: str, grants: dict[str, Sequence[str]]) -> list[str]:
    """Execute `grants[role]` for every role that exists; returns the roles that were granted.

    Grant statements are code constants. Missing roles are skipped (local development and tests
    without `infra/waf-db/initdb/10-roles.sh`); run `python -m panels.migrate` again after creating
    them, the step is idempotent.
    """
    s = ident(schema)
    done: list[str] = []
    for role, statements in grants.items():
        if not role_exists(conn, role):
            continue
        r = ident(role)
        conn.execute(sa.text(f"GRANT USAGE ON SCHEMA {s} TO {r}"))
        for stmt in statements:
            conn.execute(sa.text(stmt.format(schema=s, role=r)))
        done.append(role)
    return done


def revoke_public(conn: sa.engine.Connection, schema: str) -> None:
    s = ident(schema)
    conn.execute(sa.text(f"REVOKE ALL ON SCHEMA {s} FROM PUBLIC"))
    conn.execute(sa.text(f"REVOKE ALL ON ALL TABLES IN SCHEMA {s} FROM PUBLIC"))


def table_grants(tables: Iterable[str], privileges: str) -> list[str]:
    return [f"GRANT {privileges} ON {{schema}}.{ident(t)} TO {{role}}" for t in tables]
