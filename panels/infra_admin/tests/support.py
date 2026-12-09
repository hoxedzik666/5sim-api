"""Test support for the infra admin: a fake infra-status HTTP server and app/user fixtures.

`conftest.py` next to this file exposes the fixtures below together with the PostgreSQL fixtures of
`panels/tests/conftest.py` (`pg_url`, `engine`, `panel_config`).

`python -m panels.infra_admin.tests.support --port 18081 --token-file <file>` runs the fake on its
own for manual smoke tests.
"""

from __future__ import annotations

import copy
import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pyotp
import pytest
import sqlalchemy as sa

TOKEN = "infra-status-test-token-SECRETVALUE-0123456789"  # noqa: S105 - test value
PASSWORD = "correct horse battery"  # noqa: S105 - test value
NOW = int(time.time())


def _c(service: str, plane: str | None, app: str | None = None, state: str = "running", health: str | None = "healthy",
       restarts: int = 0, image: str | None = None) -> dict[str, Any]:
    return {"service": service, "name": f"platform-{service}-1", "plane": plane, "app": app, "state": state,
            "health": health, "image": image or f"platform/{service}:2026.12.1", "restart_count": restarts,
            "started_at": "2026-12-01T03:00:00.123456789Z"}


def default_state() -> dict[str, Any]:
    from panels.infra_admin.design import NETWORKS

    containers = [
        _c("cloudflared", "public", image="cloudflare/cloudflared:2025.4.0"),
        _c("waf-gateway", "public"),
        _c("shop", "application", "hub"),
        _c("web", "application", "hub"),
        _c("worker", "application", "hub", health=None),
        _c("worker-telegram", "application", "hub", health=None),
        _c("scheduler", "application", "hub", health=None, restarts=3),
        _c("db", "data", "hub", image="postgres:16-alpine"),
        _c("redis", "data", "hub", image="redis:7-alpine"),
        _c("waf-redis", "waf-control"),
        _c("waf-db", "waf-control"),
        _c("event-sink", "waf-control", health="starting"),
        _c("waf-publisher", "waf-control", health="unhealthy"),
        _c("waf-panel", "management"),
        _c("infra-admin", "management"),
        _c("infra-status", "management"),
        _c("socket-proxy", "management"),
        _c("mgmt-gateway", "management"),
        _c("migrate", "application", "hub", state="exited", health=None),
        _c("panels-migrate", "waf-control", state="exited", health=None),
    ]
    stats = [
        {"service": "web", "cpu_pct": 12.5, "mem_bytes": 200 * 2**20, "mem_limit": 512 * 2**20, "pids": 20, "pids_limit": 256},
        {"service": "shop", "cpu_pct": 140.0, "mem_bytes": 500 * 2**20, "mem_limit": 512 * 2**20, "pids": 250, "pids_limit": 256},
        {"service": "db", "cpu_pct": 0.0, "mem_bytes": 64 * 2**20, "mem_limit": None, "pids": 9, "pids_limit": None},
        {"service": "migrate", "cpu_pct": None, "mem_bytes": None, "mem_limit": None, "pids": None, "pids_limit": None},
    ]
    networks = [{"name": f"platform_{n.name}", "internal": n.internal, "subnet": n.subnet,
                 "members": sorted(n.members - {"migrate", "panels-migrate"})} for n in NETWORKS]
    host = {
        "wireguard": {"generated_at": NOW - 30, "peers": [
            {"name": "owner-laptop", "public_key": "AAAAbbbbCCCCddddEEEEffffGGGGhhhhIIIIjjjjKKK=", "latest_handshake": NOW - 12,
             "rx": 10 * 2**20, "tx": 3 * 2**20},
            {"name": None, "public_key": "ZZZZyyyyXXXXwwwwVVVVuuuuTTTTssssRRRRqqqqPPP=", "latest_handshake": 0, "rx": 0, "tx": 0},
        ]},
        "backups": {"generated_at": NOW - 30, "backups": [
            {"database": "hub", "file": "hub_20261207.dump", "size": 48 * 2**20, "mtime": NOW - 3600},
            {"database": "hub", "file": "hub_20261206.dump", "size": 47 * 2**20, "mtime": NOW - 90000},
            {"database": "waf", "file": "waf_20261205.dump", "size": 300 * 2**20, "mtime": NOW - 30 * 3600},
        ], "last_restore_test": NOW - 2 * 86400,
            "offsite": {"last_backup_ok": NOW - 600, "last_offsite_ok": NOW - 590, "last_offsite_snapshot": "cf877dec0123",
                        "last_check_ok": NOW - 3 * 86400, "last_restore_ok": True, "last_restore_test": NOW - 2 * 86400,
                        "last_restore_duration_s": 12.4, "last_run_ok": True, "last_run_finished_at": NOW - 590,
                        "last_run_error": None}},
        "certs": {"generated_at": NOW - 30, "certs": [
            {"name": "mgmt-server", "subject": "CN=infra.internal", "not_after": NOW + 200 * 86400},
            {"name": "mgmt-client-ca", "subject": "CN=Platform client CA", "not_after": NOW + 3000 * 86400},
            {"name": "mgmt-client-crl", "subject": "CN=Platform client CA", "not_after": NOW + 10 * 86400},
        ]},
    }
    return {"/v1/containers": containers, "/v1/stats": stats, "/v1/networks": networks, "/v1/host": host}


class _Quiet(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        return


class FakeInfraStatus:
    """Serves the infra-status API from `self.state`; records every request."""

    def __init__(self, token: str = TOKEN, port: int = 0) -> None:
        self.token = token
        self.state = default_state()
        self.overrides: dict[str, tuple[int, Any]] = {}  # path -> (status, body or raw bytes)
        self.restart_reply: tuple[int, Any] | None = None  # None = 202 {"restarted": true}
        self.requests: list[dict[str, Any]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, status: int, body: Any) -> None:
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")  # stop() must make the fake unreachable at once
                self.close_connection = True
                if status in (301, 302):
                    self.send_header("Location", "http://127.0.0.1:1/elsewhere")
                self.end_headers()
                self.wfile.write(data)

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = raw
                fake.requests.append({"method": method, "path": self.path, "headers": dict(self.headers), "body": body})
                if self.headers.get("Authorization") != f"Bearer {fake.token}":
                    self._send(401, {"error": "unauthorized"})
                    return
                if self.path in fake.overrides:
                    self._send(*fake.overrides[self.path])
                    return
                if method == "GET" and self.path in fake.state:
                    self._send(200, fake.state[self.path])
                    return
                if method == "POST" and self.path.startswith("/v1/restart/"):
                    service = self.path.rsplit("/", 1)[1]
                    if fake.restart_reply is not None:
                        self._send(*fake.restart_reply)
                    else:
                        self._send(202, {"service": service, "restarted": True})
                    return
                self._send(404, {"error": "not_found"})

            def do_GET(self) -> None:  # noqa: N802
                self._handle("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._handle("POST")

        self.server = _Quiet(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    def start(self) -> FakeInfraStatus:
        self._thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def posts(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["method"] == "POST"]

    def reset_state(self) -> None:
        self.state = copy.deepcopy(default_state())


# ── fixtures ────────────────────────────────────────────────────────────────────────────────────
INFRA_TABLES = ("auth_throttle", "stepup_grants", "onboarding_requests", "audit_events", "users")


@pytest.fixture()
def fake_status() -> Iterator[FakeInfraStatus]:
    fake = FakeInfraStatus().start()
    try:
        yield fake
    finally:
        fake.stop()


@pytest.fixture()
def infra_clean(engine: sa.engine.Engine) -> Iterator[None]:
    with engine.begin() as conn:
        conn.execute(sa.text("ALTER TABLE infra.audit_events DISABLE TRIGGER USER"))
        conn.execute(sa.text("TRUNCATE " + ", ".join(f"infra.{t}" for t in INFRA_TABLES) + " RESTART IDENTITY CASCADE"))
        conn.execute(sa.text("ALTER TABLE infra.audit_events ENABLE TRIGGER USER"))
    yield


@pytest.fixture()
def infra_app(infra_clean: None, panel_config: Any, fake_status: FakeInfraStatus, monkeypatch: pytest.MonkeyPatch) -> Any:
    from panels.common import auth
    from panels.infra_admin.app import create_app
    from panels.tests.conftest import SEED_TIME

    clock = {"t": SEED_TIME}
    monkeypatch.setattr(auth, "_now", lambda: clock["t"])
    cfg = panel_config.with_overrides(infra_status_url=fake_status.url, infra_status_token=TOKEN)
    application = create_app(cfg)
    application.extensions["test_clock"] = clock
    return application


@pytest.fixture()
def infra_user(infra_app: Any) -> Any:
    from panels.common import crypto
    from panels.common.auth import hash_password
    from panels.common.extensions import db
    from panels.infra_admin.models import User

    def _make(email: str = "owner@example.test", role: str = "owner", password: str = PASSWORD) -> tuple[Any, str]:
        secret = pyotp.random_base32()
        with infra_app.app_context():
            user = User(email=email, role=role, password_hash=hash_password(password), totp_secret_enc=crypto.encrypt(secret))
            db.session.add(user)
            db.session.commit()
            db.session.refresh(user)
            db.session.expunge(user)
        return user, secret

    return _make


@pytest.fixture()
def infra_signed_in(infra_app: Any, infra_user: Any) -> Any:
    from panels.tests.conftest import Browser, totp_code

    def _signed_in(role: str = "owner", email: str | None = None) -> tuple[Any, Any, str]:
        user, secret = infra_user(email=email or f"{role}@example.test", role=role)
        b = Browser(infra_app)
        r = b.post("/login", {"email": user.email, "password": PASSWORD})
        assert r.status_code == 302, r.get_data(as_text=True)[:300]
        r = b.post("/login/totp", {"code": totp_code(secret, -1)})
        assert r.status_code == 302 and r.headers["Location"] == "/", r.get_data(as_text=True)[:300]
        return b, user, secret

    return _signed_in


def audit_rows(engine: sa.engine.Engine, prefix: str = "") -> list[Any]:
    with engine.connect() as conn:
        return conn.execute(sa.text(
            "SELECT action, target, actor_label, after, request_id FROM infra.audit_events WHERE action LIKE :p ORDER BY id"
        ), {"p": prefix + "%"}).all()


if __name__ == "__main__":  # manual smoke: fake infra-status on a fixed port
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18081)
    parser.add_argument("--token-file", required=True)
    ns = parser.parse_args()
    with open(ns.token_file, encoding="utf-8") as fh:
        token = fh.read().strip()
    srv = FakeInfraStatus(token=token, port=ns.port)
    print(f"fake infra-status on {srv.url}", flush=True)
    srv.server.serve_forever()
