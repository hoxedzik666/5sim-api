"""Pure parts of the infra admin (drift, status views, client) and the database side (migration,
grants, append-only audit, CLI)."""

from __future__ import annotations

import logging
import threading
from typing import Any

import pytest
import sqlalchemy as sa

from panels.infra_admin import design, status
from panels.infra_admin.client import InfraStatusClient, valid_base_url
from panels.infra_admin.tests.support import TOKEN, FakeInfraStatus, default_state


def design_rows(project: str = "platform") -> list[dict[str, Any]]:
    rows = [{"name": f"{project}_{n.name}", "internal": n.internal, "subnet": n.subnet, "members": sorted(n.members)}
            for n in design.NETWORKS]
    return rows


# ── drift ────────────────────────────────────────────────────────────────────────────────────────
def test_design_mirrors_infra_readme():
    names = [n.name for n in design.NETWORKS]
    assert names == ["edge", "app-hub-public", "admin-hub", "data-hub", "data-hub-shop", "egress-hub", "waf-gw",
                     "waf-mgmt", "waf-control", "mgmt-ingress", "mgmt", "status", "socket"]
    internal = {n.name for n in design.NETWORKS if not n.internal}
    assert internal == {"edge", "egress-hub", "mgmt-ingress"}
    assert len({n.subnet for n in design.NETWORKS}) == len(design.NETWORKS)
    by = {n.name: n.members for n in design.NETWORKS}
    assert "waf-gateway" not in by["admin-hub"] | by["mgmt"] | by["waf-control"]  # threat model C2
    assert by["socket"] == {"infra-status", "socket-proxy"}
    # ADR-018: the management gateway reaches waf-redis on its own network, never through waf-gw.
    assert by["waf-mgmt"] == {"mgmt-gateway", "waf-redis"} and "mgmt-gateway" not in by["waf-gw"]
    # Live test D3: the shop shares a data network with db and redis only, never with web or the workers.
    assert "shop" not in by["data-hub"] and by["data-hub-shop"] == {"shop", "db", "redis"}


def test_no_drift_for_the_design_itself():
    views = design.drift(design_rows())
    assert len(views) == len(design.NETWORKS) and not any(v.drift for v in views)


def test_project_prefix_follows_the_configured_project():
    views = design.drift(design_rows("v2test"), project="v2test")
    assert not any(v.drift for v in views)
    # Under the wrong project every network is unknown and every designed one is missing.
    assert all(v.drift for v in design.drift(design_rows("v2test")))


def test_one_shot_absence_is_not_drift():
    rows = design_rows()
    for r in rows:
        r["members"] = [m for m in r["members"] if m not in design.ONE_SHOT]
    views = {v.name: v for v in design.drift(rows)}
    assert not views["data-hub"].drift and views["data-hub"].one_shot_absent == ["migrate"]
    assert views["waf-control"].one_shot_absent == ["panels-migrate"]


def test_drift_kinds():
    rows = design_rows()
    by = {r["name"]: r for r in rows}
    by["platform_mgmt"]["members"].append("shop")              # unexpected member
    by["platform_status"]["members"].remove("infra-status")    # missing member
    by["platform_socket"]["internal"] = False                  # internal flag
    by["platform_waf-gw"]["subnet"] = "172.30.99.0/24"         # subnet
    rows.remove(by["platform_edge"])                           # missing network
    rows.append({"name": "platform_default", "internal": False, "subnet": "172.18.0.0/16", "members": ["shop"]})
    rows.append({"name": "bridge-without-prefix", "internal": None, "subnet": None, "members": []})
    views = {v.name: v for v in design.drift(rows)}
    assert views["mgmt"].unexpected == ["shop"] and views["mgmt"].drift
    assert views["status"].missing == ["infra-status"]
    assert views["socket"].internal_mismatch and not views["socket"].missing
    assert views["waf-gw"].subnet_mismatch
    assert not views["edge"].present and views["edge"].missing == ["cloudflared", "waf-gateway"]
    assert views["default"].expected is None and views["default"].drift
    assert views["bridge-without-prefix"].expected is None
    clean = {"app-hub-public", "admin-hub", "data-hub", "data-hub-shop", "egress-hub", "waf-control", "waf-mgmt",
             "mgmt-ingress"}
    assert {n for n, v in views.items() if not v.drift} == clean


def test_short_name():
    assert design.short_name("platform_edge") == "edge"
    assert design.short_name("other_edge") == "other_edge"
    assert design.short_name("v2test_edge", "v2test") == "edge"
    assert design.short_name("platform_edge", "v2test") == "platform_edge"
    assert design.short_name(None) is None


def test_restart_allow_list_matches_infra_status_constant():
    from panels.infra_status.config import RESTART_ALLOW_LIST, RESTART_DENY_LIST

    assert design.RESTART_ALLOW == RESTART_ALLOW_LIST
    assert not design.RESTART_ALLOW & RESTART_DENY_LIST


# ── status helpers ───────────────────────────────────────────────────────────────────────────────
def test_meters_and_formatting():
    assert [status.meter_step(p) for p in (None, 0, 0.1, 10, 10.1, 55, 99.9, 140)] == [0, 0, 10, 10, 20, 60, 100, 100]
    assert [status.meter_level(p) for p in (None, 10, 80, 95)] == ["ok", "ok", "warn", "crit"]
    assert status.fmt_bytes(None) == "—" and status.fmt_bytes(512) == "512 B" and status.fmt_bytes(3 * 2**20) == "3.0 MiB"
    assert status.fmt_duration(5) == "5 s" and status.fmt_duration(3 * 86400 + 7200) == "3 d 2 h"
    assert status.image_tag("reg:5000/a/b:1.2@sha256:" + "f" * 64) == "1.2"
    assert status.image_tag("b@sha256:" + "f" * 64) == "sha256:ffffffffffff"
    assert status.parse_ts("2026-12-01T03:00:00.123456789Z").microsecond == 123456


def test_status_views_drop_unknown_fields_and_bad_types():
    rows = status.containers([{"service": "web", "state": "bogus", "health": 5, "restart_count": -1, "Env": ["X=1"]},
                              "junk"])
    assert rows is not None and len(rows) == 1
    assert rows[0].state is None and rows[0].health is None and rows[0].restart_count is None
    assert not hasattr(rows[0], "Env") and rows[0].dot == "stopped"
    assert status.containers({"a": 1}) is None and status.stats("x") is None and status.networks(None) is None
    st = status.stats([{"service": "w", "cpu_pct": float("nan"), "mem_bytes": True, "mem_limit": 10, "pids": 5,
                        "pids_limit": 10}])
    assert st is not None and st[0].cpu.value is None and st[0].mem.value is None and st[0].pids.pct == 50.0


def test_backups_certs_wireguard_views():
    now = float(status.now_ts())
    host = default_state()["/v1/host"]
    rows, restore_age, restore_old = status.backups(host["backups"], now)
    by = {r.database: r for r in rows}
    assert not by["hub"].too_old and by["waf"].too_old and not restore_old
    assert status.backups({"generated_at": 1, "backups": [], "last_restore_test": None}, now)[0][0].too_old
    assert status.backups(None, now) is None and status.backups({"backups": "x"}, now) is None
    off = status.offsite(host["backups"], now)
    assert off is not None and off.offsite_level == "success" and off.run_level == "success"
    assert off.check_level == "success" and off.restore_level == "success" and off.snapshot == "cf877dec0123"
    assert status.offsite({"backups": []}, now) is None and status.offsite(None, now) is None
    old = status.offsite({"offsite": {"last_offsite_ok": int(now) - 3 * 3600, "last_run_ok": False,
                                      "last_run_error": "dump_failed", "last_restore_ok": False}}, now)
    assert old is not None and old.offsite_level == "warning" and old.run_level == "danger"
    assert old.run_error == "dump_failed" and old.restore_level == "danger" and old.check_level == "warning"
    never = status.offsite({"offsite": {"last_run_ok": "yes", "last_run_error": "x"}}, now)
    assert never is not None and never.offsite_level == "danger" and never.run_ok is None and never.run_error is None
    certs = {c.name: c for c in status.certs(host["certs"], now)}
    assert certs["mgmt-server"].level == "success" and certs["mgmt-client-crl"].level == "warning"
    missing = status.certs({"certs": []}, now)
    assert [c.level for c in missing] == ["danger", "danger", "danger"]
    expired = status.certs({"certs": [{"name": "mgmt-server", "not_after": int(now) - 10}]}, now)[0]
    assert expired.level == "danger" and expired.left < 0
    peers = status.wireguard(host["wireguard"], now)
    assert [p.level for p in peers] == ["success", "warning"] and peers[0].key_hint == "AAAAbbbb…"
    assert status.wireguard(None, now) is None


# ── client ───────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(("url", "ok"), [
    ("http://infra-status:8000", True), ("https://x.internal", True), ("http://u:p@h:1", False),
    ("http://h/path", False), ("ftp://h", False), ("http://h?q=1", False), ("", False), ("http://h:99999", False),
])
def test_base_url_validation(url, ok):
    assert valid_base_url(url) is ok


def test_client_not_configured_sends_nothing(fake_status):
    for client in (InfraStatusClient(fake_status.url, None), InfraStatusClient("http://user:pw@127.0.0.1:1", TOKEN)):
        assert client.get("/v1/containers").error == "not_configured"
        assert client.restart("web", "a", "b").outcome == "not_configured"
    assert fake_status.requests == []
    with pytest.raises(ValueError):
        InfraStatusClient(fake_status.url, TOKEN).get("/v1/../secrets")


def test_client_ignores_proxy_environment(fake_status, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    assert InfraStatusClient(fake_status.url, TOKEN).get("/v1/stats").ok


def test_client_caps_response_and_times_out(monkeypatch):
    from panels.infra_admin import client as client_mod

    fake = FakeInfraStatus().start()
    try:
        fake.overrides["/v1/host"] = (200, b"[" + b"1," * (client_mod.MAX_BODY_BYTES // 2) + b"1]")
        assert InfraStatusClient(fake.url, TOKEN).get("/v1/host").error == "too_large"
    finally:
        fake.stop()
    # a listener that never answers -> timeout
    import socket

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    monkeypatch.setattr(client_mod, "READ_TIMEOUT", 0.3)
    try:
        assert InfraStatusClient(f"http://127.0.0.1:{srv.getsockname()[1]}", TOKEN).get("/v1/stats").error == "timeout"
    finally:
        srv.close()


def test_client_against_real_infra_status(tmp_path, caplog):
    """End-to-end shape check: panel client -> real infra-status app -> fake Docker."""
    from werkzeug.serving import make_server

    from panels.infra_status.app import create_app as create_status_app
    from panels.infra_status.config import RESTART_ALLOW_LIST, Settings
    from panels.infra_status.tests.fake_docker import PROJECT, SECRET_MARKERS, FakeDocker

    caplog.set_level(logging.DEBUG)
    docker = FakeDocker().start()
    (tmp_path / "certs.json").write_text('{"generated_at": 1, "certs": [{"name": "mgmt-server", "not_after": 2}]}')
    app = create_status_app(Settings(docker_proxy_url=docker.url, compose_project=PROJECT, allow_restarts=True,
                                     restart_allow=RESTART_ALLOW_LIST, host_status_dir=str(tmp_path), token=TOKEN))
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = InfraStatusClient(f"http://127.0.0.1:{server.server_port}", TOKEN)
        containers = status.containers(client.get("/v1/containers").data)
        assert containers and all(r.service for r in containers)
        assert status.stats(client.get("/v1/stats").data) is not None
        nets = status.networks(client.get("/v1/networks").data)
        assert nets is not None and design.drift(nets)
        host = client.get("/v1/host").data
        assert status.host_section(host, "wireguard") is None and status.certs(status.host_section(host, "certs"), 3)
        assert client.restart("web", actor="owner@example.test", request_id="r1").ok
        refused = client.restart("db", actor="owner@example.test", request_id="r2")
        assert (refused.status, refused.outcome) == (403, "service_not_allowed")
        assert InfraStatusClient(client._base, "wrong-token-000000000000").get("/v1/stats").error == "unauthorized"
        blob = repr([containers, nets, host]) + caplog.text
        assert not [m for m in SECRET_MARKERS if m in blob] and TOKEN not in caplog.text
    finally:
        server.shutdown()
        docker.stop()


# ── database ─────────────────────────────────────────────────────────────────────────────────────
INFRA = ("users", "audit_events", "stepup_grants", "auth_throttle", "onboarding_requests")


def test_migration_creates_infra_schema_matching_models(engine):
    import panels.infra_admin.models  # noqa: F401 - declares the infra tables on the metadata
    from panels import migrate
    from panels.common.extensions import db

    assert "infra" in migrate.upgrade(engine)  # idempotent re-run
    assert migrate.current(engine)["infra"] == "infra_0001"
    insp = sa.inspect(engine)
    assert set(INFRA) <= set(insp.get_table_names(schema="infra"))
    tables = [t for t in db.metadata.sorted_tables if t.schema == "infra"]
    assert {t.name for t in tables} == set(INFRA)
    for table in tables:
        live = {c["name"] for c in insp.get_columns(table.name, schema="infra")}
        assert live == {c.name for c in table.columns}, table.name


def _as(engine, role, stmt):
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            conn.execute(sa.text(f"SET LOCAL ROLE {role}"))
            conn.execute(sa.text(stmt))
            return True
        except sa.exc.ProgrammingError as exc:
            assert "permission denied" in str(exc)
            return False
        finally:
            trans.rollback()


def test_grants_for_infra_admin(engine, infra_clean):
    assert _as(engine, "infra_admin", "SELECT count(*) FROM infra.users")
    assert _as(engine, "infra_admin", "UPDATE infra.users SET role = role WHERE false")
    assert _as(engine, "infra_admin", "INSERT INTO infra.audit_events (actor_label, action) VALUES ('a', 'b')")
    assert not _as(engine, "infra_admin", "DELETE FROM infra.audit_events WHERE false")
    assert _as(engine, "infra_admin", "UPDATE infra.onboarding_requests SET status = status WHERE false")
    assert not _as(engine, "infra_admin", "DELETE FROM infra.onboarding_requests WHERE false")
    assert not _as(engine, "infra_admin", "SELECT count(*) FROM waf.users")
    assert not _as(engine, "waf_panel", "SELECT count(*) FROM infra.users")
    assert not _as(engine, "event_sink", "SELECT count(*) FROM infra.onboarding_requests")
    with engine.connect() as conn:
        public = conn.execute(sa.text("SELECT count(*) FROM information_schema.role_table_grants "
                                      "WHERE table_schema = 'infra' AND grantee = 'PUBLIC'")).scalar()
    assert public == 0


def test_grants_skip_missing_roles(engine):
    from panels.common import migration_ops

    with engine.begin() as conn:
        assert migration_ops.apply_grants(conn, "infra", {"no_such_role_xyz": ["SELECT 1"]}) == []


def test_infra_audit_is_append_only(engine, infra_clean):
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO infra.audit_events (actor_label, action) VALUES ('t', 'x')"))
    for stmt in ("UPDATE infra.audit_events SET action = 'y'", "DELETE FROM infra.audit_events",
                 "TRUNCATE infra.audit_events"):
        with pytest.raises(sa.exc.DBAPIError, match="append-only"), engine.begin() as conn:
            conn.execute(sa.text(stmt))


def test_cli_create_owner(infra_app, engine, capsys):
    from panels.common import cli as common_cli
    from panels.infra_admin import cli

    answers = iter(["a long owner password", "a long owner password"])
    assert common_cli.create_owner(infra_app, "Boss@Example.test", prompt=lambda _: next(answers)) == 0
    out = capsys.readouterr()
    assert "a long owner password" not in out.out + out.err and "boss@example.test" in out.out
    with engine.connect() as conn:
        row = conn.execute(sa.text("SELECT role, totp_secret_enc FROM infra.users WHERE email = 'boss@example.test'")).one()
        assert row.role == "owner" and row.totp_secret_enc is None
        assert conn.execute(sa.text("SELECT count(*) FROM waf.users WHERE email = 'boss@example.test'")).scalar() == 0
        assert conn.execute(sa.text("SELECT actor_label FROM infra.audit_events WHERE action = 'users.created'")).scalar() == "cli"
    assert common_cli.reset_totp(infra_app, "boss@example.test") == 0
    with pytest.raises(SystemExit):
        cli.main(["--help"])
