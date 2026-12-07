from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from flask import Flask
from flask.testing import FlaskClient

from panels.infra_status import docker_api
from panels.infra_status.app import create_app
from panels.infra_status.config import RESTART_ALLOW_LIST, Settings

from .fake_docker import PROJECT, FakeDocker

TOKEN = "test-token-0123456789abcdef-XYZ"


@pytest.fixture(autouse=True)
def _short_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    # Keep the slow/drip fault tests fast; production values are asserted in test_docker_client.
    monkeypatch.setattr(docker_api, "READ_TIMEOUT", 1.0)
    monkeypatch.setattr(docker_api, "CALL_DEADLINE", 2.0)


@pytest.fixture
def fake_docker() -> Iterator[FakeDocker]:
    fake = FakeDocker().start()
    try:
        yield fake
    finally:
        fake.stop()


@pytest.fixture
def host_dir(tmp_path: Path) -> Path:
    d = tmp_path / "host-status"
    d.mkdir()
    return d


@pytest.fixture
def make_app(fake_docker: FakeDocker, host_dir: Path) -> Callable[..., Flask]:
    def _make(**overrides: Any) -> Flask:
        values: dict[str, Any] = {
            "docker_proxy_url": fake_docker.url,
            "compose_project": PROJECT,
            "allow_restarts": True,
            "restart_allow": RESTART_ALLOW_LIST,
            "host_status_dir": str(host_dir),
            "token": TOKEN,
        }
        values.update(overrides)
        app = create_app(Settings(**values))
        app.testing = True
        return app

    return _make


@pytest.fixture
def client(make_app: Callable[..., Flask]) -> FlaskClient:
    return make_app().test_client()


@pytest.fixture
def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def all_logs(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    """Capture every logger at DEBUG (including requests/urllib3) for leak assertions."""
    caplog.set_level(logging.DEBUG)
    return caplog
