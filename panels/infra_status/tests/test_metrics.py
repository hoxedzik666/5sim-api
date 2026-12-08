"""GET /metrics (INFRA_V2_CONTRACTS D9): auth, exposition format, bounded labels, no leaks."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path

import pytest
from flask import Flask
from flask.testing import FlaskClient

from panels.infra_status import metrics
from panels.infra_status.config import ConfigError, load_settings

from .conftest import TOKEN
from .fake_docker import IDS, SECRET_MARKERS, FakeDocker

METRICS_TOKEN = "metrics-only-token-0123456789-abc"

ALLOWED_LABELS = {"service", "plane", "app", "health", "file", "database", "name", "peer"}
_NAME = r"[a-zA-Z_:][a-zA-Z0-9_:]*"
_SAMPLE_RE = re.compile(
    rf'\A(?P<name>{_NAME})(?:\{{(?P<labels>(?:[a-zA-Z_][a-zA-Z0-9_]*="(?:[^"\\\n]|\\.)*",?)*)\}})? '
    r"(?P<value>-?(?:\d+(?:\.\d+)?(?:e[+-]?\d+)?|NaN|\+Inf|-Inf))\Z"
)
_LABEL_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\\n]|\\.)*)"')

# Only read-only Docker calls; /metrics never restarts or touches networks.
ALLOWED_DOCKER_CALLS = [
    re.compile(r"^GET /containers/json\?"),
    re.compile(r"^GET /containers/[0-9a-f]{64}/json$"),
    re.compile(r"^GET /containers/[0-9a-f]{64}/stats\?stream=false$"),
]


def parse(text: str) -> dict[str, list[tuple[dict[str, str], float]]]:
    """Strict parser for the subset we emit; fails the test on any malformed line."""
    assert text.endswith("\n")
    samples: dict[str, list[tuple[dict[str, str], float]]] = {}
    types: dict[str, str] = {}
    for line in text.splitlines():
        if line.startswith("# HELP "):
            continue
        if line.startswith("# TYPE "):
            _, _, name, kind = line.split(" ")
            assert kind in ("gauge", "counter")
            assert name not in types, f"duplicate TYPE {name}"
            types[name] = kind
            continue
        m = _SAMPLE_RE.match(line)
        assert m, f"malformed line: {line!r}"
        name = m.group("name")
        assert name in types, f"sample before TYPE: {name}"
        labels = dict(_LABEL_RE.findall(m.group("labels") or ""))
        samples.setdefault(name, []).append((labels, float(m.group("value"))))
    for name, rows in samples.items():
        keys = [tuple(sorted(lbl.items())) for lbl, _ in rows]
        assert len(keys) == len(set(keys)), f"duplicate series in {name}"
    return samples


def one(samples: dict[str, list[tuple[dict[str, str], float]]], metric: str, /, **labels: str) -> float:
    rows = [v for lbl, v in samples.get(metric, []) if all(lbl.get(k) == val for k, val in labels.items())]
    assert len(rows) == 1, (metric, labels, rows)
    return rows[0]


@pytest.fixture
def metrics_client(make_app: Callable[..., Flask]) -> FlaskClient:
    return make_app(metrics_token=METRICS_TOKEN).test_client()


def test_requires_token(client: FlaskClient) -> None:
    assert client.get("/metrics").status_code == 401
    resp = client.get("/metrics", headers={"Authorization": "Bearer wrong-token-wrong-token"})
    assert resp.status_code == 401
    assert resp.mimetype == "application/json"
    assert resp.headers["WWW-Authenticate"] == "Bearer"
    assert client.get("/metrics", headers={"Authorization": f"Basic {TOKEN}"}).status_code == 401


def test_main_token_accepted(client: FlaskClient, auth: dict[str, str]) -> None:
    resp = client.get("/metrics", headers=auth)
    assert resp.status_code == 200
    assert resp.headers["Content-Type"] == "text/plain; version=0.0.4; charset=utf-8"
    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"


def test_metrics_token_only_opens_metrics(metrics_client: FlaskClient, fake_docker: FakeDocker) -> None:
    m_auth = {"Authorization": f"Bearer {METRICS_TOKEN}"}
    assert metrics_client.get("/metrics", headers=m_auth).status_code == 200
    for path in ("/v1/containers", "/v1/stats", "/v1/networks", "/v1/host"):
        assert metrics_client.get(path, headers=m_auth).status_code == 401, path
    resp = metrics_client.post("/v1/restart/web", headers=m_auth, json={"actor": "x", "request_id": "r"})
    assert resp.status_code == 401
    assert fake_docker.restarted == []
    # The main token still works everywhere, including /metrics.
    assert metrics_client.get("/metrics", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
    assert metrics_client.get("/v1/containers", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


def test_metrics_method_not_allowed(client: FlaskClient, auth: dict[str, str]) -> None:
    resp = client.post("/metrics", headers=auth)
    assert resp.status_code == 405
    assert resp.mimetype == "application/json"


def test_container_metrics(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker) -> None:
    s = parse(client.get("/metrics", headers=auth).get_data(as_text=True))
    assert one(s, "platform_docker_up") == 1
    assert one(s, "platform_infra_status_container_errors") == 0
    services = {lbl["service"] for lbl, _ in s["platform_service_containers"]}
    assert services == {"db", "scheduler", "waf-gateway", "web", "worker"}  # not the foreign project's shop
    gw = {"service": "waf-gateway", "plane": "edge", "app": "hub"}
    assert one(s, "platform_service_containers", **gw) == 1
    assert one(s, "platform_service_containers_running", **gw) == 1
    assert one(s, "platform_service_containers_health", health="healthy", **gw) == 1
    assert one(s, "platform_service_containers_health", health="unhealthy", **gw) == 0
    assert one(s, "platform_container_restarts_total", **gw) == 2
    assert one(s, "platform_container_cpu_percent", **gw) == 40.0
    assert one(s, "platform_container_memory_bytes", **gw) == 80 * 2**20
    assert one(s, "platform_container_memory_limit_bytes", **gw) == 512 * 2**20
    assert one(s, "platform_container_pids", **gw) == 5
    assert one(s, "platform_container_pids_limit", **gw) == 64
    # Two worker replicas are one series per family (sums), health counts both.
    assert one(s, "platform_service_containers", service="worker") == 2
    assert one(s, "platform_service_containers_running", service="worker") == 2
    assert one(s, "platform_service_containers_health", service="worker", health="none") == 2
    assert one(s, "platform_container_memory_bytes", service="worker") == 2 * 80 * 2**20
    assert one(s, "platform_container_memory_limit_bytes", service="worker") == 2 * 512 * 2**20
    # web has no limits (cgroup v1 unlimited): no limit series rather than a fake number.
    assert not [lbl for lbl, _ in s["platform_container_memory_limit_bytes"] if lbl["service"] == "web"]
    assert not [lbl for lbl, _ in s["platform_container_pids_limit"] if lbl["service"] == "web"]
    # An exited service: counted, not running, no resource series, stats never requested.
    assert one(s, "platform_service_containers_running", service="scheduler") == 0
    assert not [lbl for lbl, _ in s["platform_container_cpu_percent"] if lbl["service"] == "scheduler"]
    assert not any(p.endswith(f"/{IDS['scheduler']}/stats?stream=false") for _, p in fake_docker.requests)
    for method, path in fake_docker.requests:
        line = f"{method} {path}"
        assert any(p.match(line) for p in ALLOWED_DOCKER_CALLS), line


def test_labels_bounded(client: FlaskClient, auth: dict[str, str], host_dir: Path) -> None:
    _write_host(host_dir)
    s = parse(client.get("/metrics", headers=auth).get_data(as_text=True))
    for name, rows in s.items():
        for labels, _ in rows:
            assert set(labels) <= ALLOWED_LABELS, (name, labels)
            for value in labels.values():
                assert re.fullmatch(r"[A-Za-z0-9._-]{0,64}", value), (name, value)


def test_hostile_label_values_are_reduced(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker) -> None:
    c = fake_docker.state["containers"][IDS["web"]]
    c["summary"]["Labels"]["com.docker.compose.service"] = 'web"} 1\nevil{a="' + "x" * 300
    c["summary"]["Labels"]["platform.plane"] = "app\\plane"
    text = client.get("/metrics", headers=auth).get_data(as_text=True)
    s = parse(text)
    services = {lbl["service"] for lbl, _ in s["platform_service_containers"]}
    assert not any(line.startswith("evil") for line in text.splitlines())  # no injected sample line
    reduced = [v for v in services if v.startswith("web_")]
    assert len(reduced) == 1 and len(reduced[0]) == 64
    assert {lbl["plane"] for lbl, _ in s["platform_service_containers"] if lbl["service"] == reduced[0]} == {"app_plane"}


def test_service_cap(client: FlaskClient, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(metrics, "MAX_SERVICES", 2)
    s = parse(client.get("/metrics", headers=auth).get_data(as_text=True))
    assert len(s["platform_service_containers"]) == 2
    assert one(s, "platform_infra_status_container_errors") > 0


def test_docker_down_still_serves_host_metrics(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker,
                                               host_dir: Path) -> None:
    _write_host(host_dir)
    fake_docker.faults["/containers/json"] = "500"
    resp = client.get("/metrics", headers=auth)
    assert resp.status_code == 200
    s = parse(resp.get_data(as_text=True))
    assert one(s, "platform_docker_up") == 0
    assert "platform_service_containers" not in s
    assert one(s, "platform_backup_last_time_seconds", database="hub") == 1765090000


def test_one_container_failing_is_skipped(client: FlaskClient, auth: dict[str, str], fake_docker: FakeDocker) -> None:
    fake_docker.faults[f"/containers/{IDS['db']}/json"] = "500"
    s = parse(client.get("/metrics", headers=auth).get_data(as_text=True))
    assert one(s, "platform_docker_up") == 1
    assert one(s, "platform_infra_status_container_errors") == 1
    assert one(s, "platform_service_containers", service="db") == 1
    assert one(s, "platform_service_containers", service="waf-gateway") == 1


WIREGUARD = {
    "generated_at": 1765100000,
    "peers": [
        {"name": "laptop", "public_key": "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU=", "latest_handshake": 1765099990,
         "rx": 1024, "tx": 2048, "private_key": "PRIVATE-KEY-MUST-NOT-LEAK", "endpoint": "203.0.113.7:51820"},
        {"name": None, "public_key": "a+b/cdefghijklmnopqrstuvwxyz0123456789ABCDE=", "latest_handshake": 0, "rx": 0, "tx": 0},
        {"name": "laptop", "public_key": "WFlaV1ZVVFNSUVBPTk1MS0pJSEdGRURDQkEwMTIzNDU=", "latest_handshake": 5, "rx": 1, "tx": 1},
    ],
}
BACKUPS = {
    "generated_at": 1765100000,
    "backups": [
        {"database": "hub", "file": "hub-20261207.dump", "size": 12345, "mtime": 1765090000, "path": "/var/backups/SECRET-PATH"},
        {"database": "hub", "file": "hub-20261206.dump", "size": 999, "mtime": 1765000000},
        {"database": "waf", "file": "waf-20261207.dump", "size": 77, "mtime": 1765080000},
    ],
    "last_restore_test": 1764000000,
}
CERTS = {
    "generated_at": 1765100000,
    "certs": [
        {"name": "mgmt-server", "subject": "CN=waf.internal", "not_after": 1800000000, "pem": "-----BEGIN PRIVATE KEY-----"},
        {"name": "mgmt-client-crl", "subject": "", "not_after": 1766000000},
    ],
}


def _write_host(d: Path) -> None:
    (d / "wireguard.json").write_text(json.dumps(WIREGUARD))
    (d / "backups.json").write_text(json.dumps(BACKUPS))
    (d / "certs.json").write_text(json.dumps(CERTS))


def test_host_metrics(client: FlaskClient, auth: dict[str, str], host_dir: Path) -> None:
    _write_host(host_dir)
    text = client.get("/metrics", headers=auth).get_data(as_text=True)
    s = parse(text)
    for kind in ("wireguard", "backups", "certs"):
        assert one(s, "platform_host_status_file_ok", file=kind) == 1
        assert one(s, "platform_host_status_generated_time_seconds", file=kind) == 1765100000
    assert one(s, "platform_backup_last_time_seconds", database="hub") == 1765090000  # newest file wins
    assert one(s, "platform_backup_last_size_bytes", database="hub") == 12345
    assert one(s, "platform_backup_files", database="hub") == 2
    assert one(s, "platform_backup_last_time_seconds", database="waf") == 1765080000
    assert one(s, "platform_backup_restore_test_time_seconds") == 1764000000
    assert one(s, "platform_cert_not_after_time_seconds", name="mgmt-server") == 1800000000
    assert one(s, "platform_cert_not_after_time_seconds", name="mgmt-client-crl") == 1766000000
    assert one(s, "platform_wireguard_peers") == 3
    assert one(s, "platform_wireguard_peer_latest_handshake_time_seconds", peer="laptop") == 1765099990
    assert one(s, "platform_wireguard_peer_latest_handshake_time_seconds", peer="laptop-2") == 5
    # Unnamed peer: short public-key prefix with URL-safe characters, never the whole key.
    assert one(s, "platform_wireguard_peer_latest_handshake_time_seconds", peer="pk-a-b_cdef") == 0
    assert one(s, "platform_wireguard_peer_receive_bytes_total", peer="laptop") == 1024
    assert one(s, "platform_wireguard_peer_transmit_bytes_total", peer="laptop") == 2048
    for leak in ("PRIVATE-KEY-MUST-NOT-LEAK", "203.0.113.7", "SECRET-PATH", "BEGIN PRIVATE", "hub-20261207",
                 "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU=", "CN=waf.internal"):
        assert leak not in text, leak


def test_host_files_missing(client: FlaskClient, auth: dict[str, str]) -> None:
    s = parse(client.get("/metrics", headers=auth).get_data(as_text=True))
    for kind in ("wireguard", "backups", "certs"):
        assert one(s, "platform_host_status_file_ok", file=kind) == 0
    assert "platform_backup_last_time_seconds" not in s
    assert "platform_wireguard_peers" not in s


def test_no_secret_in_metrics_or_logs(client: FlaskClient, auth: dict[str, str], host_dir: Path,
                                      all_logs: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    _write_host(host_dir)
    text = client.get("/metrics", headers=auth).get_data(as_text=True)
    captured = capsys.readouterr()
    everything = text + all_logs.text + captured.out + captured.err
    for marker in (*SECRET_MARKERS, TOKEN, METRICS_TOKEN, "img:1", "waf-gateway:2026.12", "platform-worker-1"):
        assert marker not in everything, marker


def test_metrics_token_file_config(tmp_path: Path) -> None:
    main = tmp_path / "token"
    main.write_bytes(TOKEN.encode())
    m = tmp_path / "metrics_token"
    m.write_bytes(METRICS_TOKEN.encode() + b"\n")
    s = load_settings({"INFRA_STATUS_TOKEN_FILE": str(main), "INFRA_STATUS_METRICS_TOKEN_FILE": str(m)})
    assert s.metrics_token == METRICS_TOKEN
    assert METRICS_TOKEN not in repr(s)
    assert load_settings({"INFRA_STATUS_TOKEN_FILE": str(main)}).metrics_token is None
    assert load_settings({"INFRA_STATUS_TOKEN_FILE": str(main), "INFRA_STATUS_METRICS_TOKEN_FILE": " "}).metrics_token is None
    m.write_bytes(b"short")
    with pytest.raises(ConfigError) as exc:
        load_settings({"INFRA_STATUS_TOKEN_FILE": str(main), "INFRA_STATUS_METRICS_TOKEN_FILE": str(m)})
    assert "INFRA_STATUS_METRICS_TOKEN_FILE" in str(exc.value)
    assert "short" not in str(exc.value)
    with pytest.raises(ConfigError):
        load_settings({"INFRA_STATUS_TOKEN_FILE": str(main), "INFRA_STATUS_METRICS_TOKEN_FILE": str(tmp_path / "missing")})


def test_label_value_helper() -> None:
    assert metrics.label_value(None) == ""
    assert metrics.label_value(5) == ""
    assert metrics.label_value("", "x") == "x"
    assert metrics.label_value("a b\"c\n") == "a_b_c_"
    assert len(metrics.label_value("z" * 500)) == 64
