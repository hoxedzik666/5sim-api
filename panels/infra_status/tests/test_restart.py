from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

import pytest
from flask import Flask
from flask.testing import FlaskClient

from .conftest import TOKEN
from .fake_docker import IDS, FakeDocker

BODY = {"actor": "owner@example.test", "request_id": "req-123"}


def _restart_lines(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    out = []
    for rec in caplog.records:
        msg = rec.getMessage()
        if rec.name == "panels.infra_status" and msg.startswith("restart_attempt "):
            assert "\n" not in msg and "\r" not in msg
            out.append(json.loads(msg[len("restart_attempt "):]))
    return out


@pytest.fixture
def logs(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.INFO, logger="panels.infra_status")
    return caplog


def test_restart_single_container(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker,
                                  logs: pytest.LogCaptureFixture) -> None:
    resp = client.post("/v1/restart/web", headers=auth, json=BODY)
    assert resp.status_code == 202
    assert resp.get_json() == {"service": "web", "restarted": True}
    assert fake_docker.restarted == [IDS["web"]]
    assert ("POST", f"/containers/{IDS['web']}/restart?t=10") in fake_docker.requests
    assert _restart_lines(logs) == [
        {"service": "web", "actor": "owner@example.test", "request_id": "req-123", "outcome": "restarted"}
    ]
    assert TOKEN not in logs.text


def test_restarts_disabled(make_app: Callable[..., Flask], auth: dict[str, str], fake_docker: FakeDocker,
                           logs: pytest.LogCaptureFixture) -> None:
    client = make_app(allow_restarts=False).test_client()
    resp = client.post("/v1/restart/web", headers=auth, json=BODY)
    assert resp.status_code == 403
    assert resp.get_json() == {"error": "restarts_disabled"}
    assert fake_docker.requests == []
    assert _restart_lines(logs)[0]["outcome"] == "restarts_disabled"


@pytest.mark.parametrize(
    "service",
    ["db", "redis", "cloudflared", "socket-proxy", "infra-status", "infra-admin", "mgmt-gateway",
     "waf-redis", "waf-db", "migrate", "panels-migrate", "postgres", "unknown-service"],
)
def test_not_allowed(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker, service: str,
                     logs: pytest.LogCaptureFixture) -> None:
    resp = client.post(f"/v1/restart/{service}", headers=auth, json=BODY)
    assert resp.status_code == 403
    assert resp.get_json() == {"error": "service_not_allowed"}
    assert fake_docker.requests == []
    assert _restart_lines(logs) == [{"service": service, "actor": BODY["actor"], "request_id": "req-123",
                                     "outcome": "service_not_allowed"}]


def test_env_narrowing(make_app: Callable[..., Flask], auth: dict[str, str], fake_docker: FakeDocker) -> None:
    client = make_app(restart_allow=frozenset({"web"})).test_client()
    assert client.post("/v1/restart/waf-gateway", headers=auth, json=BODY).status_code == 403
    assert client.post("/v1/restart/web", headers=auth, json=BODY).status_code == 202
    assert fake_docker.restarted == [IDS["web"]]


def test_settings_cannot_widen_past_deny_list(make_app: Callable[..., Flask], auth: dict[str, str],
                                               fake_docker: FakeDocker) -> None:
    # Even a Settings object built by hand with "db" in it cannot restart a denied service.
    client = make_app(restart_allow=frozenset({"db", "web"})).test_client()
    assert client.post("/v1/restart/db", headers=auth, json=BODY).status_code == 403
    assert fake_docker.restarted == []


def test_unknown_service(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker,
                         logs: pytest.LogCaptureFixture) -> None:
    # "shop" is allowed but only runs in another Compose project: never touched.
    resp = client.post("/v1/restart/shop", headers=auth, json=BODY)
    assert resp.status_code == 404
    assert resp.get_json() == {"error": "unknown_service"}
    assert fake_docker.restarted == []
    assert _restart_lines(logs)[0]["outcome"] == "unknown_service"


def test_unknown_service_with_proxy_ignoring_filters(client: FlaskClient, auth: dict[str, str],
                                                     fake_docker: FakeDocker) -> None:
    fake_docker.ignore_filters = True
    assert client.post("/v1/restart/shop", headers=auth, json=BODY).status_code == 404
    assert client.post("/v1/restart/web", headers=auth, json=BODY).status_code == 202
    assert fake_docker.restarted == [IDS["web"]]


def test_ambiguous_service(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker,
                           logs: pytest.LogCaptureFixture) -> None:
    resp = client.post("/v1/restart/worker", headers=auth, json=BODY)
    assert resp.status_code == 409
    assert resp.get_json() == {"error": "ambiguous_service"}
    assert fake_docker.restarted == []
    assert _restart_lines(logs)[0]["outcome"] == "ambiguous_service"


def test_lookup_uses_both_labels(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker) -> None:
    client.post("/v1/restart/web", headers=auth, json=BODY)
    method, path = fake_docker.requests[0]
    assert method == "GET" and path.startswith("/containers/json?")
    from urllib.parse import parse_qs, urlsplit

    labels = json.loads(parse_qs(urlsplit(path).query)["filters"][0])["label"]
    assert labels == ["com.docker.compose.project=platform", "com.docker.compose.service=web"]


@pytest.mark.parametrize(
    "path",
    [
        "/v1/restart/../containers/json",
        "/v1/restart/web/../db",
        "/v1/restart/web%2F..%2Fdb",
        "/v1/restart/..%2F..%2Finfo",
        "/v1/restart/%2e%2e",
        "/v1/restart/WEB",
        "/v1/restart/web%0A",
        "/v1/restart/web%0D%0Aoutcome=restarted",
        "/v1/restart/web%00",
        "/v1/restart/web,db",
        "/v1/restart/web=x",
        '/v1/restart/web"',
        "/v1/restart/web%22,%22label%22:[%22x",
        "/v1/restart/web%20",
        "/v1/restart/-web",
        "/v1/restart/web.service",
        "/v1/restart/" + "a" * 64,
        "/v1/restart/%E2%80%AEweb",
        "/v1/restart/",
    ],
)
def test_path_injection(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker, path: str,
                        logs: pytest.LogCaptureFixture) -> None:
    resp = client.post(path, headers=auth, json=BODY)
    assert resp.status_code in (400, 403, 404, 405)
    assert resp.mimetype == "application/json"
    assert fake_docker.requests == []
    assert fake_docker.restarted == []
    for line in _restart_lines(logs):
        assert line["outcome"] != "restarted"


@pytest.mark.parametrize(
    "body",
    [None, "not json", [], {}, {"actor": ""}, {"actor": 7}, {"actor": "\x00\x01"}, {"actor": "a", "request_id": 5}],
)
def test_invalid_body(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker, body: Any,
                      logs: pytest.LogCaptureFixture) -> None:
    if body is None:
        resp = client.post("/v1/restart/web", headers=auth)
    elif isinstance(body, str):
        resp = client.post("/v1/restart/web", headers={**auth, "Content-Type": "application/json"}, data=body)
    else:
        resp = client.post("/v1/restart/web", headers=auth, json=body)
    assert resp.status_code == 400
    assert resp.get_json() == {"error": "invalid_body"}
    assert fake_docker.requests == []
    assert _restart_lines(logs)[0]["outcome"] == "invalid_body"


def test_oversize_body(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker,
                       logs: pytest.LogCaptureFixture) -> None:
    resp = client.post("/v1/restart/web", headers=auth, json={"actor": "a" * 10000})
    assert resp.status_code == 400
    assert fake_docker.requests == []
    assert _restart_lines(logs)[0]["outcome"] == "invalid_body"


def test_request_id_optional(client: FlaskClient, auth: dict[str, str], logs: pytest.LogCaptureFixture) -> None:
    assert client.post("/v1/restart/web", headers=auth, json={"actor": "owner"}).status_code == 202
    assert _restart_lines(logs)[0]["request_id"] is None


def test_log_fields_are_sanitized(client: FlaskClient, auth: dict[str, str], logs: pytest.LogCaptureFixture) -> None:
    body = {
        "actor": "eve\n2026-12-07 INFO restart_attempt {\"outcome\": \"restarted\"}\x1b[31m‮" + "x" * 500,
        "request_id": "r\r\n" + "9" * 200,
        "extra": "ignored-field-value",
    }
    resp = client.post("/v1/restart/web", headers=auth, json=body)
    assert resp.status_code == 202
    lines = _restart_lines(logs)
    assert len(lines) == 1
    line = lines[0]
    assert line["outcome"] == "restarted"
    assert len(line["actor"]) == 128
    assert line["actor"].startswith("eve2026-12-07 INFO restart_attempt")
    assert "\x1b" not in line["actor"] and "‮" not in line["actor"]
    assert line["request_id"] == "r" + "9" * 63
    assert "ignored-field-value" not in logs.text
    raw = [r.getMessage() for r in logs.records if r.getMessage().startswith("restart_attempt")][0]
    assert raw.isascii() and raw.isprintable()


def test_restart_docker_failure(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker,
                                logs: pytest.LogCaptureFixture) -> None:
    fake_docker.faults[f"/containers/{IDS['web']}/restart"] = "500"
    resp = client.post("/v1/restart/web", headers=auth, json=BODY)
    assert resp.status_code == 502
    assert resp.get_json() == {"error": "docker_unavailable"}
    assert _restart_lines(logs)[0]["outcome"] == "docker_unavailable"


def test_restart_docker_down(make_app: Callable[..., Flask], auth: dict[str, str]) -> None:
    client = make_app(docker_proxy_url="http://127.0.0.1:9").test_client()
    resp = client.post("/v1/restart/web", headers=auth, json=BODY)
    assert resp.status_code == 502
