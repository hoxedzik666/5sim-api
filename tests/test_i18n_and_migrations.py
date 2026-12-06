"""Translation catalogs are complete; migrations seed roles, protect the audit log and move legacy data safely."""
import json
import pathlib
import re

import pytest
from sqlalchemy import text

from app.extensions import db

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _catalog(lang):
    return json.loads((ROOT / "app" / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))


def test_catalogs_have_the_same_keys():
    assert set(_catalog("pl")) == set(_catalog("en"))


def test_every_static_key_exists():
    en = _catalog("en")
    keys = set()
    for path in (ROOT / "app" / "templates").rglob("*.html"):
        keys |= set(re.findall(r"""\bt(?:_or)?\(\s*["']([a-z0-9_.]+)["']""", path.read_text()))
    for path in (ROOT / "app").rglob("*.py"):
        source = path.read_text()
        keys |= set(re.findall(r"""flash\(\s*["']([a-z0-9_.]+)["']""", source))
        keys |= set(re.findall(r"""["'](auth\.error\.[a-z_]+)["']""", source))
    missing = sorted(k for k in keys if k not in en and not k.endswith("."))
    assert not missing


def test_every_enum_and_field_is_translated(app):
    from app.common.crud import CrudSpec
    from app.jobs.core import HANDLERS
    from app.modules import delivery, integrations, notifications, operations, options

    en = _catalog("en")
    for prefix, values in (("status", options.STATUSES), ("env", options.ENVIRONMENTS),
                           ("provider", options.PROVIDERS), ("auth", options.AUTH_TYPES), ("severity", options.SEVERITIES),
                           ("channelkind", options.CHANNEL_KINDS), ("jobtype", list(HANDLERS)),
                           ("status", operations.JOB_STATUSES), ("productkind", options.PRODUCT_KINDS),
                           ("bundlemode", options.BUNDLE_MODES), ("actionkind", options.ACTION_KINDS),
                           ("linkstatus", options.LINK_STATUSES), ("stock.status", options.STOCK_STATUSES)):
        for value in values:
            assert f"{prefix}.{value}" in en, f"{prefix}.{value}"
    specs = list({v.name: v for m in (integrations, operations, delivery, notifications)
                  for v in vars(m).values() if isinstance(v, CrudSpec)}.values())
    # integrations, projects, schedules, channels + delivery: products, actions
    assert len(specs) == 6
    for spec in specs:
        for key in ("plural", "new", "edit", "empty"):
            assert f"entity.{spec.name}.{key}" in en
        for f in spec.form:
            assert f"field.{f.name}" in en
            if f.help:
                assert f"help.{spec.name}.{f.name}" in en, f"help.{spec.name}.{f.name}"
        for c in spec.columns:
            assert f"field.{c.attr}" in en
        for flt in spec.filters:
            assert f"filter.{flt.param}" in en


def test_roles_seeded_and_audit_log_is_append_only(app):
    from app.common import audit

    with app.test_request_context():
        assert sorted(db.session.scalars(text("SELECT name FROM roles"))) == ["admin", "operator", "viewer"]
        audit.record("test.event", "test", 1, {"a": 1})
        db.session.commit()
        with pytest.raises(Exception, match="append-only"):
            db.session.execute(text("UPDATE audit_events SET action = 'tampered'"))
        db.session.rollback()
        with pytest.raises(Exception, match="append-only"):
            db.session.execute(text("DELETE FROM audit_events"))
        db.session.rollback()


def test_legacy_migration_keeps_metadata_drops_secrets_and_moves_totp(app):
    """Downgrade to 0001, recreate the old tables with fake data, upgrade again.

    The legacy accounts land in `resources`, a table that migration 0007 drops: the metadata is
    checked at revision 0006, then the upgrade continues to head.
    """
    import pyotp
    from flask_migrate import downgrade, upgrade

    from app.common import crypto
    from app.models import User

    secret = pyotp.random_base32()
    with app.app_context():
        downgrade(revision="0001")
        legacy_enc = crypto.legacy_panel_fernet(app.config["SECRET_KEY"]).encrypt(secret.encode()).decode()
        db.session.execute(text("""
            CREATE TABLE tgacc (id varchar PRIMARY KEY, phone varchar, country varchar, order_id bigint,
              session_file varchar, two_fa_code varchar, two_fa_email varchar, created_at timestamptz,
              status varchar, session_string text, buyer_api_id varchar, buyer_api_hash varchar);
            CREATE TABLE panel_auth (id smallint PRIMARY KEY, totp_secret_enc text NOT NULL, last_used_step bigint,
              created_at timestamptz DEFAULT now());
        """))
        db.session.execute(text("INSERT INTO tgacc VALUES ('a1', '+48 600 111 2233', 'poland', 1, 'sessions/x.session', "
                                "'2fa-secret', 'mail@x', now(), 'sold', 'SESSIONSTRING', 'apiid', 'apihash')"))
        db.session.execute(text("INSERT INTO panel_auth (id, totp_secret_enc) VALUES (1, :enc)"), {"enc": legacy_enc})
        db.session.commit()
        app.config["BOOTSTRAP_PASSWORD"] = "legacy panel password"
        app.config["BOOTSTRAP_EMAIL"] = "Owner@Example.com"
        try:
            upgrade(revision="0006")
        finally:
            app.config["BOOTSTRAP_PASSWORD"] = ""
        inspector = db.inspect(db.engine)
        assert not inspector.has_table("tgacc") and not inspector.has_table("panel_auth")
        row = db.session.execute(text("SELECT name, kind, attributes, notes FROM resources")).one()
        assert row.name == "Telegram account ••2233" and row.kind == "telegram_account"
        dumped = json.dumps({"n": row.name, "a": row.attributes, "notes": row.notes})
        for leaked in ("SESSIONSTRING", "2fa-secret", "apihash", "apiid", "600 111", "sessions/"):
            assert leaked not in dumped
        admin = db.session.scalars(db.select(User)).one()
        assert admin.email == "owner@example.com" and admin.must_change_password and "admin" in admin.role_names
        with app.test_request_context():
            assert crypto.decrypt(admin.mfa_secret_enc) == secret
        # A migration drops tables that this session still holds read locks on: close it first,
        # otherwise the DROP waits for our own idle transaction forever.
        db.session.remove()
        upgrade()  # 0007 removes `resources` again; leave the database at head
        assert not db.inspect(db.engine).has_table("resources")


V1_TABLES = ("monitor_checks", "monitors", "usage_records", "runbooks", "budgets", "resources")
KEPT_TABLES = ("projects", "alerts", "notification_channels", "integrations")


def test_migration_0007_drops_the_v1_modules_both_ways(app):
    """Round trip: the six v1 tables come back on downgrade and go again on upgrade, while
    projects, alerts, notification_channels and integrations.project_id survive both directions."""
    from flask_migrate import downgrade, upgrade

    def tables():
        inspector = db.inspect(db.engine)
        return {t for t in V1_TABLES + KEPT_TABLES if inspector.has_table(t)}

    def migrate(run, **kwargs):
        db.session.remove()  # no open transaction may block the DDL of the migration
        run(**kwargs)

    def integration_columns():
        return {c["name"] for c in db.inspect(db.engine).get_columns("integrations")}

    with app.app_context():
        assert tables() == set(KEPT_TABLES)
        migrate(downgrade, revision="0006")
        assert tables() == set(V1_TABLES) | set(KEPT_TABLES)
        assert "project_id" in integration_columns()
        inspector = db.inspect(db.engine)
        indexes = {i["name"] for table in V1_TABLES for i in inspector.get_indexes(table)}
        assert {"ix_resources_project_kind", "ix_monitor_checks_monitor_time", "ix_usage_time"} <= indexes
        db.session.execute(text("INSERT INTO app_settings (key, value) VALUES "
                                "('retention.monitor_checks_days', '30'::jsonb) ON CONFLICT (key) DO NOTHING"))
        db.session.commit()
        migrate(upgrade)
        assert tables() == set(KEPT_TABLES)
        assert "project_id" in integration_columns()
        assert db.session.scalar(
            text("SELECT count(*) FROM app_settings WHERE key = 'retention.monitor_checks_days'")) == 0
