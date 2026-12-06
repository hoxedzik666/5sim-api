"""Stage 2: the provider catalogue, the per-provider limit and the default project.

Nothing here talks to Telegram, 5SIM or CoinGecko: the limit and the catalogue are enforced before
any outbound call, and the one test that needs `test_integration` stubs the HTTP layer.
"""
from __future__ import annotations

import pytest
from sqlalchemy import text

from app.extensions import db


def _make_integration(app, provider: str, name: str, **extra):
    from app.models import Integration

    with app.test_request_context():
        row = Integration(name=name, provider=provider, **extra)
        db.session.add(row)
        db.session.commit()
        return row.id


def _project(app, slug: str = "5sim-api"):
    from app.models import Project

    with app.test_request_context():
        row = Project(name=slug, slug=slug, description="", status="active", tags=[])
        db.session.add(row)
        db.session.commit()
        return row.id


# ── catalogue ────────────────────────────────────────────────────────────────
def test_every_catalogued_provider_has_its_prose_in_both_languages(app):
    """A provider card promises a working integration: its help text must exist, pl and en alike."""
    import json
    from pathlib import Path

    from app.services import providers

    root = Path(__file__).resolve().parent.parent
    catalogs = {lang: json.loads((root / "app" / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))
                for lang in ("pl", "en")}
    for provider in providers.CATALOG.values():
        keys = [provider.name_key, provider.purpose_key, provider.example_key,
                f"provider.{provider.id}.test", *provider.step_keys]
        for lang, catalog in catalogs.items():
            missing = [k for k in keys if k not in catalog]
            assert not missing, f"{lang}: {missing}"


def test_catalogue_providers_are_the_provider_choices(app):
    from app.modules import options
    from app.services import providers

    assert tuple(options.PROVIDERS) == tuple(providers.CATALOG)


# ── the limit ────────────────────────────────────────────────────────────────
def test_fourth_configuration_of_a_provider_is_refused_by_the_api(app, admin):
    """The cap is enforced in the single save path, so the JSON API answers 409, not 201."""
    from app.services import providers

    for n in range(providers.MAX_PER_PROVIDER):
        _make_integration(app, "telegram_bot", f"bot {n}", auth_type="telegram_bot")
    resp = admin.post("/api/v1/integrations", json={"name": "bot 4", "provider": "telegram_bot",
                                                    "secret": "123456:token"})
    assert resp.status_code == 409, resp.get_data(as_text=True)[:400]
    assert resp.get_json()["error"]["code"] == "provider_limit"
    with app.test_request_context():
        assert db.session.scalar(text("SELECT count(*) FROM integrations")) == providers.MAX_PER_PROVIDER


def test_fourth_configuration_is_refused_in_the_panel_too(app, admin):
    """Not only form validation: the page POST goes through the same server-side check."""
    from app.services import providers

    for n in range(providers.MAX_PER_PROVIDER):
        _make_integration(app, "telegram_bot", f"bot {n}", auth_type="telegram_bot")
    resp = admin.post("/integrations/new", data={"name": "bot 4", "provider": "telegram_bot",
                                                 "secret": "123456:token"})
    assert resp.status_code == 422  # the form comes back with the error, no redirect to a new row
    with app.test_request_context():
        assert db.session.scalar(text("SELECT count(*) FROM integrations")) == providers.MAX_PER_PROVIDER


def test_the_limit_is_counted_per_provider_not_globally(app, admin):
    from app.services import providers

    for n in range(providers.MAX_PER_PROVIDER):
        _make_integration(app, "telegram_bot", f"bot {n}", auth_type="telegram_bot")
    resp = admin.post("/api/v1/integrations", json={"name": "hook", "provider": "generic_rest",
                                                    "base_url": "https://example.com/hook",
                                                    "auth_type": "bearer", "secret": "s" * 40})
    assert resp.status_code == 201, resp.get_data(as_text=True)[:400]


def test_rows_already_over_the_limit_are_reported_and_never_deleted(app, admin):
    """The owner's rule: report and plan, do not clean up behind their back."""
    from app.services import providers

    ids = [_make_integration(app, "telegram_bot", f"bot {n}", auth_type="telegram_bot") for n in range(5)]
    with app.test_request_context():
        report = providers.over_limit()
        assert report == {"telegram_bot": ids}
        assert db.session.scalar(text("SELECT count(*) FROM integrations")) == 5
    # Editing an existing row keeps working; only creating another is refused.
    resp = admin.patch(f"/api/v1/integrations/{ids[0]}", json={"name": "renamed"})
    assert resp.status_code == 200, resp.get_data(as_text=True)[:300]
    resp = admin.post("/api/v1/integrations", json={"name": "bot 6", "provider": "telegram_bot",
                                                    "secret": "123456:token"})
    assert resp.status_code == 409
    with app.test_request_context():
        assert db.session.scalar(text("SELECT count(*) FROM integrations")) == 5


# ── catalogue defaults ───────────────────────────────────────────────────────
@pytest.mark.parametrize(("provider", "payload", "expected"), [
    ("telegram_bot", {"secret": "123456:token"},
     {"base_url": "https://api.telegram.org", "auth_type": "telegram_bot"}),
    ("fivesim", {"secret": "5sim-key"},
     {"base_url": "https://5sim.net/v1", "auth_type": "bearer", "health_path": "/user/profile"}),
    ("coingecko", {},
     {"base_url": "https://api.coingecko.com/api/v3", "auth_type": "none"}),
])
def test_endpoints_come_from_the_catalogue_not_from_the_form(app, admin, provider, payload, expected):
    """A typo in base_url would send a credential to the wrong host, so the form cannot set it."""
    resp = admin.post("/api/v1/integrations",
                      json={"name": f"{provider} 1", "provider": provider,
                            "base_url": "https://attacker.example", **payload})
    assert resp.status_code == 201, resp.get_data(as_text=True)[:400]
    body = resp.get_json()
    for key, value in expected.items():
        assert body[key] == value, key


def test_coingecko_needs_no_secret(app, admin):
    """The public rate endpoint is keyless; asking for a credential would be a lie."""
    resp = admin.post("/api/v1/integrations", json={"name": "rates", "provider": "coingecko"})
    assert resp.status_code == 201, resp.get_data(as_text=True)[:400]
    assert resp.get_json()["secret"] == {"set": False}


def test_fivesim_without_a_key_is_rejected(app, admin):
    resp = admin.post("/api/v1/integrations", json={"name": "numbers", "provider": "fivesim"})
    assert resp.status_code == 422
    assert resp.get_json()["error"]["fields"] == {"secret": "required"}


# ── the key resolver ─────────────────────────────────────────────────────────
def test_the_fivesim_key_comes_from_the_panel_first_and_the_environment_second(app):
    from app.common import crypto
    from app.models import Integration, SecretRef
    from app.services.fivesim import resolve_api_key

    with app.test_request_context():
        app.config["FIVESIM_API_KEY"] = "from-env"
        assert resolve_api_key() == "from-env"

        ref = SecretRef(name="integration:numbers", ciphertext=crypto.encrypt("from-panel"), version=1)
        db.session.add(ref)
        db.session.flush()
        db.session.add(Integration(name="numbers", provider="fivesim", auth_type="bearer",
                                   status="active", secret_ref_id=ref.id))
        db.session.commit()
        assert resolve_api_key() == "from-panel"

        # A paused connection is not used: the environment variable takes over again.
        db.session.execute(text("UPDATE integrations SET status = 'paused'"))
        db.session.commit()
        assert resolve_api_key() == "from-env"
        app.config["FIVESIM_API_KEY"] = ""


# ── projects ─────────────────────────────────────────────────────────────────
def test_the_default_project_is_seeded_and_adopts_unbound_integrations(app):
    """Migration 0008 runs on an empty database and on one that already has integrations."""
    from flask_migrate import downgrade, upgrade

    with app.app_context():
        downgrade(revision="0007")
        db.session.execute(text(
            "INSERT INTO integrations (name, provider, base_url, health_path, auth_type, auth_header,"
            " status, currency, notes, attributes, last_test_message, created_at, updated_at)"
            " VALUES ('orphan', 'telegram_bot', '', '', 'telegram_bot', '', 'active', 'USD', '',"
            " '{}'::jsonb, '', now(), now())"))
        db.session.commit()
        upgrade()
        row = db.session.execute(text(
            "SELECT p.slug FROM integrations i JOIN projects p ON p.id = i.project_id"
            " WHERE i.name = 'orphan'")).one()
        assert row.slug == "5sim-api"
        # Idempotent: a second run must not add a second row or fail on the unique slug. Only 0008 is
        # re-run; later migrations stay applied, so the stamp goes back to the real head afterwards.
        head = db.session.scalar(text("SELECT version_num FROM alembic_version"))
        db.session.execute(text("UPDATE alembic_version SET version_num = '0007'"))
        db.session.commit()
        upgrade(revision="0008")
        db.session.execute(text("UPDATE alembic_version SET version_num = :v"), {"v": head})
        db.session.commit()
        assert db.session.scalar(text("SELECT count(*) FROM projects WHERE slug = '5sim-api'")) == 1


def test_a_project_still_holding_integrations_is_not_deleted(app, admin):
    project_id = _project(app)
    _make_integration(app, "telegram_bot", "bot", auth_type="telegram_bot", project_id=project_id)
    resp = admin.delete(f"/api/v1/projects/{project_id}")
    assert resp.status_code == 409
    assert resp.get_json()["error"]["code"] == "project_in_use"
    with app.test_request_context():
        assert db.session.scalar(text("SELECT count(*) FROM projects")) == 1


def test_the_integration_settings_page_lists_the_catalogue(app, admin, rendered):
    from app.services import providers

    resp = admin.get("/settings/integrations")
    assert resp.status_code == 200
    assert "integrations/settings.html" in rendered
    html = resp.get_data(as_text=True)
    for provider in providers.CATALOG:
        assert f"provider={provider}" in html or provider in html, provider


def test_a_viewer_cannot_reach_the_integration_settings(app, viewer):
    assert viewer.get("/settings/integrations").status_code == 403
    assert viewer.post("/api/v1/integrations", json={"name": "x", "provider": "coingecko"}).status_code == 403


def test_a_connection_from_a_retired_provider_shows_its_id_not_a_translation_key(app, admin):
    """A row predating the catalogue keeps working; the page must not leak `provider.<id>` at it."""
    _make_integration(app, "legacy_thing", "old hook", auth_type="none", base_url="https://old.example")
    for path in ("/settings/integrations", "/integrations/1"):
        html = admin.get(path).get_data(as_text=True)
        assert "provider.legacy_thing" not in html, path
        assert "legacy_thing" in html, path
