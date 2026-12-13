"""Platform reset (stage 8, ADR-013): proof required, backup first, one transaction, one account left."""
from __future__ import annotations

import dataclasses
import secrets
from datetime import datetime, timedelta, timezone

import pyotp
import pytest
from sqlalchemy import text

from app.common import audit
from app.extensions import db
from app.jobs import core
from app.models import (
    AppSetting,
    AuditEvent,
    DeliveryLink,
    Integration,
    Job,
    Order,
    Product,
    Project,
    Role,
    SitePage,
    StockItem,
    User,
)
from app.services import platform_reset
from tests.conftest import PASSWORD, Session, login, make_user, totp_now
from tests.test_delivery import add_stock, make_product


@pytest.fixture
def owner(app):
    uid, secret = make_user(app, "owner@example.com", "admin")
    return uid, secret, Session(login(app, "owner@example.com", secret))


@pytest.fixture
def fake_backup(monkeypatch):
    """Replace pg_dump with a recorded no-op so the reset can run in tests."""
    calls: list[int] = []

    def fn(params, job):
        calls.append(job.id)
        return {"file": "hub_test.dump", "size": 1}

    monkeypatch.setitem(core.HANDLERS, "backup.create", dataclasses.replace(core.HANDLERS["backup.create"], fn=fn))
    return calls


def phrase(app) -> str:
    with app.app_context():
        return platform_reset.installation_name()


def seed(app, owner_id: int) -> dict[str, int]:
    """A bit of everything the reset must remove, plus another user with audit history."""
    pid = make_product(app)
    add_stock(app, pid, 2)
    other_id, _ = make_user(app, "operator@example.com", "operator")
    with app.test_request_context():
        db.session.add(Integration(name="Webhook", provider="generic_rest", auth_type="none",
                                   base_url="https://hooks.example.com"))
        # conftest truncates `projects`; a real install has the default one from migration 0008
        db.session.add(Project(slug=platform_reset.DEFAULT_PROJECT_SLUG, name="5sim API"))
        db.session.add(Project(slug="extra", name="Extra project"))
        db.session.add(AppSetting(key="shop.title", value="Night Market"))
        db.session.add(SitePage(slug="home", title="Home", kind="landing", is_home=True, draft_blocks=[]))
        other = db.session.get(User, other_id)
        audit.record("test.event", "user", other_id, {"n": 1}, actor=other)
        db.session.commit()
    return {"product": pid, "other": other_id}


def form(app, secret: str, **override) -> dict[str, str]:
    data = {"password": PASSWORD, "code": totp_now(secret, 1), "phrase": phrase(app), "understand": "1"}
    data.update(override)
    return data


def count(app, model, *where) -> int:
    with app.app_context():
        return int(db.session.scalar(db.select(db.func.count()).select_from(model).where(*where)) or 0)


# ── Access and preview ──────────────────────────────────────────────────────
def test_only_settings_managers_see_the_reset(app, operator, viewer, owner):
    assert operator.get("/settings/reset").status_code == 403
    assert viewer.get("/settings/reset").status_code == 403
    assert operator.post("/settings/reset", data={}).status_code == 403
    html = owner[2].get("/settings/reset").get_data(as_text=True)
    assert phrase(app) in html and 'name="phrase"' in html and 'name="code"' in html
    assert "/settings/reset" in owner[2].get("/settings/").get_data(as_text=True)


def test_preview_counts_what_would_go(app, owner):
    uid, _, _ = owner
    seed(app, uid)
    with app.app_context():
        counts = platform_reset.preview(db.session.get(User, uid))
    assert counts["products"] == 1 and counts["stock_items"] == 2 and counts["users"] == 1
    assert counts["integrations"] == 1 and counts["projects"] == 1 and counts["app_settings"] >= 1
    assert counts["site_pages"] == 1


# ── Refusals: nothing is deleted ────────────────────────────────────────────
@pytest.mark.parametrize("field, value, code", [
    ("password", "wrong password here", "reset_wrong_password"),
    ("code", "000000", "reset_wrong_code"),
    ("phrase", "something else", "reset_phrase_mismatch"),
    ("understand", "", "required"),
])
def test_each_missing_proof_refuses_and_deletes_nothing(app, owner, fake_backup, field, value, code):
    uid, secret, client = owner
    seed(app, uid)
    resp = client.post("/settings/reset", data=form(app, secret, **{field: value}))
    assert resp.status_code == 422
    assert f'id="e-{field}"' in resp.get_data(as_text=True)  # the error is shown at that field
    assert fake_backup == []
    assert count(app, Product) == 1 and count(app, User) == 2
    with app.app_context():  # the denied attempt is audited by field name, never by what was typed
        event = db.session.scalar(db.select(AuditEvent).where(AuditEvent.action == "platform.reset_denied"))
        assert event is not None and event.details == {"failed": [field]}
        assert value not in str(event.details) or value in ("", field)


def test_a_replayed_code_is_refused(app, owner, fake_backup):
    uid, secret, client = owner
    seed(app, uid)
    with app.app_context():  # the very step the login consumed (not "now": a step boundary may have passed)
        used = pyotp.TOTP(secret).at(db.session.get(User, uid).mfa_last_step * 30)
    resp = client.post("/settings/reset", data=form(app, secret, code=used))
    assert resp.status_code == 422 and fake_backup == []
    assert count(app, Product) == 1


def test_attempts_are_rate_limited(app, owner, fake_backup):
    uid, secret, client = owner
    for _ in range(5):
        assert client.post("/settings/reset", data=form(app, secret, password="nope nope nope")).status_code == 422
    assert client.post("/settings/reset", data=form(app, secret)).status_code == 429
    assert fake_backup == [] and count(app, User) == 1


def link_in(app, status: str) -> None:
    pid = make_product(app)
    now = datetime.now(timezone.utc)
    with app.app_context():
        db.session.add(DeliveryLink(product_id=pid, token_hash=secrets.token_hex(32), status=status,
                                    expires_at=now + timedelta(days=1), claimed_at=now))
        db.session.commit()


def test_running_job_blocks_the_reset(app, owner, fake_backup):
    uid, secret, client = owner
    with app.app_context():
        db.session.add(Job(type="links.expire", status="running", params={}, attempts=1, max_attempts=2, timeout_s=60))
        db.session.commit()
    resp = client.post("/settings/reset", data=form(app, secret))
    assert resp.status_code == 409 and fake_backup == []
    assert 'name="phrase"' not in client.get("/settings/reset").get_data(as_text=True)  # form hidden while busy
    with app.app_context():
        db.session.execute(text("UPDATE jobs SET status = 'succeeded'"))
        db.session.commit()
    assert 'name="phrase"' in client.get("/settings/reset").get_data(as_text=True)


@pytest.mark.parametrize("status", ["claimed", "handoff"])
def test_a_handoff_in_progress_blocks_the_reset(app, owner, fake_backup, status):
    uid, secret, client = owner
    link_in(app, status)
    assert client.post("/settings/reset", data=form(app, secret)).status_code == 409
    assert fake_backup == [] and count(app, DeliveryLink) == 1


def test_platform_reset_refused_with_orders(app, owner, fake_backup):
    _, secret, client = owner
    product_id = make_product(app)
    with app.app_context():
        db.session.add(Order(public_ref="HB-01234567", channel="api", product_id=product_id, price_usd=1))
        db.session.commit()
        assert platform_reset.busy_reason() == "reset_payments_present"

    assert client.post("/settings/reset", data=form(app, secret)).status_code == 409
    assert fake_backup == [] and count(app, Order) == 1


def test_failed_backup_aborts_the_reset(app, owner, monkeypatch):
    uid, secret, client = owner
    seed(app, uid)

    def broken(params, job):
        raise RuntimeError("pg_dump_failed: exit 1")

    monkeypatch.setitem(core.HANDLERS, "backup.create", dataclasses.replace(core.HANDLERS["backup.create"], fn=broken))
    resp = client.post("/settings/reset", data=form(app, secret))
    assert resp.status_code == 500
    assert count(app, Product) == 1 and count(app, User) == 2
    with app.app_context():
        assert db.session.scalar(db.select(AuditEvent).where(AuditEvent.action == "platform.reset_aborted"))
        assert not db.session.scalar(db.select(AuditEvent).where(AuditEvent.action == "platform.reset"))



@pytest.mark.parametrize("during, reason", [
    ("job", "reset_jobs_running"),  # the worker started a job while pg_dump ran
    ("product", "reset_data_changed"),  # a row the backup does not contain
])
def test_work_started_during_the_backup_aborts_the_reset(app, owner, monkeypatch, during, reason):
    uid, secret, client = owner
    seed(app, uid)

    def backup_while_busy(params, job):
        if during == "job":
            db.session.add(Job(type="links.expire", status="running", params={}, attempts=1, max_attempts=2,
                               timeout_s=60))
        else:
            db.session.add(Product(name="Added mid-backup", kind="action_only", bundle_mode="pool",
                                   buyer_title="x", buyer_instructions="", default_ttl_h=24, default_max_views=3,
                                   is_active=True))
        db.session.commit()
        return {"file": "hub_test.dump", "size": 1}

    monkeypatch.setitem(core.HANDLERS, "backup.create",
                        dataclasses.replace(core.HANDLERS["backup.create"], fn=backup_while_busy))
    resp = client.post("/settings/reset", data=form(app, secret))
    assert resp.status_code == 409
    assert count(app, User) == 2 and count(app, Integration) == 1  # nothing deleted
    with app.app_context():
        aborted = db.session.scalar(db.select(AuditEvent).where(AuditEvent.action == "platform.reset_aborted"))
        assert aborted.details == {"reason": reason, "backup": "hub_test.dump"}
        assert db.session.get(User, uid).session_version == 1  # still signed in, nothing changed

# ── The reset ───────────────────────────────────────────────────────────────
def test_reset_wipes_the_data_keeps_one_account_and_signs_out(app, owner, fake_backup):
    uid, secret, client = owner
    seeded = seed(app, uid)
    with app.app_context():
        audit_before = db.session.scalar(db.select(db.func.count()).select_from(AuditEvent))
        version_before = db.session.get(User, uid).session_version

    resp = client.post("/settings/reset", data=form(app, secret))
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/login")
    assert len(fake_backup) == 1
    signin = client.get(resp.headers["Location"]).get_data(as_text=True)  # the sign-in page says what happened
    assert "The platform was reset" in signin or "Platforma została zresetowana" in signin

    for model in (Product, StockItem, DeliveryLink, Integration, Job, SitePage):
        assert count(app, model) == 0, model
    assert count(app, User) == 1 and count(app, Project) == 1  # the default project stays
    assert count(app, Role) >= 3
    with app.app_context():
        assert db.session.scalar(db.select(Project.slug)) == platform_reset.DEFAULT_PROJECT_SLUG
        settings = {row.key: row.value for row in db.session.scalars(db.select(AppSetting))}
        assert set(settings) == {platform_reset.LAST_RESET_KEY}
        assert settings[platform_reset.LAST_RESET_KEY]["backup"] == "hub_test.dump"
        me = db.session.get(User, uid)
        # the authenticator stays: with it removed, anyone knowing the password could enrol first
        assert me.mfa_secret_enc and me.mfa_last_step and me.must_change_password
        assert me.session_version == version_before + 1
        assert db.session.get(User, seeded["other"]) is None
        # audit log: nothing removed; the deleted user's events keep their label; the reset is recorded
        assert db.session.scalar(db.select(db.func.count()).select_from(AuditEvent)) > audit_before
        old = db.session.scalar(db.select(AuditEvent).where(AuditEvent.action == "test.event"))
        assert old.actor_id is None and old.actor_label
        event = db.session.scalar(db.select(AuditEvent).where(AuditEvent.action == "platform.reset"))
        assert event.actor_id == uid and event.details["backup"] == "hub_test.dump"
        assert event.details["deleted_products"] == 1 and event.details["deleted_users"] == 1
        assert event.details["deleted_stock_items"] == 2 and event.details["deleted_projects"] == 1
        assert event.details["deleted_integrations"] == 1
        # one count per table: none dropped by the audit scrubber (api_tokens, secret_refs are renamed)
        assert len([k for k in event.details if k.startswith("deleted_")]) == len(platform_reset.preview(me))
        assert {"deleted_api_access", "deleted_stored_credentials"} <= set(event.details)

    # the old browser session is gone; signing in again asks for the password, then the authenticator code
    assert client.get("/settings/").status_code == 302
    fresh = app.test_client()
    from tests.conftest import csrf_token

    token = csrf_token(fresh)
    again = fresh.post("/login", data={"email": "owner@example.com", "password": PASSWORD, "csrf_token": token})
    assert again.status_code == 302 and again.headers["Location"].endswith("/login/mfa")


def test_reset_never_returns_secrets(app, owner, fake_backup):
    uid, secret, client = owner
    html = client.get("/settings/reset").get_data(as_text=True)
    assert secret not in html and PASSWORD not in html
