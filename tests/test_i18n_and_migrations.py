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
    from app.modules import catalog, delivery, finance, integrations, operations, options

    en = _catalog("en")
    for prefix, values in (("status", options.STATUSES), ("kind", options.RESOURCE_KINDS), ("env", options.ENVIRONMENTS),
                           ("provider", options.PROVIDERS), ("auth", options.AUTH_TYPES), ("severity", options.SEVERITIES),
                           ("channelkind", options.CHANNEL_KINDS), ("monitorkind", options.MONITOR_KINDS),
                           ("scope", options.BUDGET_SCOPES), ("jobtype", list(HANDLERS)),
                           ("status", operations.JOB_STATUSES), ("productkind", options.PRODUCT_KINDS),
                           ("bundlemode", options.BUNDLE_MODES), ("actionkind", options.ACTION_KINDS),
                           ("linkstatus", options.LINK_STATUSES), ("stock.status", options.STOCK_STATUSES)):
        for value in values:
            assert f"{prefix}.{value}" in en, f"{prefix}.{value}"
    specs = list({v.name: v for m in (catalog, finance, integrations, operations, delivery)
                  for v in vars(m).values() if isinstance(v, CrudSpec)}.values())
    assert len(specs) == 11  # + delivery: products, actions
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
    """Downgrade to 0001, recreate the old tables with fake data, upgrade again."""
    import pyotp
    from flask_migrate import downgrade, upgrade

    from app.common import crypto
    from app.models import Resource, User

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
            upgrade()
        finally:
            app.config["BOOTSTRAP_PASSWORD"] = ""
        inspector = db.inspect(db.engine)
        assert not inspector.has_table("tgacc") and not inspector.has_table("panel_auth")
        resource = db.session.scalars(db.select(Resource)).one()
        assert resource.name == "Telegram account ••2233" and resource.kind == "telegram_account"
        dumped = json.dumps({"n": resource.name, "a": resource.attributes, "notes": resource.notes})
        for leaked in ("SESSIONSTRING", "2fa-secret", "apihash", "apiid", "600 111", "sessions/"):
            assert leaked not in dumped
        admin = db.session.scalars(db.select(User)).one()
        assert admin.email == "owner@example.com" and admin.must_change_password and "admin" in admin.role_names
        with app.test_request_context():
            assert crypto.decrypt(admin.mfa_secret_enc) == secret
