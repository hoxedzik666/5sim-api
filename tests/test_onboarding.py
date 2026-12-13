"""First-run onboarding (ADR-019 §2): redirect gate, the three steps, finish, API and migration 0012."""
from __future__ import annotations

import pytest
from sqlalchemy import text

from app.extensions import db
from app.models import AppSetting, AuditEvent, SitePage
from tests.conftest import make_user
from tests.test_shop import PUBLIC_KEY

KEY = "platform.onboarding"


@pytest.fixture
def pending(app):
    """A new install: no onboarding state at all (conftest marks every test completed by default)."""
    with app.app_context():
        db.session.execute(text("DELETE FROM app_settings WHERE key = :k"), {"k": KEY})
        db.session.commit()


def state(app) -> dict | None:
    with app.app_context():
        row = db.session.get(AppSetting, KEY)
        return None if row is None else row.value


def audit_actions(app) -> list[str]:
    with app.app_context():
        return list(db.session.scalars(db.select(AuditEvent.action).order_by(AuditEvent.id)))


# ── Gate ────────────────────────────────────────────────────────────────────
def test_admin_is_sent_to_the_checklist_while_pending(app, pending, admin):
    for path in ("/", "/products/", "/settings/", "/site/pages/"):
        resp = admin.get(path)
        assert resp.status_code == 302 and resp.headers["Location"].endswith("/onboarding/"), path
    assert admin.get("/onboarding/").status_code == 200
    assert admin.get("/account").status_code == 200  # auth pages are never redirected
    assert admin.get("/api/v1/products").status_code == 200  # nor the JSON API
    assert admin.get("/", headers={"Accept": "application/json"}).status_code == 200  # nor non-HTML clients
    assert admin.get("/healthz").status_code == 200
    assert admin.get("/lang/en").status_code == 302 and "/onboarding" not in admin.get("/lang/en").headers["Location"]


def test_users_without_settings_manage_only_get_the_banner_flag(app, pending, operator):
    contexts = []
    from flask import template_rendered

    def record(sender, template, context, **extra):
        contexts.append(context)

    template_rendered.connect(record, app)
    try:
        response = operator.get("/")
        assert response.status_code == 200 and 'href="/onboarding/"' not in response.get_data(as_text=True)
    finally:
        template_rendered.disconnect(record, app)
    with app.app_context():
        assert contexts[-1]["onboarding_pending"]() is True
    assert operator.get("/onboarding/").status_code == 403


def test_no_redirect_once_completed(app, admin):
    assert admin.get("/").status_code == 200
    assert admin.get("/onboarding/").status_code == 200  # the checklist stays reachable


# ── Steps ───────────────────────────────────────────────────────────────────
def test_shop_step_saves_the_settings_and_refuses_a_private_key(app, pending, admin):
    blank = admin.post("/onboarding/shop", data={"shop.title": "   ", "ui.default_currency": "EUR"})
    assert blank.status_code == 422
    assert (state(app) or {}).get("shop") is None

    bad = admin.post("/onboarding/shop", data={"shop.title": "Night Market", "ui.default_currency": "EUR",
                                               "shop.pgp_public_key": "-----BEGIN PGP PRIVATE KEY BLOCK-----\nx\n"
                                                                      "-----END PGP PRIVATE KEY BLOCK-----"})
    assert bad.status_code == 422 and "PRIVATE KEY BLOCK" not in bad.get_data(as_text=True)
    assert (state(app) or {}).get("shop") is None
    ok = admin.post("/onboarding/shop", data={"shop.title": "Night Market", "shop.intro": "Hi",
                                              "shop.contact_links": "Mail | mailto:a@example.com",
                                              "shop.pgp_public_key": PUBLIC_KEY, "ui.default_currency": "eur"})
    assert ok.status_code == 302 and ok.headers["Location"].endswith("/onboarding/")
    with app.app_context():
        assert db.session.get(AppSetting, "shop.title").value == "Night Market"
        assert db.session.get(AppSetting, "ui.default_currency").value == "EUR"
    assert state(app)["shop"] and state(app)["completed_at"] is None
    assert "onboarding.step_completed" in audit_actions(app) and "settings.updated" in audit_actions(app)


def test_site_step_applies_a_template_and_hands_off_to_editor(app, pending, admin):
    assert admin.get("/onboarding/site").status_code == 200
    assert admin.post("/onboarding/site", data={"template": "fancy"}).status_code == 422
    resp = admin.post("/onboarding/site", data={"template": "landing", "publish": "1"})
    assert resp.status_code == 302 and "/site/pages/" in resp.headers["Location"]
    with app.app_context():
        pages = db.session.scalars(db.select(SitePage).order_by(SitePage.id)).all()
        assert [p.slug for p in pages] == ["home", "about"] and all(p.published_at is None for p in pages)
        home = next(p for p in pages if p.is_home)
        home_id, home_updated_at = home.id, home.updated_at.isoformat()
    assert resp.headers["Location"].endswith(f"/site/pages/{home_id}/builder")
    assert (state(app) or {}).get("site") is None
    # The editor and its separate-tab draft preview remain available while the rest of onboarding is pending.
    builder = admin.get(f"/site/pages/{home_id}/builder")
    assert builder.status_code == 200 and 'href="/onboarding/"' in builder.get_data(as_text=True)
    assert admin.get(f"/site/pages/{home_id}/preview").status_code == 200
    assert admin.get("/site/theme").status_code == 200
    details = admin.get(f"/site/pages/{home_id}")
    assert details.status_code == 200 and 'href="/onboarding/"' in details.get_data(as_text=True)
    assert admin.post(f"/site/pages/{home_id}/publish", data={"updated_at": home_updated_at}).status_code == 302
    with app.app_context():
        published = {p.slug: p.published_at is not None for p in db.session.scalars(db.select(SitePage)).all()}
        assert published == {"home": True, "about": False}
    assert state(app)["site"]
    # pages exist now: a second visit applies nothing and still completes
    next_step = admin.post("/onboarding/site", data={"template": "minimal"})
    assert next_step.status_code == 302 and next_step.headers["Location"].endswith(f"/site/pages/{home_id}/builder")
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count()).select_from(SitePage)) == 2


def test_site_step_without_publishing_leaves_drafts(app, pending, admin):
    resp = admin.post("/onboarding/site", data={"template": "shop_only"})
    assert resp.status_code == 302
    with app.app_context():
        page = db.session.scalar(db.select(SitePage))
        assert page.is_home and page.published_at is None and page.kind == "shop"
        page_id = page.id
    assert resp.headers["Location"].endswith(f"/site/pages/{page_id}/builder")
    assert (state(app) or {}).get("site") is None


def test_infra_step_needs_all_three_confirmations(app, pending, admin, monkeypatch):
    from app.modules import onboarding

    admin_checks = [{"key": "database", "state": "ok", "detail": "setup.check.database.ok"}]
    monkeypatch.setattr(onboarding, "_checks", lambda: admin_checks)
    page = admin.get("/onboarding/infra")
    assert page.status_code == 200
    partial = admin.post("/onboarding/infra", data={"confirm_waf": "1", "confirm_owners": "1"})
    assert partial.status_code == 422 and (state(app) or {}).get("infra") is None
    assert admin.post("/onboarding/infra", data={"confirm_waf": "1", "confirm_owners": "1",
                                                 "confirm_backups": "1"}).status_code == 302
    assert state(app)["infra"]


def test_infra_step_cannot_complete_when_hub_readiness_check_fails(app, pending, admin, monkeypatch):
    from app.modules import onboarding

    monkeypatch.setattr(onboarding, "_checks", lambda: [
        {"key": "redis", "state": "error", "detail": "setup.check.redis.error"},
    ])
    resp = admin.post("/onboarding/infra", data={"confirm_waf": "1", "confirm_owners": "1",
                                                 "confirm_backups": "1"})
    assert resp.status_code == 422
    assert "setup.security.blocking" in resp.get_data(as_text=True)
    assert (state(app) or {}).get("infra") is None


def test_finish_requires_every_step_then_unlocks_the_panel(app, pending, admin):
    resp = admin.post("/onboarding/finish")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/onboarding/")
    assert (state(app) or {}).get("completed_at") is None
    admin.post("/onboarding/shop", data={"shop.title": "Shop", "ui.default_currency": "USD"})
    admin.post("/onboarding/site", data={"template": "minimal"})
    with app.app_context():
        page = db.session.scalar(db.select(SitePage).where(SitePage.is_home.is_(True)))
        page_id, updated_at = page.id, page.updated_at.isoformat()
    admin.post(f"/site/pages/{page_id}/publish", data={"updated_at": updated_at})
    admin.post("/onboarding/infra", data={"confirm_waf": "1", "confirm_owners": "1", "confirm_backups": "1"})
    assert admin.get("/api/v1/onboarding").get_json()["pending"] is True
    done = admin.post("/onboarding/finish")
    assert done.status_code == 302 and not done.headers["Location"].endswith("/onboarding/")
    final = state(app)
    assert final["completed_at"] and all(final[s] for s in ("shop", "site", "infra"))
    assert set(final) == {"shop", "site", "infra", "completed_at"}
    assert "onboarding.completed" in audit_actions(app)
    assert admin.get("/").status_code == 200


def test_finish_rechecks_hub_readiness(app, pending, admin, monkeypatch):
    from app.modules import onboarding

    monkeypatch.setattr(onboarding, "_checks", lambda: [
        {"key": "database", "state": "ok", "detail": "setup.check.database.ok"},
    ])
    admin.post("/onboarding/shop", data={"shop.title": "Shop", "ui.default_currency": "USD"})
    admin.post("/onboarding/site", data={"template": "minimal"})
    with app.app_context():
        page = db.session.scalar(db.select(SitePage).where(SitePage.is_home.is_(True)))
        page_id, updated_at = page.id, page.updated_at.isoformat()
    admin.post(f"/site/pages/{page_id}/publish", data={"updated_at": updated_at})
    admin.post("/onboarding/infra", data={"confirm_waf": "1", "confirm_owners": "1",
                                          "confirm_backups": "1"})

    monkeypatch.setattr(onboarding, "_checks", lambda: [
        {"key": "redis", "state": "error", "detail": "setup.check.redis.error"},
    ])
    checklist = admin.get("/onboarding/")
    assert b"disabled" in checklist.data and b'role="alert"' in checklist.data
    resp = admin.post("/onboarding/finish")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/onboarding/")
    assert state(app)["completed_at"] is None


def test_onboarding_api(app, pending, admin, operator):
    body = admin.get("/api/v1/onboarding").get_json()
    assert body == {"shop": None, "site": None, "infra": None, "completed_at": None, "pending": True}
    assert operator.get("/api/v1/onboarding").status_code == 403


def test_csrf_is_required_on_steps(app, pending, admin):
    assert admin.client.post("/onboarding/infra", data={"confirm_waf": "1"}).status_code == 400


# ── Migration 0012 ──────────────────────────────────────────────────────────
def _migrate(run, **kwargs):
    db.session.remove()  # no open transaction may block the DDL
    run(**kwargs)


def test_migration_marks_existing_installs_completed_and_round_trips(app, pending):
    from flask_migrate import downgrade, upgrade

    with app.app_context():
        # A new install (no users): the upgrade leaves the state pending.
        _migrate(downgrade, revision="0011")
        assert not db.inspect(db.engine).has_table("site_pages")
        _migrate(upgrade)
        assert db.inspect(db.engine).has_table("site_pages")
        assert db.session.get(AppSetting, KEY) is None
        indexes = {i["name"]: i for i in db.inspect(db.engine).get_indexes("site_pages")}
        assert indexes["uq_site_pages_home"]["unique"]

    # An existing install (users present): the upgrade marks onboarding completed.
    make_user(app, "owner@example.com", "admin")
    with app.app_context():
        _migrate(downgrade, revision="0011")
        _migrate(upgrade)
        value = db.session.get(AppSetting, KEY).value
        assert value["completed_at"] and value["shop"] is None and set(value) == {"shop", "site", "infra", "completed_at"}
        # An existing state is never overwritten by a re-run.
        db.session.execute(text("UPDATE app_settings SET value = '{\"completed_at\": null}'::jsonb WHERE key = :k"),
                           {"k": KEY})
        db.session.commit()
        _migrate(downgrade, revision="0011")
        _migrate(upgrade)
        assert db.session.get(AppSetting, KEY).value == {"completed_at": None}
