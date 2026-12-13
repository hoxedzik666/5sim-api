"""Test fixtures: a real PostgreSQL test database (migrated from empty), fakeredis and a synchronous job queue.

Requires the dev containers (`docker compose -f docker-compose.dev.yml up -d db redis`) and
POSTGRES_HOST=localhost. The database is `<POSTGRES_DB>_test` (or TEST_DATABASE_URL) and is reset
at the start of every session.
"""
from __future__ import annotations

import os
import re
import time

import fakeredis
import pyotp
import pytest
from sqlalchemy import text

os.environ.setdefault("POSTGRES_HOST", "localhost")
os.environ.setdefault("LOG_FORMAT", "text")

from app import create_app  # noqa: E402
from app.config import TestConfig  # noqa: E402
from app.extensions import db  # noqa: E402

PASSWORD = "correct horse battery staple"
KEEP_TABLES = {"roles", "alembic_version"}


class Config(TestConfig):
    RQ_SYNC = True


SESSION_LOCK_KEY = 0x5D1A7E57  # pg advisory lock: one pytest session per test database at a time


@pytest.fixture(scope="session")
def app():
    from flask_migrate import upgrade

    application = create_app(Config)
    url = application.config["SQLALCHEMY_DATABASE_URI"]
    assert url.rsplit("/", 1)[-1].endswith("_test"), "refusing to run tests against a non-test database"
    with application.app_context():
        # Two pytest runs on the same test database (e.g. two agents) would drop each other's schema
        # mid-run; this session-level lock makes a second run wait until the first one finishes.
        lock = db.engine.connect()
        lock.execute(text("SELECT pg_advisory_lock(:key)"), {"key": SESSION_LOCK_KEY})
        lock.commit()
        db.session.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
        db.session.commit()
        upgrade()  # the real migrations, from an empty database
    try:
        yield application
    finally:
        lock.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": SESSION_LOCK_KEY})
        lock.close()


def clean_database(app) -> None:
    """Empty every table except KEEP_TABLES and restore the rows a migration seeds.

    The payment tables (migration 0014) have BEFORE TRUNCATE triggers that refuse TRUNCATE. Their user
    triggers are disabled only inside this one transaction and enabled again before COMMIT, so there is
    no switch the application could use in production (docs/superpowers/specs/xmr/01 §4.7).
    ALTER TABLE ... DISABLE TRIGGER needs the test user to own the tables; it does, because it creates
    them by running the migrations.
    """
    with app.app_context():
        tables = [t.name for t in db.metadata.sorted_tables if t.name not in KEEP_TABLES]
        # tgtype bit 32 = TRUNCATE trigger (TRIGGER_TYPE_TRUNCATE in PostgreSQL's pg_trigger.h).
        guarded = sorted(set(tables) & set(db.session.scalars(text(
            "SELECT DISTINCT c.relname FROM pg_trigger tg JOIN pg_class c ON c.oid = tg.tgrelid "
            "WHERE NOT tg.tgisinternal AND c.relnamespace = 'public'::regnamespace AND (tg.tgtype & 32) <> 0"))))
        for name in guarded:
            db.session.execute(text(f'ALTER TABLE "{name}" DISABLE TRIGGER USER'))
        db.session.execute(text("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE"))
        for name in guarded:
            db.session.execute(text(f'ALTER TABLE "{name}" ENABLE TRIGGER USER'))
        if "bot_runner_state" in tables:  # singleton row inserted by migration 0014
            db.session.execute(text("INSERT INTO bot_runner_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING"))
        db.session.commit()


@pytest.fixture(autouse=True)
def _clean(app):
    redis = fakeredis.FakeRedis()
    app.extensions["hub_redis"] = redis
    clean_database(app)
    yield
    with app.app_context():
        db.session.remove()


ONBOARDING_DONE = '{"shop": null, "site": null, "infra": null, "completed_at": "2026-12-12T00:00:00+00:00"}'


@pytest.fixture(autouse=True)
def _onboarding_completed(app, _clean):
    """Most tests are about an existing install: migration 0012 marks those as onboarded, so the panel
    does not redirect admins to /onboarding/. tests/test_onboarding.py deletes this row (pending)."""
    with app.app_context():
        db.session.execute(text("INSERT INTO app_settings (key, value, updated_at) "
                                "VALUES ('platform.onboarding', CAST(:v AS jsonb), now())"), {"v": ONBOARDING_DONE})
        db.session.commit()


@pytest.fixture(autouse=True)
def _no_redis_auth_probe(monkeypatch):
    """The /setup checks probe Redis over a real socket; no test does that."""
    from app.modules import setup

    monkeypatch.setattr(setup, "_probe_redis_auth", lambda url: "required")


@pytest.fixture(autouse=True)
def _redis_url_with_credentials(app, monkeypatch):
    """A protected-Redis URL, so the /setup checks do not depend on the developer's `.env`.

    Tests about a URL without credentials set their own with `monkeypatch.setitem`.
    """
    monkeypatch.setitem(app.config, "REDIS_URL", "redis://:test-only-redis-pass@redis:6379/0")


@pytest.fixture
def ctx(app):
    with app.test_request_context():
        yield


def make_user(app, email: str = "admin@example.com", role: str = "admin", *, mfa: bool = True,
              must_change: bool = False, password: str = PASSWORD):
    from app.common import crypto
    from app.common.auth import hash_password
    from app.common.auth import role as get_role
    from app.models import User

    with app.test_request_context():
        secret = pyotp.random_base32()
        user = User(email=email, display_name=email.split("@")[0], password_hash=hash_password(password),
                    is_active_flag=True, must_change_password=must_change, session_version=1,
                    mfa_secret_enc=crypto.encrypt(secret) if mfa else None)
        user.roles = [get_role(role)]
        db.session.add(user)
        db.session.commit()
        return user.id, secret


def csrf_token(client, path: str = "/login") -> str:
    # follow_redirects: with no users yet, /login sends the browser to the first-run wizard (/setup/).
    html = client.get(path, follow_redirects=True).get_data(as_text=True)
    match = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert match, f"no CSRF token on {path}"
    return match.group(1)


def totp_now(secret: str, offset_steps: int = 0) -> str:
    return pyotp.TOTP(secret).at(time.time() + offset_steps * 30)


class Session:
    """A logged-in browser: sends the CSRF token with every unsafe request."""

    def __init__(self, client):
        self.client = client
        self.token = csrf_token(client, "/account")

    def refresh(self) -> None:
        self.token = csrf_token(self.client, "/account")

    def get(self, path, **kw):
        return self.client.get(path, **kw)

    def _send(self, method, path, **kw):
        headers = dict(kw.pop("headers", {}) or {})
        headers.setdefault("X-CSRFToken", self.token)
        return getattr(self.client, method)(path, headers=headers, **kw)

    def post(self, path, **kw):
        return self._send("post", path, **kw)

    def patch(self, path, **kw):
        return self._send("patch", path, **kw)

    def put(self, path, **kw):
        return self._send("put", path, **kw)

    def delete(self, path, **kw):
        return self._send("delete", path, **kw)


def login(app, email: str, secret: str, password: str = PASSWORD, step_offset: int = 0):
    client = app.test_client()
    token = csrf_token(client)
    resp = client.post("/login", data={"email": email, "password": password, "csrf_token": token})
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/login/mfa"), resp.status_code
    token = csrf_token(client, "/login/mfa")
    resp = client.post("/login/mfa", data={"code": totp_now(secret, step_offset), "csrf_token": token})
    assert resp.status_code == 302, resp.get_data(as_text=True)[:500]
    return client


@pytest.fixture
def admin(app):
    uid, secret = make_user(app, "admin@example.com", "admin")
    return Session(login(app, "admin@example.com", secret))


@pytest.fixture
def operator(app):
    uid, secret = make_user(app, "operator@example.com", "operator")
    return Session(login(app, "operator@example.com", secret))


@pytest.fixture
def viewer(app):
    uid, secret = make_user(app, "viewer@example.com", "viewer")
    return Session(login(app, "viewer@example.com", secret))


@pytest.fixture
def rendered(app):
    """Names of the templates rendered during the test (assert on pages without matching their wording)."""
    from flask import template_rendered

    names: list[str] = []

    def record(sender, template, context, **extra):
        names.append(template.name)

    template_rendered.connect(record, app)
    yield names
    template_rendered.disconnect(record, app)
