"""Shared body of every panel's Alembic `env.py`.

A panel's `migrations/env.py` is two lines:

    from panels.common.alembic_env import run_migrations
    run_migrations(schema="infra")

`panels.migrate` passes an open connection in `config.attributes["connection"]`; the version table
lives in the panel's own schema (`<schema>.alembic_version`), so each panel's revision chain is
independent and the trees never see each other's heads. Offline (SQL script) mode is not supported:
the owner runs `python -m panels.migrate` against a live database.
"""

from __future__ import annotations

from alembic import context

from panels.common.migration_ops import ident


def run_migrations(schema: str) -> None:
    if context.is_offline_mode():
        raise SystemExit("panels migrations run online only (python -m panels.migrate)")
    connection = context.config.attributes.get("connection")
    if connection is None:
        raise SystemExit("run panels migrations through python -m panels.migrate")
    context.configure(
        connection=connection,
        version_table="alembic_version",
        version_table_schema=ident(schema),
        transaction_per_migration=False,
    )
    with context.begin_transaction():
        context.run_migrations()
