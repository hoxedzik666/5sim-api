"""First-run setup wizard: the empty-users gate, the one-time code, owner creation and TOTP hand-off.

Offline and deterministic: the one-time code lives in an injected fakeredis, so no real Redis or
network is touched. The wizard is shared by `create_panel_app`, so it is exercised on the WAF panel
and asserted to be wired for the infra admin too.
"""

from __future__ import annotations

from typing import Any

import fakeredis
import sqlalchemy as sa

from panels.tests.conftest import Browser


def _db():
    from panels.common.extensions import db

    return db


def _with_redis(app: Any) -> Any:
    app.extensions["setup_redis"] = fakeredis.FakeRedis()
    return app


def _issue_code(app: Any) -> str:
    from panels.common import setup_views

    with app.app_context():
        return setup_views.generate_code()


def _at_admin(app: Any) -> Browser:
    """A browser that has passed the one-time-code step and is at the owner-details step."""
    code = _issue_code(app)
    b = Browser(app)
    r = b.post("/setup/", {"code": code})
    assert r.status_code == 302 and r.headers["Location"].endswith("/setup/admin"), r.headers.get("Location")
    return b


def _users(app: Any) -> list[Any]:
    from panels.waf_panel.models import User

    with app.app_context():
        return list(_db().session.scalars(sa.select(User)).all())


# ── gate ───────────────────────────────────────────────────────────────────────────────────────
def test_uninitialised_redirects_guarded_route_to_setup(app):
    b = Browser(app)
    r = b.get("/")
    assert r.status_code == 302 and r.headers["Location"].endswith("/setup/")


def test_setup_form_is_served_while_uninitialised(app):
    page = Browser(app).get("/setup/")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert 'name="code"' in body and "<script" not in body and "style=" not in body


def test_healthz_is_not_redirected(app):
    assert app.test_client().get("/healthz").status_code == 200


def test_setup_still_behind_client_cert_gate(app):
    assert app.test_client().get("/setup/").status_code == 403  # no X-Client-Verify header


# ── code step ────────────────────────────────────────────────────────────────────────────────────
def test_wrong_code_is_rejected(app):
    _with_redis(app)
    _issue_code(app)
    b = Browser(app)
    r = b.post("/setup/", {"code": "0000-0000-0000"})
    assert r.status_code == 401
    assert _users(app) == []


def test_code_is_single_use(app):
    code = _issue_code(_with_redis(app))
    assert Browser(app).post("/setup/", {"code": code}).status_code == 302
    assert Browser(app).post("/setup/", {"code": code}).status_code == 401  # already consumed


def test_admin_step_requires_the_code_first(app):
    _with_redis(app)
    r = Browser(app).get("/setup/admin")
    assert r.status_code == 302 and r.headers["Location"].endswith("/setup/")


# ── owner creation ─────────────────────────────────────────────────────────────────────────────
def test_wizard_creates_exactly_one_owner_and_audits(app):
    from panels.waf_panel.models import AuditEvent

    _with_redis(app)
    b = _at_admin(app)
    r = b.post("/setup/admin", {"email": "Owner@Example.test", "password": "a long owner password",
                                "confirm_password": "a long owner password"})
    assert r.status_code == 302 and r.headers["Location"] == "/login/totp"  # existing TOTP enrolment

    users = _users(app)
    assert len(users) == 1 and users[0].role == "owner" and users[0].email == "owner@example.test"
    assert not users[0].mfa_enrolled  # TOTP is still to be enrolled

    with app.app_context():
        rows = _db().session.scalars(sa.select(AuditEvent).where(AuditEvent.action == "users.created")).all()
        assert len(rows) == 1 and rows[0].actor_label == "setup"
        assert rows[0].after == {"email": "owner@example.test", "role": "owner"}
        assert "a long owner password" not in str([(r.before, r.after) for r in rows])


def test_setup_is_closed_once_initialised(app):
    _with_redis(app)
    b = _at_admin(app)
    assert b.post("/setup/admin", {"email": "owner@example.test", "password": "a long owner password",
                                   "confirm_password": "a long owner password"}).status_code == 302
    # the gate is now inert: /setup redirects to login and a guarded route is no longer redirected
    assert Browser(app).get("/setup/").status_code == 302
    assert Browser(app).get("/login").status_code == 200
    assert Browser(app).get("/").status_code == 302  # unauthenticated -> login, not -> setup


def test_weak_password_is_rejected(app):
    _with_redis(app)
    b = _at_admin(app)
    r = b.post("/setup/admin", {"email": "owner@example.test", "password": "short",
                                "confirm_password": "short"})
    assert r.status_code == 422
    assert _users(app) == []


def test_bad_email_is_rejected(app):
    _with_redis(app)
    b = _at_admin(app)
    r = b.post("/setup/admin", {"email": "not-an-email", "password": "a long owner password",
                                "confirm_password": "a long owner password"})
    assert r.status_code == 422
    assert _users(app) == []


def test_mismatched_passwords_are_rejected(app):
    _with_redis(app)
    b = _at_admin(app)
    r = b.post("/setup/admin", {"email": "owner@example.test", "password": "a long owner password",
                                "confirm_password": "a different long password"})
    assert r.status_code == 422
    assert _users(app) == []


# ── CSRF / same-origin ────────────────────────────────────────────────────────────────────────
def test_code_post_requires_csrf(app):
    code = _issue_code(_with_redis(app))
    r = Browser(app).post("/setup/", {"code": code}, csrf=False)
    assert r.status_code == 400
    assert _users(app) == []


def test_admin_post_requires_csrf(app):
    _with_redis(app)
    b = _at_admin(app)
    r = b.post("/setup/admin", {"email": "owner@example.test", "password": "a long owner password",
                                "confirm_password": "a long owner password"}, csrf=False)
    assert r.status_code == 400
    assert _users(app) == []


# ── CLI setup-code ───────────────────────────────────────────────────────────────────────────────
def test_setup_code_cli_prints_once_and_then_closes(app, make_user, capsys):
    from panels.common import cli

    _with_redis(app)
    assert cli.setup_code(app) == 0
    out = capsys.readouterr()
    assert "setup code:" in out.out and "password" not in out.out.lower()
    make_user()  # once an owner exists the command refuses and points at create-owner
    assert cli.setup_code(app) == 1
    assert "already exists" in capsys.readouterr().err


# ── wired into a second panel ────────────────────────────────────────────────────────────────────
def test_wizard_is_wired_for_infra_admin(app, panel_config):
    from panels.infra_admin.app import create_app

    infra = create_app(panel_config)
    b = Browser(infra)
    assert b.get("/").status_code == 302  # a guarded route is redirected to the wizard
    page = b.get("/setup/")
    assert page.status_code == 200 and 'name="code"' in page.get_data(as_text=True)
