from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from urllib.parse import parse_qs, urlsplit

import pytest
from flask import Flask
from flask.testing import FlaskClient

from panels.infra_status import docker_api, inventory

from .conftest import TOKEN
from .fake_docker import IDS, SECRET_MARKERS, FakeDocker

CONTAINER_KEYS = {"service", "name", "plane", "app", "state", "health", "image", "restart_count", "started_at"}
STATS_KEYS = {"service", "cpu_pct", "mem_bytes", "mem_limit", "pids", "pids_limit"}
NETWORK_KEYS = {"name", "internal", "subnet", "members"}

ALLOWED_DOCKER_CALLS = [
    re.compile(r"^GET /containers/json\?"),
    re.compile(r"^GET /containers/[0-9a-f]{64}/json$"),
    re.compile(r"^GET /containers/[0-9a-f]{64}/stats\?stream=false$"),
    re.compile(r"^GET /networks\?"),
    re.compile(r"^GET /networks/[0-9a-f]{64}$"),
    re.compile(r"^POST /containers/[0-9a-f]{64}/restart\?t=10$"),
]


def _assert_no_secrets(text: str) -> None:
    for marker in (*SECRET_MARKERS, TOKEN):
        assert marker not in text, marker


def _assert_docker_calls_allowed(fake: FakeDocker) -> None:
    for method, path in fake.requests:
        line = f"{method} {path}"
        assert any(p.match(line) for p in ALLOWED_DOCKER_CALLS), line
        query = parse_qs(urlsplit(path).query)
        if "filters" in query:
            labels = json.loads(query["filters"][0])["label"]
            assert "com.docker.compose.project=platform" in labels
        if path.startswith("/containers/json"):
            assert query.get("all") == ["1"]


def test_containers_shape(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker) -> None:
    resp = client.get("/v1/containers", headers=auth)
    assert resp.status_code == 200
    rows = resp.get_json()
    assert isinstance(rows, list)
    assert all(set(r) == CONTAINER_KEYS for r in rows)
    services = [r["service"] for r in rows]
    assert services == sorted(services)
    assert "shop" not in services  # other Compose project
    assert sorted(services) == ["db", "scheduler", "waf-gateway", "web", "worker", "worker"]
    gw = next(r for r in rows if r["service"] == "waf-gateway")
    assert gw == {
        "service": "waf-gateway",
        "name": "platform-waf-gateway",
        "plane": "edge",
        "app": "hub",
        "state": "running",
        "health": "healthy",
        "image": "waf-gateway:2026.12",
        "restart_count": 2,
        "started_at": "2026-12-07T09:00:00.123456789Z",
    }
    web = next(r for r in rows if r["service"] == "web")
    assert web["health"] is None  # no healthcheck
    sched = next(r for r in rows if r["service"] == "scheduler")
    assert sched["state"] == "exited"
    assert sched["started_at"] is None  # Docker's zero time
    _assert_docker_calls_allowed(fake_docker)


def test_stats_shape(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker) -> None:
    resp = client.get("/v1/stats", headers=auth)
    assert resp.status_code == 200
    rows = resp.get_json()
    assert all(set(r) == STATS_KEYS for r in rows)
    gw = next(r for r in rows if r["service"] == "waf-gateway")
    # cgroup v2: (400-200)/(2000-1000) * 2 cpus * 100; usage - inactive_file
    assert gw == {
        "service": "waf-gateway",
        "cpu_pct": 40.0,
        "mem_bytes": 80 * 2**20,
        "mem_limit": 512 * 2**20,
        "pids": 5,
        "pids_limit": 64,
    }
    web = next(r for r in rows if r["service"] == "web")
    # cgroup v1: percpu length as cpu count, total_inactive_file wins over cache, no limits
    assert web == {"service": "web", "cpu_pct": 40.0, "mem_bytes": 40 * 2**20, "mem_limit": None, "pids": 3, "pids_limit": None}
    sched = next(r for r in rows if r["service"] == "scheduler")
    assert sched == {"service": "scheduler", "cpu_pct": None, "mem_bytes": None, "mem_limit": None, "pids": None, "pids_limit": None}
    assert not any(p.endswith(f"/{IDS['scheduler']}/stats?stream=false") for _, p in fake_docker.requests)
    _assert_docker_calls_allowed(fake_docker)


def test_cpu_and_memory_edge_cases() -> None:
    assert inventory.cpu_percent({}) is None
    assert inventory.cpu_percent({"cpu_stats": {"cpu_usage": {"total_usage": 5}, "system_cpu_usage": 10},
                                  "precpu_stats": {"cpu_usage": {"total_usage": 5}, "system_cpu_usage": 10}}) == 0.0
    assert inventory.memory_bytes({"memory_stats": {"usage": 100, "stats": {"inactive_file": 500}}}) == 100
    assert inventory.memory_bytes({"memory_stats": {"usage": 100, "stats": {"cache": 30}}}) == 70
    assert inventory.memory_bytes({"memory_stats": {"usage": True}}) is None
    assert inventory.memory_bytes({"memory_stats": {}}) is None


def test_networks_shape(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker) -> None:
    resp = client.get("/v1/networks", headers=auth)
    assert resp.status_code == 200
    rows = resp.get_json()
    assert all(set(r) == NETWORK_KEYS for r in rows)
    assert rows == [
        {"name": "platform_data-hub", "internal": True, "subnet": "172.30.11.0/24", "members": ["db", "web", "worker"]},
        # the foreign container attached to edge is not a member (not in the project)
        {"name": "platform_edge", "internal": False, "subnet": "172.30.0.0/24", "members": ["waf-gateway"]},
    ]
    _assert_docker_calls_allowed(fake_docker)


def test_proxy_ignoring_filters_still_scoped(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker) -> None:
    fake_docker.ignore_filters = True  # a misbehaving proxy returns everything
    services = [r["service"] for r in client.get("/v1/containers", headers=auth).get_json()]
    assert "shop" not in services
    names = [r["name"] for r in client.get("/v1/networks", headers=auth).get_json()]
    assert "other_default" not in names


def test_no_secret_reaches_any_response_or_log(
    client: FlaskClient, auth: dict[str, str], all_logs: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    bodies = []
    for path in ("/v1/containers", "/v1/stats", "/v1/networks", "/v1/host"):
        resp = client.get(path, headers=auth)
        assert resp.status_code == 200
        bodies.append(resp.get_data(as_text=True))
        bodies.append(str(dict(resp.headers)))
    resp = client.post("/v1/restart/web", headers=auth, json={"actor": "owner@example.test", "request_id": "r1"})
    assert resp.status_code == 202
    bodies.append(resp.get_data(as_text=True))
    out = capsys.readouterr()
    _assert_no_secrets("\n".join(bodies))
    _assert_no_secrets(all_logs.text)
    _assert_no_secrets(out.out + out.err)
    # No label other than the three allowed ones is echoed
    assert "config-hash" not in "\n".join(bodies)
    assert "abc123" not in "\n".join(bodies)


@pytest.mark.parametrize("path", ["/v1/containers", "/v1/stats", "/v1/networks"])
def test_docker_down_is_502(make_app: Callable[..., Flask], auth: dict[str, str], path: str,
                            all_logs: pytest.LogCaptureFixture) -> None:
    client = make_app(docker_proxy_url="http://127.0.0.1:9").test_client()
    resp = client.get(path, headers=auth)
    assert resp.status_code == 502
    assert resp.get_json() == {"error": "docker_unavailable"}
    assert "reason=unreachable" in all_logs.text


@pytest.mark.parametrize(
    ("fault_path", "fault", "reason"),
    [
        ("/containers/json", "500", "status_500"),
        ("/containers/json", "redirect", "status_302"),
        ("/containers/json", "oversize", "response_too_large"),
        ("/containers/json", "garbage", "invalid_json"),
        ("/containers/json", "list_not_array", "unexpected_shape"),
        ("/containers/json", "slow", "timeout"),
        ("/containers/json", "drip", "timeout"),
        (f"/containers/{IDS['waf-gateway']}/json", "500", "status_500"),
        (f"/containers/{IDS['waf-gateway']}/json", "oversize", "response_too_large"),
    ],
)
def test_docker_faults_are_502(
    client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker, all_logs: pytest.LogCaptureFixture,
    fault_path: str, fault: str, reason: str,
) -> None:
    fake_docker.faults[fault_path] = fault
    started = time.monotonic()
    resp = client.get("/v1/containers", headers=auth)
    elapsed = time.monotonic() - started
    assert resp.status_code == 502
    if fault == "drip":
        assert elapsed < 3.0  # overall deadline (2 s in tests) beats the 4 s byte drip
    assert resp.get_json() == {"error": "docker_unavailable"}
    assert f"reason={reason}" in all_logs.text
    assert not any("/evil" in p for _, p in fake_docker.requests)  # redirect not followed
    _assert_no_secrets(resp.get_data(as_text=True) + all_logs.text)


def test_stats_and_network_faults(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker) -> None:
    fake_docker.faults[f"/containers/{IDS['web']}/stats"] = "500"
    assert client.get("/v1/stats", headers=auth).status_code == 502
    fake_docker.faults.clear()
    fake_docker.faults["/networks"] = "garbage"
    assert client.get("/v1/networks", headers=auth).status_code == 502


def test_production_timeouts() -> None:
    assert docker_api.CONNECT_TIMEOUT == 2.0
    assert docker_api.RESTART_STOP_TIMEOUT == 10


def test_invalid_ids_never_used_in_paths() -> None:
    client = docker_api.DockerClient("http://127.0.0.1:9")
    for bad in ("../../info", "abc", "A" * 64, IDS["web"] + "/../x"):
        with pytest.raises(docker_api.DockerError, match="invalid_id"):
            client.inspect_container(bad)
        with pytest.raises(docker_api.DockerError, match="invalid_id"):
            client.restart_container(bad)


def test_container_with_bogus_id_is_skipped(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker) -> None:
    entry = fake_docker.state["containers"][IDS["db"]]
    entry["summary"]["Id"] = "../../../info"
    services = [r["service"] for r in client.get("/v1/containers", headers=auth).get_json()]
    assert "db" not in services
    assert not any("info" in p for _, p in fake_docker.requests)
