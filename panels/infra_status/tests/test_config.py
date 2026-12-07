from __future__ import annotations

import importlib
import logging
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from panels.infra_status.config import (
    RESTART_ALLOW_LIST,
    RESTART_DENY_LIST,
    ConfigError,
    load_settings,
)

from .conftest import TOKEN


def _token_file(tmp_path: Path, content: bytes) -> str:
    p = tmp_path / "token"
    p.write_bytes(content)
    return str(p)


def test_allow_list_matches_contract() -> None:
    expected = {
        "waf-gateway", "shop", "web", "worker", "worker-telegram", "scheduler", "waf-panel", "event-sink", "waf-publisher",
    }
    assert expected == RESTART_ALLOW_LIST
    assert not RESTART_ALLOW_LIST & RESTART_DENY_LIST
    for never in ("cloudflared", "socket-proxy", "infra-status", "infra-admin", "mgmt-gateway", "db", "redis",
                  "waf-redis", "waf-db", "migrate", "panels-migrate"):
        assert never in RESTART_DENY_LIST


def test_defaults(tmp_path: Path) -> None:
    s = load_settings({"INFRA_STATUS_TOKEN_FILE": _token_file(tmp_path, TOKEN.encode() + b"\n")})
    assert s.docker_proxy_url == "http://socket-proxy:2375"
    assert s.compose_project == "platform"
    assert s.host_status_dir == "/host-status"
    assert s.allow_restarts is True  # contract section 2: default 1 (D2)
    assert s.restart_allow == RESTART_ALLOW_LIST
    assert s.token == TOKEN
    assert TOKEN not in repr(s)


def test_token_strips_exactly_one_newline(tmp_path: Path) -> None:
    assert load_settings({"INFRA_STATUS_TOKEN_FILE": _token_file(tmp_path, TOKEN.encode())}).token == TOKEN
    assert load_settings({"INFRA_STATUS_TOKEN_FILE": _token_file(tmp_path, TOKEN.encode() + b"\r\n")}).token == TOKEN
    with pytest.raises(ConfigError):
        load_settings({"INFRA_STATUS_TOKEN_FILE": _token_file(tmp_path, TOKEN.encode() + b"\n\n")})


@pytest.mark.parametrize(
    "content",
    [b"", b"\n", b"short\n", b"has space in the token value\n", b"\xff" * 20, b"x" * 5000, b" " + TOKEN.encode()],
)
def test_bad_token_refused_without_echo(tmp_path: Path, content: bytes) -> None:
    with pytest.raises(ConfigError) as exc:
        load_settings({"INFRA_STATUS_TOKEN_FILE": _token_file(tmp_path, content)})
    text = str(exc.value)
    if content.strip():
        assert content.strip().decode("latin-1")[:12] not in text


def test_token_file_required(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_settings({})
    with pytest.raises(ConfigError) as exc:
        load_settings({"INFRA_STATUS_TOKEN_FILE": str(tmp_path / "missing")})
    assert "missing" not in str(exc.value)  # no path echo either


def test_plain_env_token_is_ignored(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_settings({"INFRA_STATUS_TOKEN": TOKEN})


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, RESTART_ALLOW_LIST),
        ("", RESTART_ALLOW_LIST),
        ("  ", RESTART_ALLOW_LIST),
        ("web, shop", {"web", "shop"}),
        ("web,db,cloudflared,socket-proxy,infra-status,unknown", {"web"}),
        ("db", set()),
    ],
)
def test_restart_allow_only_narrows(tmp_path: Path, value: str | None, expected: set[str]) -> None:
    env = {"INFRA_STATUS_TOKEN_FILE": _token_file(tmp_path, TOKEN.encode())}
    if value is not None:
        env["INFRA_RESTART_ALLOW"] = value
    assert load_settings(env).restart_allow == expected


@pytest.mark.parametrize(("value", "enabled"), [("1", True), ("0", False), ("", False), ("yes", False), ("true", False)])
def test_allow_restarts_flag(tmp_path: Path, value: str, enabled: bool) -> None:
    env = {"INFRA_STATUS_TOKEN_FILE": _token_file(tmp_path, TOKEN.encode()), "INFRA_ALLOW_RESTARTS": value}
    assert load_settings(env).allow_restarts is enabled


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("COMPOSE_PROJECT", "Platform"),
        ("COMPOSE_PROJECT", "plat form"),
        ("COMPOSE_PROJECT", 'p","label":["x'),
        ("DOCKER_PROXY_URL", "unix:///var/run/docker.sock"),
        ("DOCKER_PROXY_URL", "http://user:pw@socket-proxy:2375"),
        ("DOCKER_PROXY_URL", "http://socket-proxy:2375/?x=1"),
        ("HOST_STATUS_DIR", "relative/dir"),
    ],
)
def test_invalid_env_refused(tmp_path: Path, key: str, value: str) -> None:
    env = {"INFRA_STATUS_TOKEN_FILE": _token_file(tmp_path, TOKEN.encode()), key: value}
    with pytest.raises(ConfigError):
        load_settings(env)


@pytest.fixture
def restore_logger() -> Iterator[None]:
    logger = logging.getLogger("panels.infra_status")
    saved = (list(logger.handlers), logger.propagate, logger.level)
    sys.modules.pop("panels.infra_status.wsgi", None)
    try:
        yield
    finally:
        sys.modules.pop("panels.infra_status.wsgi", None)
        logger.handlers[:] = saved[0]
        logger.propagate, logger.level = saved[1], saved[2]


@pytest.mark.usefixtures("restore_logger")
def test_wsgi_refuses_to_start_without_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("INFRA_STATUS_TOKEN_FILE", raising=False)
    with pytest.raises(ConfigError):
        importlib.import_module("panels.infra_status.wsgi")


@pytest.mark.usefixtures("restore_logger")
def test_wsgi_starts_with_token(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("INFRA_STATUS_TOKEN_FILE", _token_file(tmp_path, TOKEN.encode() + b"\n"))
    module = importlib.import_module("panels.infra_status.wsgi")
    assert module.app.test_client().get("/healthz").status_code == 200
