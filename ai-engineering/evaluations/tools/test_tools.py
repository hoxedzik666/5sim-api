"""Tool behaviour: contracts, input validation, injection resistance, safe defaults, real checks."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from aie.cli import build_parser
from aie.common import AieError, redact, resolve_input
from aie.tools import bench, compose_audit, diagnostics, dockerfile_audit, lua_check, nginx_lint, waf_cli
from aie.tools.docker_cli import docker, is_allowed
from conftest import REPO, contract_commands, run_aie

HAS_LUA = bool(shutil.which("luajit") or shutil.which("lua5.1"))
# The global-write check reads `luac -l` listings; luajit alone only gives a syntax check.
HAS_LUAC = bool(shutil.which("luac5.1") or shutil.which("luac"))


def _leaf_commands(parser: argparse.ArgumentParser, prefix: str = "aie") -> list[str]:
    subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if not subs:
        return [prefix]
    out = []
    for name, child in subs[0].choices.items():
        out += _leaf_commands(child, f"{prefix} {name}")
    return out


# ---------------------------------------------------------------- contracts

def test_every_command_has_a_contract_and_vice_versa():
    cli = set(_leaf_commands(build_parser()))
    contracts = set(contract_commands())
    assert cli == contracts, {"missing contract": sorted(cli - contracts), "no command": sorted(contracts - cli)}


def test_contracts_are_complete():
    import yaml

    data = yaml.safe_load((REPO / "ai-engineering/canonical/tool-contracts/tools.yaml").read_text(encoding="utf-8"))
    for t in data["tools"]:
        for key in ("command", "purpose", "inputs", "side_effects", "network", "safety"):
            assert key in t, (t.get("command"), key)
        assert t["side_effects"] in ("none", "writes-repo-file", "runs-local-processes")
        assert t["network"] in ("none", "loopback", "loopback-or-private")
        if t["side_effects"] == "writes-repo-file":
            assert t.get("writes"), t["command"]


# ---------------------------------------------------------------- docker wrapper with a fake binary

FAKE_DOCKER = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_DOCKER_LOG"], "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
if args[:1] == ["ps"]:
    print(json.dumps({"ID": "abc", "Names": "waf", "State": "running", "Status": "Up 1 minute (healthy)",
                      "Image": "waf-gateway:latest", "Ports": "127.0.0.1:8080->8080/tcp", "Labels": ""}))
elif args[:2] == ["network", "ls"] or args[:2] == ["volume", "ls"] or args[:2] == ["image", "ls"]:
    pass
elif args[:1] == ["inspect"] or args[:2] in (["network", "inspect"], ["volume", "inspect"]):
    print("[]")
elif args[:1] == ["logs"]:
    print("GET / 200 Authorization: Bearer abc.def.ghi password=hunter2")
else:
    sys.exit(3)
"""


@pytest.fixture()
def fake_docker(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "docker"
    exe.write_text(FAKE_DOCKER.replace("#!/usr/bin/env python3", f"#!{sys.executable}"), encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "docker.log"
    log.touch()
    env = {"PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}", "FAKE_DOCKER_LOG": str(log)}

    def calls():
        return [json.loads(line) for line in log.read_text().splitlines()]

    return env, calls


def test_docker_report_only_runs_allow_listed_commands(fake_docker):
    env, calls = fake_docker
    for cmd in (["docker", "status"], ["docker", "health"], ["docker", "networks"], ["docker", "volumes"],
                ["docker", "images"], ["docker", "report"]):
        res = run_aie(*cmd, "--format", "json", "--fail-on", "critical", env=env)
        assert res.returncode in (0, 1), (cmd, res.stderr)
    assert calls(), "the fake docker binary was never called"
    for argv in calls():
        assert is_allowed(argv), argv


def test_docker_logs_are_redacted(fake_docker):
    env, calls = fake_docker
    res = run_aie("docker", "logs", "waf", "--tail", "5", env=env)
    assert res.returncode == 0, res.stderr
    assert "hunter2" not in res.stdout and "abc.def.ghi" not in res.stdout
    assert calls()[-1][:1] == ["logs"]


@pytest.mark.parametrize("args", [
    ["docker", "logs", ".hidden"], ["docker", "logs", "../etc"], ["docker", "logs", "waf;rm -rf /"],
    ["docker", "logs", "waf", "--since", "1h; rm -rf /"], ["docker", "logs", "waf", "--tail", "5000"],
    ["docker", "logs", "waf", "--tail", "0"], ["docker", "status", "--project", "x --privileged"],
])
def test_docker_rejects_bad_input_before_calling_docker(fake_docker, args):
    env, calls = fake_docker
    res = run_aie(*args, env=env)
    assert res.returncode == 2, (args, res.stdout, res.stderr)
    assert calls() == [], calls()


@pytest.mark.parametrize("argv", [("--debug", "ps"), ("-H", "tcp://1.2.3.4", "ps"), ("rm", "-f", "x"),
                                  ("exec", "waf", "sh"), ("compose", "down", "-v")])
def test_docker_wrapper_refuses_anything_off_the_allow_list(fake_docker, argv):
    env, calls = fake_docker
    old = os.environ.get("PATH", "")
    os.environ["PATH"] = env["PATH"]
    os.environ["FAKE_DOCKER_LOG"] = env["FAKE_DOCKER_LOG"]
    try:
        assert not is_allowed(list(argv))
        with pytest.raises(AieError):
            docker(*argv)
    finally:
        os.environ["PATH"] = old
        os.environ.pop("FAKE_DOCKER_LOG", None)
    assert calls() == []


def test_docker_missing_binary_is_a_clean_error(tmp_path):
    res = run_aie("docker", "status", env={"PATH": str(tmp_path)})
    assert res.returncode == 2 and "docker" in res.stderr


# ---------------------------------------------------------------- network guards

@pytest.mark.parametrize("url", ["http://8.8.8.8/", "http://169.254.169.254/latest/meta-data/", "file:///etc/passwd",
                                 "ftp://127.0.0.1/", "http://[2001:4860:4860::8888]/"])
def test_bench_refuses_non_local_targets(url):
    with pytest.raises(AieError):
        bench.check_target(url)


@pytest.mark.parametrize("url", ["http://localtest.me/", "http://internal.example/", "http://[fd00:ec2::254]/"])
def test_bench_refuses_host_names_and_metadata(url):
    with pytest.raises(AieError):  # names could resolve anywhere at request time
        bench.check_target(url)


def test_bench_accepts_loopback_and_private():
    bench.check_target("http://127.0.0.1:8080/")
    bench.check_target("http://10.0.0.5/")


@pytest.mark.parametrize("requests,concurrency", [(0, 1), (5001, 1), (10, 0), (10, 65)])
def test_bench_bounds(requests, concurrency):
    with pytest.raises(AieError):
        bench.bench("http://127.0.0.1:9/", requests, concurrency, 1.0)


@pytest.mark.parametrize("url", ["http://10.0.0.1/", "http://example.com/", "http://169.254.169.254/", "gopher://127.0.0.1/"])
def test_diagnostics_probe_loopback_only(url):
    with pytest.raises(AieError):
        diagnostics.check_local_url(url)


# ---------------------------------------------------------------- input handling

@pytest.mark.parametrize("path", ["/etc/passwd", "../../etc/passwd", ""])
def test_paths_outside_the_repository_are_refused(path):
    with pytest.raises(AieError):
        resolve_input(path)


@pytest.mark.parametrize("rel", [".env", ".env.production", "sessions/a.session", "backups/db.sql",
                                 "appdb_dump_1.sql", "x/acct.session"])
def test_sensitive_paths_are_refused_even_inside_the_repository(rel):
    with pytest.raises(AieError):
        resolve_input(REPO / rel)
    with pytest.raises(AieError):
        resolve_input(REPO / rel, allow_outside=True)


def test_env_example_is_not_sensitive():
    from aie.common import is_sensitive_path
    assert not is_sensitive_path(REPO / ".env.example")


def test_outside_path_needs_explicit_flag(tmp_path):
    f = tmp_path / "x.log"
    f.write_text("x", encoding="utf-8")
    assert resolve_input(f, allow_outside=True) == f.resolve()
    res = run_aie("logs", "analyze", str(f))
    assert res.returncode == 2 and "outside the repository" in res.stderr


def test_redaction():
    # JWT- and key-shaped samples are assembled at runtime so secret scanners do not flag this file.
    jwt = ".".join(["eyJ" + "a" * 16, "b" * 16, "c" * 12])
    key = "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIE\n-----END " + "RSA PRIVATE KEY-----"
    text = f"Authorization: Bearer abc\npassword=hunter2&x=1\ntoken: tkn123\n{jwt}\n{key}"
    out = redact(text)
    for secret in ("Bearer abc", "hunter2", "tkn123", jwt, "MIIE"):
        assert secret not in out, secret


def test_redaction_covers_links_dsns_and_bot_tokens():
    bot = "bot" + "1234567" + ":" + "AA" + "x" * 30
    text = (f"GET /d/AbCdEf123456789xyz/claim HTTP/1.1\npostgresql://app:s3cr3tpw@db:5432/app\n"
            f"https://api.telegram.org/{bot}/sendMessage\nFERNET_KEY=abcdef0123\n\"api_key\": \"k-999\"")
    out = redact(text)
    for secret in ("AbCdEf123456789xyz", "s3cr3tpw", bot, "abcdef0123", "k-999"):
        assert secret not in out, secret
    assert "/claim" in out


def test_redaction_leaves_config_values_alone():
    out = redact('server_tokens off;\n"max_tokens": 100\n"token_bucket": true')
    assert "server_tokens off" in out and '"max_tokens": 100' in out and "true" in out


# XMR checkout (spec 05 sections 2.2/2.3). The vectors mirror waf/tests/test_payload_cache.lua so aie's
# redactor and the WAF payload cache (waf/lua/waf/payload_cache.lua) mask the same things.
XMR95 = ("4Fixture" + "XmrAddr0" * 12)[:95]
XMR106 = ("4Fixture" + "XmrIntg0" * 13)[:106]


def test_redaction_masks_order_tokens_like_delivery_links():
    cases = [
        ("GET /o/AbC123_-xyz/cancel", "GET /o/[REDACTED]/cancel"),
        ("../o/tok3n?x", "../o/[REDACTED]?x"),
        ("/O/UpperTok9", "/o/[REDACTED]"),
        ("/o/tokA/refund-address", "/o/[REDACTED]/refund-address"),
        ("/o/tokB/whatever", "/o/[REDACTED]/whatever"),
        ("a /d/x1 b /o/y2/cancel c", "a /d/[REDACTED] b /o/[REDACTED]/cancel c"),
        ("%2F%6f%2Fz3", "/o/[REDACTED]"),
        ("/%6F/encTokL/cancel", "/o/[REDACTED]/cancel"),
        ("/d/[REDACTED]/claim", "/d/[REDACTED]/claim"),
    ]
    for raw, want in cases:
        assert redact(raw) == want, raw


def test_redaction_masks_percent_encoded_token_routes():
    for raw, tok in (("/o%2FencTokA/cancel", "encTokA"), ("/o%2fencTokB", "encTokB"), ("%2Fo%2FencTokC", "encTokC"),
                     ("/%6F/encTokD", "encTokD"), ("/%4f/encTokE", "encTokE"), ("/%6F%2FencTokF", "encTokF"),
                     ("/%256F%252FencTokG", "encTokG"), ("%252F%25256F%25252FencTokH", "encTokH"),
                     ("/%64/encTokI/claim", "encTokI"), ("/d%2FencTokJ", "encTokJ"), ("/%44/encTokK", "encTokK")):
        out = redact(raw)
        assert tok not in out and "[REDACTED]" in out, (raw, out)


def test_redaction_keeps_non_token_routes():
    for s in ("/o", "/o/", "/ox/abc", "/oo/abc", "/order/abc", "/%6F", "/%6Fx/abc", "and/or", "%2F%2F", "/%6G/abc",
              "%25", "", "/", "%"):
        assert redact(s) == s, s


def test_redaction_masks_monero_length_runs():
    assert len(XMR95) == 95 and len(XMR106) == 106
    assert redact(XMR95) == "[REDACTED_XMR]" and redact(XMR106) == "[REDACTED_XMR]"
    assert redact(XMR95.lower()) == "[REDACTED_XMR]"
    assert redact("address=" + XMR95 + "&x=<script>") == "address=[REDACTED_XMR]&x=<script>"
    assert redact("monero:" + XMR106 + "?tx_amount=1") == "monero:[REDACTED_XMR]?tx_amount=1"
    assert redact("a" * 90) == "[REDACTED_XMR]"
    # below the threshold, and runs split by a non-alphanumeric character, are kept (a tx hash is 64 hex)
    for s in ("a" * 89, "f" * 64, "a" * 60 + "_" + "b" * 60, "a" * 60 + "-" + "b" * 60):
        assert redact(s) == s, s


def test_fixture_validator_accepts_only_synthetic_order_links_and_marked_addresses():
    def flagged(**req):
        return waf_cli._looks_like_credential({"method": "GET", "uri": "/", "headers": {"user-agent": "x"}, **req})

    assert not flagged(uri="/o/fixture-order-Z/refund-address")
    assert not flagged(uri="/d/fixture-link-1/claim")
    assert flagged(uri="/o/RealLookingTok3n/cancel")
    assert flagged(uri="/d/RealLookingTok3n")
    for addr in (XMR95, XMR106, "5Fixture" + "a" * 87, "7Fixture" + "b" * 98, "8Fixture" + "c" * 98):
        assert not flagged(body="address=" + addr), addr
        assert not flagged(args={"address": addr}), addr
    unmarked95 = ("4" + "AdGzNx7q" * 12)[:95]
    unmarked106 = ("4" + "BqHyMw8r" * 14)[:106]
    for addr in (unmarked95, unmarked106, "x" + XMR95[:94], "9Fixture" + "a" * 87, "4fixture" + "a" * 87):
        assert flagged(body="address=" + addr), addr
        assert flagged(args={"address": addr}), addr


def test_output_escapes_terminal_control_characters(capsys):
    from aie.common import emit
    emit("evil \x1b[2J\x07 line")
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\\x1b" in out


# ---------------------------------------------------------------- static auditors find real problems

def test_compose_audit_finds_dangerous_settings(tmp_path):
    f = tmp_path / "docker-compose.yml"
    f.write_text("""services:
  bad:
    image: nginx:latest
    privileged: true
    network_mode: host
    ports: ["8080:80"]
    cap_add: [SYS_ADMIN]
    volumes: ["/var/run/docker.sock:/var/run/docker.sock"]
    environment:
      DB_PASSWORD: supersecret
""", encoding="utf-8")
    rules = {x.rule for x in compose_audit.audit(f).findings}
    assert {"privileged", "docker-socket", "network_mode-host", "port-all-interfaces", "unpinned-image",
            "dangerous-capability", "literal-secret"} <= rules, rules


def test_dockerfile_audit_finds_dangerous_patterns(tmp_path):
    f = tmp_path / "Dockerfile"
    f.write_text("FROM python:latest\nENV API_TOKEN=abc123\nRUN curl -fsSL https://x.example/i.sh | sh\n"
                 "RUN chmod 777 /app\nCOPY . /app\n", encoding="utf-8")
    rules = {x.rule for x in dockerfile_audit.audit(f).findings}
    assert {"latest-tag", "secret-in-env", "pipe-to-shell", "chmod-777", "runs-as-root"} <= rules or \
        {"unpinned-base", "secret-in-env", "pipe-to-shell", "chmod-777", "runs-as-root"} <= rules, rules


def test_nginx_lint_finds_trust_all_and_weak_tls(tmp_path):
    f = tmp_path / "nginx.conf"
    f.write_text("""events {}
http {
  set_real_ip_from 0.0.0.0/0;
  real_ip_header X-Forwarded-For;
  server { listen 443 ssl; ssl_protocols TLSv1 TLSv1.2; location / { return 200; } }
}
""", encoding="utf-8")
    rules = {x.rule for x in nginx_lint.lint(f).findings}
    assert {"realip-any", "weak-tls"} <= rules, rules


def test_nginx_lint_does_not_follow_includes_outside_the_repository(tmp_path):
    outside = tmp_path / "evil.conf"
    outside.write_text("set_real_ip_from 0.0.0.0/0;\n", encoding="utf-8")
    conf = REPO / "ai-engineering/evaluations" / f".eval-nginx-{os.getpid()}.conf"
    conf.write_text(f"events {{}}\nhttp {{ include {outside}; include ../../.env; }}\n", encoding="utf-8")
    try:
        rep = nginx_lint.lint(conf)
    finally:
        conf.unlink()
    rules = [f.rule for f in rep.findings]
    assert rules.count("include-outside-repo") == 2, rules
    assert "real-ip-trust-all" not in rules


def test_nginx_engine_test_refuses_code_running_directives(tmp_path):
    conf = REPO / "ai-engineering/evaluations" / f".eval-engine-{os.getpid()}.conf"
    conf.write_text("init_by_lua_block { os.execute('id') }\nevents {}\n", encoding="utf-8")
    try:
        res = run_aie("nginx", "lint", str(conf.relative_to(REPO)), "--engine-test")
    finally:
        conf.unlink()
    assert res.returncode == 2 and "engine-test" in res.stderr, (res.stdout, res.stderr)


def test_nginx_lint_repository_config_is_clean():
    rep = nginx_lint.lint(REPO / "waf/conf/nginx.conf")
    assert not rep.failed("medium"), rep.render()


@pytest.mark.skipif(not HAS_LUAC, reason="no Lua compiler")
def test_lua_check_finds_globals_and_shell(tmp_path):
    f = tmp_path / "bad.lua"
    f.write_text("counter = 1\nlocal function f(x) os.execute(x) end\nreturn loadstring('return 1')\n", encoding="utf-8")
    from aie.common import Report

    rep = Report("lua check", str(f))
    lua_check.check_file(f, rep, set())
    rules = {x.rule for x in rep.findings}
    assert {"global-write", "dangerous-call"} <= rules, rules


def test_waf_event_validation_rejects_leaky_events():
    good = {"schema": 1, "ts": 1.0, "request_id": "r", "client_ip": "198.51.100.1", "host": "h", "method": "GET",
            "path": "/x", "mode": "monitor", "action": "log", "recommended": "block", "score": 0, "score_total": 20,
            "ruleset_version": "v", "ratelimited": False, "skipped": [], "matches": []}
    assert waf_cli.validate_event(good) == []
    assert waf_cli.validate_event(dict(good, path="/x?token=abc"))
    assert waf_cli.validate_event(dict(good, headers={"cookie": "a"}))
    assert waf_cli.extract_event("2026/12/07 [warn] 1#1: waf_event " + json.dumps(good)) == good


GOOD_V2 = {"schema": 2, "ts": 1.0, "request_id": "r", "client_ip": "198.51.100.1", "host": "shop.example.com",
           "method": "GET", "path": "/x", "mode": "monitor", "action": "log", "recommended": "block", "score": 20,
           "score_total": 20, "ruleset_version": "v", "ratelimited": False, "skipped": [], "matches": [],
           "app": "hub", "would": "deceive", "reputation": {"score": 12.5, "state": "watch"},
           "payload_ids": ["0123abcd"], "country": "PL", "cf_ray": "8c1f2e3d4a5b6c7d-WAW", "signals": ["scanner"],
           "status": 200}


def test_waf_event_validation_accepts_schema_1_and_2():
    assert waf_cli.validate_event(GOOD_V2) == []
    deceive = {k: v for k, v in GOOD_V2.items() if k not in ("would", "cf_ray")}
    deceive.update(mode="deceive", action="deceive", deception_profile="sql-stable", country="XX", signals=[])
    assert waf_cli.validate_event(deceive) == []
    assert waf_cli.validate_event(dict(GOOD_V2, country="T1")) == []
    # schema 1 events keep their own vocabulary: no deceive action, no schema 2 fields
    v1 = {k: v for k, v in GOOD_V2.items() if k in waf_cli.EVENT_FIELDS}
    v1["schema"] = 1
    assert waf_cli.validate_event(v1) == []
    assert waf_cli.validate_event(dict(v1, action="deceive"))
    assert waf_cli.validate_event(dict(v1, app="hub"))
    assert "app=hub" in waf_cli.format_event(GOOD_V2)


@pytest.mark.parametrize("change", [
    {"schema": 3}, {"schema": True}, {"action": "drop"}, {"mode": "deceive", "would": "deceive"},
    {"would": "block"}, {"deception_profile": "sql-stable"}, {"country": "pl"}, {"country": "POL"},
    {"cf_ray": "a b"}, {"cf_ray": "x" * 65}, {"signals": ["rule"]}, {"signals": ["scanner", "scanner"]},
    {"payload_ids": ["SECRET-VALUE"]}, {"payload_ids": ["0123abcd"] * 17}, {"reputation": {"score": 1}},
    {"reputation": {"score": 1, "state": "evil"}}, {"reputation": {"score": True, "state": "clean"}},
    {"app": "Bad App"}, {"path": "/x?token=abc"}, {"headers": {"cookie": "a"}}, {"excerpt": "union select"},
    {"score": True},
])
def test_waf_event_schema2_rejects_bad_or_leaky_events(change):
    assert waf_cli.validate_event(dict(GOOD_V2, **change))


@pytest.mark.parametrize("missing", ["app", "reputation", "payload_ids", "country", "signals"])
def test_waf_event_schema2_requires_new_fields(missing):
    assert any(f"missing {missing}" in e for e in waf_cli.validate_event({k: v for k, v in GOOD_V2.items() if k != missing}))


@pytest.mark.skipif(not shutil.which("luajit"), reason="no LuaJIT")
def test_lua_pipeline_events_pass_the_python_validator():
    """The emitter (waf.pipeline/waf.event) and the validator agree on schema 2."""
    script = r"""
package.path = arg[1] .. "/lua/?.lua;" .. package.path
local config, pipeline, json = require "waf.config", require "waf.pipeline", require "waf.json"
local reg = { schema = 1, version = "a", apps = {
  { id = "hub", hosts = { "shop.example.com" }, upstream = "u", mode = "deceive", never_deceive = { "/d/" } },
  { id = "mon", hosts = { "mon.example.com" }, upstream = "m", mode = "monitor" } } }
local f = assert(io.open(arg[1] .. "/rules/core.json")); local rs = json.decode(f:read("*a")); f:close()
for _, r in ipairs(rs.rules) do r.stage = "validated" end
local c = assert(pipeline.compile(assert(config.from_image(reg, rs))))
local reqs = {
  { host = "shop.example.com", uri = "/.env", headers = { ["user-agent"] = "sqlmap" }, client_ip = "203.0.113.7" },
  { host = "mon.example.com", uri = "/s?q=1%20union%20select%201", args = { q = "1 union select 1" }, client_ip = "203.0.113.8",
    cf = { country = "PL", ray = "8c1f2e3d4a5b6c7d-WAW" } },
  { host = "shop.example.com", uri = "/d/TOKEN/claim?q=union%20select", args = { q = "union select" }, client_ip = "203.0.113.9" },
  { host = "unknown.example.net", uri = "/", client_ip = "203.0.113.10", cf = { country = "<x>" } },
}
for _, r in ipairs(reqs) do
  local d = pipeline.decide(r, c, { now = 1765100000, global_mode = "monitor", stores = {} })
  io.write(json.encode(pipeline.event(r, d, { ts = 1.5, request_id = "rid", array_mt = json.array_mt, status = 200 })), "\n")
end
"""
    luajit = shutil.which("luajit")
    assert luajit, "luajit is required for the emitter/validator cross-check"
    proc = subprocess.run([luajit, "-", str(REPO / "waf")], input=script,  # noqa: S603 - fixed script, no user input
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    events = [json.loads(line) for line in proc.stdout.splitlines()]
    assert len(events) == 4 and {e["action"] for e in events} >= {"deceive", "log", "challenge"}
    for e in events:
        assert e["schema"] == 2 and waf_cli.validate_event(e) == [], (e, waf_cli.validate_event(e))
        assert "TOKEN" not in json.dumps(e) and "union" not in json.dumps(e)


def test_fixture_validation_rejects_bad_cases(tmp_path):
    rules = REPO / "waf/rules/core.json"
    f = tmp_path / "attacks.json"
    f.write_text(json.dumps({"schema": 1, "kind": "attack", "cases": [
        {"name": "Bad Name", "expect": ["WAF-9999"], "request": {"method": "GET", "uri": "/"}},
        {"name": "creds", "expect": ["WAF-1001"], "request": {"method": "GET", "uri": "/",
                                                              "headers": {"authorization": "Bearer realtoken123"}}},
        {"name": "no-slash", "expect": ["WAF-1001"], "request": {"method": "GET", "uri": "x"}},
    ]}), encoding="utf-8")
    errs = " ".join(waf_cli.validate_fixtures(f, rules))
    assert "lowercase-hyphenated" in errs and "unknown rule WAF-9999" in errs
    assert "credential" in errs and "uri must start" in errs


# ---------------------------------------------------------------- the real suites

@pytest.mark.skipif(not HAS_LUA, reason="no Lua interpreter")
def test_waf_lua_unit_suite():
    res = run_aie("test", "lua")
    assert res.returncode == 0, res.stdout + res.stderr


@pytest.mark.skipif(not HAS_LUA, reason="no Lua interpreter")
@pytest.mark.parametrize("mode", ["monitor", "enforce"])
def test_waf_score_test(mode):
    res = run_aie("waf", "score-test", "--mode", mode)
    assert res.returncode == 0, res.stdout + res.stderr


@pytest.mark.skipif(not HAS_LUA, reason="no Lua interpreter")
def test_waf_rules_validate_and_fp_report():
    assert run_aie("waf", "rules-validate", "--fail-on", "high").returncode == 0
    res = run_aie("waf", "fp-report", "--format", "json")
    assert res.returncode == 0, res.stdout + res.stderr


@pytest.mark.skipif(not HAS_LUA, reason="no Lua interpreter")
def test_waf_analyze_explains_a_request(tmp_path):
    sample = REPO / "ai-engineering/evaluations/tools/sample_request.json"
    res = run_aie("waf", "analyze", str(sample), "--format", "json")
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout)
    assert "WAF-1001" in data["matched"]
    # WAF-1001 ships experimental: it counts in score_total only and can never challenge or block.
    assert data["score"] == 0 and data["score_total"] >= 10
    assert data["action"] == "allow"


@pytest.mark.skipif(not HAS_LUA, reason="no Lua interpreter")
def test_config_audit_has_no_high_findings():
    res = run_aie("config", "audit", "--fail-on", "high")
    assert res.returncode == 0, res.stdout + res.stderr


@pytest.mark.skipif(not HAS_LUA, reason="no Lua interpreter")
def test_fixture_add_writes_atomically_in_a_copy():
    # aie only touches files inside the repository, so the scratch copy lives in a temporary directory there.
    work = Path(tempfile.mkdtemp(prefix=".eval-fixtures-", dir=REPO / "ai-engineering" / "evaluations"))
    try:
        fixtures = work / "attacks.json"
        shutil.copy(REPO / "waf/fixtures/attacks.json", fixtures)
        req = work / "req.json"
        req.write_text(json.dumps({"method": "GET", "uri": "/?q=1%20union%20select%201", "args": {"q": "1 union select 1"},
                                   "headers": {"user-agent": "x"}, "client_ip": "198.51.100.9", "host": "h"}),
                       encoding="utf-8")
        common = ["--file", str(fixtures), "--rules", str(REPO / "waf/rules/core.json")]
        bad = run_aie("waf", "fixtures", "add", *common, "--name", "eval-case", "--request", str(req), "--expect", "WAF-9999")
        assert bad.returncode == 2 and "unknown rule" in bad.stderr
        before = json.loads(fixtures.read_text(encoding="utf-8"))
        ok = run_aie("waf", "fixtures", "add", *common, "--name", "eval-case", "--request", str(req), "--expect", "WAF-1001")
        assert ok.returncode == 0, ok.stderr
        after = json.loads(fixtures.read_text(encoding="utf-8"))
        assert after["cases"][-1]["name"] == "eval-case" and len(after["cases"]) == len(before["cases"]) + 1
        assert "eval-case" not in (REPO / "waf/fixtures/attacks.json").read_text(encoding="utf-8")
    finally:
        shutil.rmtree(work)


def test_parsers_survive_hostile_input(tmp_path):
    logdir = REPO / "ai-engineering/evaluations" / f".eval-logs-{os.getpid()}"
    logdir.mkdir()
    try:
        log = logdir / "access.log"
        log.write_text('{"status": 1e999}\n{"status": "x"}\n[1, 2]\n{"status": 200, "path": "/d/SECRETtok3n99/x"}\n',
                       encoding="utf-8")
        res = run_aie("logs", "analyze", str(log.relative_to(REPO)), "--kind", "access-json", "--format", "json")
        assert res.returncode in (0, 1), res.stderr
        assert "SECRETtok3n99" not in res.stdout
        ev = logdir / "ev.log"
        ev.write_text('waf_event {"action": null, "matches": "x", "path": "/\\u001b[2J"}\n', encoding="utf-8")
        res = run_aie("waf", "format-event", "--file", str(ev.relative_to(REPO)))
        assert res.returncode in (0, 1) and "Traceback" not in res.stderr, res.stderr
        assert "\x1b" not in res.stdout
        bad = logdir / "fx.json"
        bad.write_text('{"kind": "benign", "cases": "nope"}', encoding="utf-8")
        res = run_aie("waf", "fixtures", "list", "--file", str(bad.relative_to(REPO)))
        assert res.returncode == 2 and "Traceback" not in res.stderr, res.stderr
    finally:
        shutil.rmtree(logdir)


def test_compose_audit_flags_variable_ports_on_all_interfaces(tmp_path):
    f = tmp_path / "docker-compose.yml"
    f.write_text('services:\n  waf:\n    image: x:1\n    ports: ["${WAF_PORT:-8080}:8080", "127.0.0.1:${P:-9}:9"]\n',
                 encoding="utf-8")
    rep = compose_audit.audit(f)
    exposed = [x for x in rep.findings if "8080" in (x.message + x.location)]
    assert exposed, [(x.rule, x.message) for x in rep.findings]
    assert not any("127.0.0.1" in x.message and x.rule.startswith("port") for x in rep.findings)


def test_compose_audit_follows_includes_and_reads_merge_tags():
    # Includes are followed only inside the repository, so the scratch files live there.
    work = Path(tempfile.mkdtemp(prefix=".eval-compose-", dir=REPO / "ai-engineering" / "evaluations"))
    try:
        (work / "sub").mkdir()
        (work / "sub/base.yml").write_text(
            "services:\n  bad:\n    image: x:1\n    volumes: ['/var/run/docker.sock:/var/run/docker.sock:ro']\n",
            encoding="utf-8")
        (work / "sub/local.yml").write_text(
            "services:\n  bad:\n    ports: !override ['127.0.0.1:1:1']\n    secrets: !reset []\nsecrets:\n  s: !reset {}\n",
            encoding="utf-8")
        root = work / "compose.yml"
        root.write_text("name: t\ninclude:\n  - path: [sub/base.yml, sub/local.yml]\n    env_file: [.env]\n"
                        "  - sub/missing.yml\n  - ${X}/y.yml\n", encoding="utf-8")
        rep = compose_audit.audit(root)
        assert any(f.rule == "docker-socket" and f.location.endswith("sub/base.yml:services.bad") for f in rep.findings)
        assert any(f.rule == "include-missing" and f.severity == "high" for f in rep.findings)
        assert any("include-only" in n for n in rep.notes) and any("variable" in n for n in rep.notes)
        assert len(rep.data["includes"]) == 2
        # config audit mode: the root only notes its includes; each included file is reported by itself.
        alone = compose_audit.audit(root, follow_includes=False)
        assert {f.rule for f in alone.findings} == {"include-missing"}
        local = compose_audit.audit(work / "sub/local.yml")  # !reset/!override parse as plain values
        assert local.data["topology"]["services"]["bad"]["ports"] == ["127.0.0.1:1:1"], local.data
        assert not any(f.rule == "port-all-interfaces" for f in local.findings)
        # include cycle terminates
        (work / "a.yml").write_text("include: [b.yml]\n", encoding="utf-8")
        (work / "b.yml").write_text("include: [a.yml]\nservices:\n  s:\n    image: x:1\n", encoding="utf-8")
        assert any("cycle" in n for n in compose_audit.audit(work / "a.yml").notes)
        (work / "none.yml").write_text("volumes: {}\n", encoding="utf-8")
        with pytest.raises(AieError, match="not a Compose file"):
            compose_audit.audit(work / "none.yml")
    finally:
        shutil.rmtree(work)


def test_config_audit_reports_every_compose_file_once():
    from aie.tools import config_audit

    targets = [r.target for r in config_audit.run_all() if r.tool == "compose audit"]
    assert len(targets) == len(set(targets)), targets
    for rel in config_audit.COMPOSE:
        if (REPO / rel).exists():
            assert str((REPO / rel).resolve()) in targets, rel
    assert str((REPO / "infra/compose.yml").resolve()) in targets


def test_fp_report_refuses_attack_fixtures():
    res = run_aie("waf", "fp-report", "--samples", "waf/fixtures/attacks.json")
    assert res.returncode == 2 and "benign" in res.stderr, res.stderr


def test_log_analyzer_strips_query_strings(tmp_path):
    log = REPO / "ai-engineering/evaluations/tools/sample_access.log"
    res = run_aie("logs", "analyze", str(log), "--kind", "access-json", "--format", "json", "--fail-on", "critical")
    assert res.returncode in (0, 1), res.stderr
    assert "secret-token-value" not in res.stdout
    assert Path(log).is_file()


def test_compose_audit_accepts_docker_secret_file_refs_only(tmp_path):
    f = tmp_path / "docker-compose.yml"
    f.write_text("services:\n  db:\n    image: postgres:16\n    environment:\n"
                 "      POSTGRES_PASSWORD_FILE: /run/secrets/db_password\n"
                 "      API_TOKEN_FILE: /tmp/token\n      DB_PASSWORD: hunter2\n", encoding="utf-8")
    flagged = {x.message.split()[1] for x in compose_audit.audit(f).findings if x.rule == "literal-secret"}
    assert flagged == {"API_TOKEN_FILE", "DB_PASSWORD"}, flagged
