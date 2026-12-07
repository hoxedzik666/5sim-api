"""Fixtures: a throwaway PostgreSQL cluster and redis-server under /tmp, migrated once per session.

Set PANELS_TEST_DATABASE_URL (superuser URL of an empty database) to use an existing server instead.
Nothing outside the temporary directories is touched; both servers are stopped at the end.
"""

from __future__ import annotations

import glob
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
from collections.abc import Iterator
from typing import Any

import pyotp
import pytest
import sqlalchemy as sa
from cryptography.fernet import Fernet

PG_ROLES = ("waf_panel", "waf_publisher", "event_sink", "infra_admin")
FERNET_KEY = Fernet.generate_key().decode()
SEED_TIME = 1_800_000_000.0  # fixed TOTP clock (step boundaries are deterministic)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _pg_bin() -> str | None:
    found = sorted(glob.glob("/usr/lib/postgresql/*/bin/initdb"))
    return os.path.dirname(found[-1]) if found else None


@pytest.fixture(scope="session")
def pg_url() -> Iterator[str]:
    url = os.environ.get("PANELS_TEST_DATABASE_URL")
    if url:
        yield url
        return
    bindir = _pg_bin()
    if bindir is None:
        pytest.skip("PostgreSQL binaries not found (set PANELS_TEST_DATABASE_URL)")
    tmp = tempfile.mkdtemp(prefix="panels-pg-", dir="/tmp")  # noqa: S108 - throwaway test cluster
    as_root = os.geteuid() == 0
    prefix = ["runuser", "-u", "postgres", "--"] if as_root else []
    if as_root:
        shutil.chown(tmp, "postgres", "postgres")
    data, port = os.path.join(tmp, "data"), _free_port()
    subprocess.run([*prefix, f"{bindir}/initdb", "-D", data, "-U", "waf", "--auth=trust", "-E", "UTF8"],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    opts = f"-p {port} -k {tmp} -c listen_addresses=127.0.0.1 -c fsync=off -c full_page_writes=off"
    subprocess.run([*prefix, f"{bindir}/pg_ctl", "-D", data, "-o", opts, "-l", os.path.join(tmp, "log"), "-w", "start"],
                   check=True, stdout=subprocess.DEVNULL)
    try:
        admin = sa.create_engine(f"postgresql+psycopg2://waf@127.0.0.1:{port}/postgres", isolation_level="AUTOCOMMIT")
        with admin.connect() as conn:
            conn.execute(sa.text("CREATE DATABASE waf_test"))
            for role in PG_ROLES:
                conn.execute(sa.text(f"CREATE ROLE {role} LOGIN"))
        admin.dispose()
        yield f"postgresql+psycopg2://waf@127.0.0.1:{port}/waf_test"
    finally:
        subprocess.run([*prefix, f"{bindir}/pg_ctl", "-D", data, "-m", "immediate", "-w", "stop"],
                       check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture(scope="session")
def engine(pg_url: str) -> Iterator[sa.engine.Engine]:
    from panels import migrate

    eng = sa.create_engine(pg_url)
    migrate.upgrade(eng)
    yield eng
    eng.dispose()


_TABLES = ("auth_throttle", "stepup_grants", "publish_requests", "published_snapshots", "config_versions", "events",
           "payloads", "ip_reputation", "audit_events", "users")
_APPEND_ONLY = ("audit_events", "config_versions", "published_snapshots")


@pytest.fixture()
def clean(engine: sa.engine.Engine) -> Iterator[None]:
    with engine.begin() as conn:
        for t in _APPEND_ONLY:
            conn.execute(sa.text(f"ALTER TABLE waf.{t} DISABLE TRIGGER USER"))
        conn.execute(sa.text("TRUNCATE " + ", ".join(f"waf.{t}" for t in _TABLES) + " RESTART IDENTITY CASCADE"))
        for t in _APPEND_ONLY:
            conn.execute(sa.text(f"ALTER TABLE waf.{t} ENABLE TRIGGER USER"))
    yield


@pytest.fixture()
def panel_config(pg_url: str) -> Any:
    from panels.config import PanelConfig

    u = sa.engine.make_url(pg_url)
    return PanelConfig(env="test", db_host=u.host or "127.0.0.1", db_port=u.port or 5432, db_name=u.database or "",
                       db_user=u.username or "waf", db_password=u.password, secret_key="test-secret-key-0123456789",
                       fernet_keys=(FERNET_KEY,), require_client_cert=True, trusted_proxies=0)


@pytest.fixture()
def app(clean: None, panel_config: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    from panels.common import auth
    from panels.waf_panel.app import create_app

    clock = {"t": SEED_TIME}
    monkeypatch.setattr(auth, "_now", lambda: clock["t"])
    application = create_app(panel_config)
    application.extensions["test_clock"] = clock
    # No long-lived app context: requests must not share `g` (Flask-WTF caches the token there).
    yield application


class Browser:
    """Test client that sends what the mgmt-gateway sends (verified client cert, same Origin)."""

    def __init__(self, app: Any, cert: bool = True, cn: str | None = "owner-laptop") -> None:
        self.app = app
        self.c = app.test_client()
        if cert:
            self.c.environ_base["HTTP_X_CLIENT_VERIFY"] = "SUCCESS"
            if cn:
                self.c.environ_base["HTTP_X_CLIENT_CERT_CN"] = cn
        self.c.environ_base["HTTP_ORIGIN"] = "http://localhost"

    def get(self, url: str, **kw: Any) -> Any:
        return self.c.get(url, **kw)

    def token(self) -> str:
        page = self.c.get("/login", follow_redirects=True).get_data(as_text=True)
        m = re.search(r'name="csrf-token" content="([^"]+)"', page)
        assert m, "no csrf token on page"
        return m.group(1)

    def post(self, url: str, data: dict[str, Any] | None = None, csrf: bool = True, **kw: Any) -> Any:
        payload = dict(data or {})
        if csrf:
            payload.setdefault("csrf_token", self.token())
        return self.c.post(url, data=payload, **kw)


def totp_code(secret: str, offset_steps: int = 0) -> str:
    return pyotp.TOTP(secret, interval=30).at(SEED_TIME + 30 * offset_steps)


@pytest.fixture()
def make_user(app: Any) -> Any:
    from panels.common import crypto
    from panels.common.auth import hash_password
    from panels.common.extensions import db
    from panels.waf_panel.models import User

    def _make(email: str = "owner@example.test", role: str = "owner", password: str = "correct horse battery",
              enrolled: bool = True, cn: str | None = None) -> tuple[Any, str]:
        secret = pyotp.random_base32()
        with app.app_context():
            user = User(email=email, role=role, password_hash=hash_password(password),
                        totp_secret_enc=crypto.encrypt(secret) if enrolled else None, client_cert_cn=cn)
            db.session.add(user)
            db.session.commit()
            db.session.refresh(user)
            db.session.expunge(user)
        return user, secret

    return _make


@pytest.fixture()
def login(app: Any) -> Any:
    def _login(browser: Browser, email: str, secret: str, password: str = "correct horse battery",
               step: int = -1) -> Any:
        r = browser.post("/login", {"email": email, "password": password})
        assert r.status_code == 302, r.get_data(as_text=True)[:500]
        return browser.post("/login/totp", {"code": totp_code(secret, step)})

    return _login


@pytest.fixture()
def signed_in(app: Any, make_user: Any, login: Any) -> Any:
    def _signed_in(role: str = "owner", email: str | None = None) -> tuple[Browser, Any, str]:
        user, secret = make_user(email=email or f"{role}@example.test", role=role)
        b = Browser(app)
        r = login(b, user.email, secret)
        assert r.status_code == 302 and r.headers["Location"] == "/", r.get_data(as_text=True)[:300]
        return b, user, secret

    return _signed_in


# ── Redis ─────────────────────────────────────────────────────────────────────────────────────────
@pytest.fixture(scope="session")
def redis_server() -> Iterator[tuple[str, int] | None]:
    exe = shutil.which("redis-server")
    if exe is None:
        yield None
        return
    tmp = tempfile.mkdtemp(prefix="panels-redis-", dir="/tmp")  # noqa: S108 - throwaway test server
    port = _free_port()
    proc = subprocess.Popen([exe, "--port", str(port), "--bind", "127.0.0.1", "--save", "", "--appendonly", "no",
                             "--dir", tmp], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        import redis

        client = redis.Redis(port=port)
        for _ in range(100):
            try:
                client.ping()
                break
            except redis.ConnectionError:
                time.sleep(0.05)
        yield ("127.0.0.1", port)
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture()
def redis_client(redis_server: tuple[str, int] | None) -> Iterator[Any]:
    if redis_server is None:
        import fakeredis

        client = fakeredis.FakeRedis()
    else:
        import redis

        client = redis.Redis(host=redis_server[0], port=redis_server[1])
    client.flushall()
    yield client
    client.flushall()
