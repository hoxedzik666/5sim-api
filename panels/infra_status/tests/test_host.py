from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest
from flask import Flask
from flask.testing import FlaskClient

from panels.infra_status.host_status import HOST_FILE_MAX_BYTES

WIREGUARD = {
    "generated_at": 1765100000,
    "peers": [
        {"name": "laptop", "public_key": "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU=", "latest_handshake": 1765099990,
         "rx": 1024, "tx": 2048, "private_key": "PRIVATE-KEY-MUST-NOT-LEAK", "endpoint": "203.0.113.7:51820"},
        {"name": None, "public_key": "eHl6", "latest_handshake": 0, "rx": 0, "tx": 0},
        "not-a-dict",
    ],
}
BACKUPS = {
    "generated_at": 1765100000,
    "backups": [{"database": "hub", "file": "hub-20261207.sql.gz", "size": 12345, "mtime": 1765090000,
                 "path": "/var/backups/SECRET-PATH"}],
    "last_restore_test": None,
}
CERTS = {"generated_at": 1765100000, "certs": [{"name": "mgmt-server", "subject": "CN=waf.internal", "not_after": 1800000000,
                                                "pem": "-----BEGIN PRIVATE KEY-----"}]}


def _write(d: Path, name: str, doc: object) -> None:
    (d / name).write_text(json.dumps(doc))


def test_host_full(client: FlaskClient, auth: dict[str, str], host_dir: Path) -> None:
    _write(host_dir, "wireguard.json", WIREGUARD)
    _write(host_dir, "backups.json", BACKUPS)
    _write(host_dir, "certs.json", CERTS)
    resp = client.get("/v1/host", headers=auth)
    assert resp.status_code == 200
    data = resp.get_json()
    assert set(data) == {"wireguard", "backups", "certs"}
    assert data["wireguard"] == {
        "generated_at": 1765100000,
        "peers": [
            {"name": "laptop", "public_key": "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU=", "latest_handshake": 1765099990,
             "rx": 1024, "tx": 2048},
            {"name": None, "public_key": "eHl6", "latest_handshake": 0, "rx": 0, "tx": 0},
        ],
    }
    assert data["backups"] == {
        "generated_at": 1765100000,
        "backups": [{"database": "hub", "file": "hub-20261207.sql.gz", "size": 12345, "mtime": 1765090000}],
        "last_restore_test": None,
        "offsite": None,
    }
    assert data["certs"] == {"generated_at": 1765100000,
                             "certs": [{"name": "mgmt-server", "subject": "CN=waf.internal", "not_after": 1800000000}]}
    text = resp.get_data(as_text=True)
    for leak in ("PRIVATE-KEY-MUST-NOT-LEAK", "203.0.113.7", "SECRET-PATH", "BEGIN PRIVATE KEY"):
        assert leak not in text


OFFSITE_IN = {
    "last_backup_ok": 1765100000, "last_offsite_ok": 1765100005, "last_offsite_snapshot": "cf877dec",
    "last_check_ok": 1765000000, "last_restore_ok": True, "last_restore_test": 1764900000,
    "last_restore_duration_s": 12.4, "last_run_ok": False, "last_run_finished_at": 1765100006,
    "last_run_error": "dump_failed\u202e" + "x" * 300,
    "repository": "s3:https://REPO-URL-MUST-NOT-LEAK/bucket", "password_file": "/etc/platform/restic.pass",
}


def test_host_backups_offsite_allow_list(client: FlaskClient, auth: dict[str, str], host_dir: Path) -> None:
    _write(host_dir, "backups.json", {**BACKUPS, "offsite": OFFSITE_IN})
    resp = client.get("/v1/host", headers=auth)
    off = resp.get_json()["backups"]["offsite"]
    assert set(off) == {"last_backup_ok", "last_offsite_ok", "last_offsite_snapshot", "last_check_ok", "last_restore_ok",
                        "last_restore_test", "last_restore_duration_s", "last_run_ok", "last_run_finished_at",
                        "last_run_error"}
    assert off["last_offsite_snapshot"] == "cf877dec"
    assert off["last_restore_ok"] is True and off["last_run_ok"] is False
    assert off["last_restore_duration_s"] == 12.4
    assert off["last_run_error"].startswith("dump_failed") and len(off["last_run_error"]) <= 120
    assert "\u202e" not in off["last_run_error"]
    text = resp.get_data(as_text=True)
    assert "REPO-URL-MUST-NOT-LEAK" not in text and "restic.pass" not in text


@pytest.mark.parametrize(
    "bad",
    [
        {"last_offsite_snapshot": "../../etc"},
        {"last_offsite_snapshot": "CF877DEC"},
        {"last_restore_ok": "yes"},
        {"last_offsite_ok": -5},
        {"last_offsite_ok": True},
    ],
)
def test_host_backups_offsite_bad_types(client: FlaskClient, auth: dict[str, str], host_dir: Path,
                                        bad: dict[str, object]) -> None:
    (host_dir / "backups.json").write_text(json.dumps({**BACKUPS, "offsite": bad}))
    off = client.get("/v1/host", headers=auth).get_json()["backups"]["offsite"]
    assert all(v is None for v in off.values())


def test_host_backups_offsite_nan_rejects_file(client: FlaskClient, auth: dict[str, str], host_dir: Path) -> None:
    (host_dir / "backups.json").write_text(json.dumps({**BACKUPS, "offsite": {"last_restore_duration_s": float("nan")}}))
    assert client.get("/v1/host", headers=auth).get_json()["backups"] is None


def test_host_backups_offsite_not_object(client: FlaskClient, auth: dict[str, str], host_dir: Path) -> None:
    _write(host_dir, "backups.json", {**BACKUPS, "offsite": ["x"]})
    assert client.get("/v1/host", headers=auth).get_json()["backups"]["offsite"] is None


def test_host_missing_files(client: FlaskClient, auth: dict[str, str]) -> None:
    assert client.get("/v1/host", headers=auth).get_json() == {"wireguard": None, "backups": None, "certs": None}


def test_host_dir_missing(make_app: Callable[..., Flask], auth: dict[str, str], tmp_path: Path) -> None:
    client = make_app(host_status_dir=str(tmp_path / "nope")).test_client()
    assert client.get("/v1/host", headers=auth).get_json() == {"wireguard": None, "backups": None, "certs": None}


@pytest.mark.parametrize(
    "content",
    [
        b"{not json",
        b"[]",
        b'"string"',
        b'{"generated_at": 1}',
        b'{"peers": {"a": 1}}',
        b'{"peers": [], "generated_at": NaN}',
        b"\xff\xfe\x00",
        b"[" * 100000 + b"]" * 100000,
    ],
)
def test_host_invalid(client: FlaskClient, auth: dict[str, str], host_dir: Path, content: bytes) -> None:
    (host_dir / "wireguard.json").write_bytes(content)
    _write(host_dir, "certs.json", CERTS)
    data = client.get("/v1/host", headers=auth).get_json()
    assert data["wireguard"] is None
    assert data["certs"] is not None


def test_host_oversize(client: FlaskClient, auth: dict[str, str], host_dir: Path) -> None:
    big = {"generated_at": 1, "backups": [{"database": "x" * 100, "file": "f", "size": 1, "mtime": 1}] * 5000}
    raw = json.dumps(big).encode()
    assert len(raw) > HOST_FILE_MAX_BYTES
    (host_dir / "backups.json").write_bytes(raw)
    assert client.get("/v1/host", headers=auth).get_json()["backups"] is None


def test_host_wrong_field_types_become_null(client: FlaskClient, auth: dict[str, str], host_dir: Path) -> None:
    _write(host_dir, "certs.json", {"generated_at": "yesterday", "certs": [{"name": 5, "subject": "s\x1b[31m", "not_after": -1}]})
    certs = client.get("/v1/host", headers=auth).get_json()["certs"]
    assert certs == {"generated_at": None, "certs": [{"name": None, "subject": "s[31m", "not_after": None}]}


def test_host_symlink_not_followed(client: FlaskClient, auth: dict[str, str], host_dir: Path, tmp_path: Path) -> None:
    target = tmp_path / "secret.json"
    target.write_text(json.dumps({"generated_at": 1, "certs": [{"name": "LEAKED-VIA-SYMLINK"}]}))
    os.symlink(target, host_dir / "certs.json")
    resp = client.get("/v1/host", headers=auth)
    assert resp.get_json()["certs"] is None
    assert "LEAKED-VIA-SYMLINK" not in resp.get_data(as_text=True)


def test_host_non_regular_files(client: FlaskClient, auth: dict[str, str], host_dir: Path) -> None:
    (host_dir / "wireguard.json").mkdir()
    os.mkfifo(host_dir / "certs.json")  # must not block
    data = client.get("/v1/host", headers=auth).get_json()
    assert data["wireguard"] is None
    assert data["certs"] is None


@pytest.mark.parametrize(
    "path",
    ["/v1/host/../../etc/passwd", "/v1/host/wireguard.json", "/v1/host?file=../../etc/passwd", "/v1/host/%2e%2e%2fetc"],
)
def test_host_never_takes_paths_from_requests(client: FlaskClient, auth: dict[str, str], path: str) -> None:
    resp = client.get(path, headers=auth)
    assert "root:" not in resp.get_data(as_text=True)
    if resp.status_code == 200:
        assert set(resp.get_json()) == {"wireguard", "backups", "certs"}
    else:
        assert resp.status_code == 404
