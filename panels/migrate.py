"""`python -m panels.migrate`: one-shot Alembic upgrade of every panel schema (contract section 1).

Runs as the schema owner (`DB_USER=waf`, `DB_PASSWORD_FILE`). For each tree in TREES whose
directory exists it, in one transaction per tree:

1. takes a transaction-level advisory lock (two concurrent runs cannot interleave),
2. `CREATE SCHEMA IF NOT EXISTS <schema>`,
3. `alembic upgrade head` with the version table `<schema>.alembic_version`,
4. revokes PUBLIC access and applies the tree's grants (`<package>.grants.GRANTS`), skipping roles
   that do not exist yet (re-run after `infra/waf-db/initdb/10-roles.sh` has created them).

Adding a schema (the infra admin): create `panels/infra_admin/migrations/` with `env.py`
(`run_migrations(schema="infra")`), `script.py.mako` and `versions/`, plus
`panels/infra_admin/grants.py` with `SCHEMA` and `GRANTS`; the `infra` entry below is picked up as
soon as its `env.py` exists. No change to this file is needed.
"""

from __future__ import annotations

import argparse
import importlib
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from panels.common import migration_ops
from panels.config import ConfigError, load_config

log = logging.getLogger("panels.migrate")
ROOT = Path(__file__).resolve().parent
LOCK_ID = 0x70616E656C73  # "panels"


@dataclass(frozen=True)
class Tree:
    schema: str
    location: Path
    grants_module: str

    @property
    def present(self) -> bool:
        return (self.location / "env.py").is_file()


TREES: tuple[Tree, ...] = (
    Tree("waf", ROOT / "waf_panel" / "migrations", "panels.waf_panel.grants"),
    Tree("infra", ROOT / "infra_admin" / "migrations", "panels.infra_admin.grants"),
)


def alembic_config(tree: Tree, connection: Any) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(tree.location))
    cfg.attributes["connection"] = connection
    return cfg


def _grants(tree: Tree) -> dict[str, Any]:
    try:
        module = importlib.import_module(tree.grants_module)
    except ModuleNotFoundError:
        return {}
    return dict(getattr(module, "GRANTS", {}))


def upgrade(engine: sa.engine.Engine, trees: tuple[Tree, ...] = TREES, revision: str = "head") -> list[str]:
    """Upgrade every present tree; returns the schemas that were processed."""
    done: list[str] = []
    for tree in trees:
        if not tree.present:
            log.info("schema %s: no migrations directory, skipped", tree.schema)
            continue
        schema = migration_ops.ident(tree.schema)
        with engine.begin() as conn:
            conn.execute(sa.text("SELECT pg_advisory_xact_lock(:k)"), {"k": LOCK_ID})
            conn.execute(sa.text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
            command.upgrade(alembic_config(tree, conn), revision)
            migration_ops.revoke_public(conn, schema)
            granted = migration_ops.apply_grants(conn, schema, _grants(tree))
        log.info("schema %s: upgraded to %s; grants for %s", schema, revision, ", ".join(granted) or "no roles")
        done.append(schema)
    return done


def current(engine: sa.engine.Engine, trees: tuple[Tree, ...] = TREES) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for tree in trees:
        if not tree.present:
            continue
        with engine.connect() as conn:
            exists = conn.execute(
                sa.text("SELECT to_regclass(:t)"), {"t": f"{migration_ops.ident(tree.schema)}.alembic_version"}
            ).scalar()
            out[tree.schema] = (
                conn.execute(sa.text(f"SELECT version_num FROM {tree.schema}.alembic_version")).scalar()  # noqa: S608 - validated constant  # nosec B608
                if exists else None
            )
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m panels.migrate", description=__doc__.splitlines()[0])
    parser.add_argument("--current", action="store_true", help="print the revision of each schema and exit")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        cfg = load_config(required=("DB_PASSWORD",))
    except ConfigError as exc:
        log.error("configuration: %s", exc)
        return 2
    engine = sa.create_engine(cfg.database_url(), pool_pre_ping=True)
    try:
        if args.current:
            for schema, rev in current(engine).items():
                print(f"{schema}: {rev or '-'}")
            return 0
        upgrade(engine)
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
