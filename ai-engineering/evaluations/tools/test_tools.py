"""Tool behaviour: contracts, input validation, injection resistance, safe defaults, real checks."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import sys
from pathlib import Path

import pytest
from aie.cli import build_parser
from aie.common import AieError, redact, resolve_input
from aie.tools import bench, compose_audit, diagnostics, dockerfile_audit, lua_check, nginx_lint, waf_cli
from aie.tools.docker_cli import ALLOWED
from conftest import REPO, contract_commands, run_aie

HAS_LUA = bool(shutil.which("luajit") or shutil.which("lua5.1"))
HAS_LUAC = bool(shutil.which("luac5.1") or shutil.which("luac") or shutil.which("luajit"))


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


def _allowed(argv: list[str]) -> bool:
    head = tuple(a for a in argv[:2] if not a.startswith("-"))
    return head[:1] in ALLOWED or head[:2] in ALLOWED


def test_docker_report_only_runs_allow_listed_commands(fake_docker):
    env, calls = fake_docker
    for cmd in (["docker", "status"], ["docker", "health"], ["docker", "networks"], ["docker", "volumes"],
                ["docker", "images"], ["docker", "report"]):
        res = run_aie(*cmd, "--format", "json", "--fail-on", "critical", env=env)
        assert res.returncode in (0, 1), (cmd, res.stderr)
    assert calls(), "the fake docker binary was never called"
    for argv in calls():
        assert _allowed(argv), argv


def test_docker_logs_are_redacted(fake_docker):
    env, calls = fake_docker
    res = run_aie("docker", "logs", "waf", "--tail", "5", env=env)
    assert res.returncode == 0, res.stderr
    assert "hunter2" not in res.stdout and "abc.def.ghi" not in res.stdout
    assert calls()[-1][:1] == ["logs"]


@pytest.mark.parametrize("args", [
    ["docker", "logs", "-rf"], ["docker", "logs", "../etc"], ["docker", "logs", "waf;rm -rf /"],
    ["docker", "logs", "waf", "--since", "1h; rm -rf /"], ["docker", "logs", "waf", "--tail", "5000"],
    ["docker", "logs", "waf", "--tail", "0"], ["docker", "status", "--project", "x --privileged"],
])
def test_docker_rejects_bad_input_before_calling_docker(fake_docker, args):
    env, calls = fake_docker
    res = run_aie(*args, env=env)
    assert res.returncode == 2, (args, res.stdout, res.stderr)
    assert calls() == [], calls()


def test_docker_missing_binary_is_a_clean_error(tmp_path):
    res = run_aie("docker", "status", env={"PATH": str(tmp_path)})
    assert res.returncode == 2 and "docker" in res.stderr


# ---------------------------------------------------------------- network guards

@pytest.mark.parametrize("url", ["http://8.8.8.8/", "http://169.254.169.254/latest/meta-data/", "file:///etc/passwd",
                                 "ftp://127.0.0.1/", "http://[2001:4860:4860::8888]/"])
def test_bench_refuses_non_local_targets(url):
    with pytest.raises(AieError):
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
def test_fixture_add_writes_atomically_in_a_copy(tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(REPO / "waf", repo / "waf")
    req = repo / "req.json"
    req.write_text(json.dumps({"method": "GET", "uri": "/?q=1%20union%20select%201", "args": {"q": "1 union select 1"},
                               "headers": {"user-agent": "x"}, "client_ip": "198.51.100.9", "host": "h"}), encoding="utf-8")
    env = {"AIE_REPO_ROOT": str(repo)}
    common = ["--file", str(repo / "waf/fixtures/attacks.json"), "--rules", str(repo / "waf/rules/core.json")]
    bad = run_aie("waf", "fixtures", "add", *common, "--name", "eval-case", "--request", str(req), "--expect",
                  "WAF-9999", env=env, cwd=repo)
    assert bad.returncode == 2 and "unknown rule" in bad.stderr
    before = (repo / "waf/fixtures/attacks.json").read_text(encoding="utf-8")
    ok = run_aie("waf", "fixtures", "add", *common, "--name", "eval-case", "--request", str(req), "--expect",
                 "WAF-1001", env=env, cwd=repo)
    assert ok.returncode == 0, ok.stderr
    after = json.loads((repo / "waf/fixtures/attacks.json").read_text(encoding="utf-8"))
    assert after["cases"][-1]["name"] == "eval-case" and len(after["cases"]) == len(json.loads(before)["cases"]) + 1
    # the real fixtures were not touched
    assert "eval-case" not in (REPO / "waf/fixtures/attacks.json").read_text(encoding="utf-8")


def test_log_analyzer_strips_query_strings(tmp_path):
    log = REPO / "ai-engineering/evaluations/tools/sample_access.log"
    res = run_aie("logs", "analyze", str(log), "--kind", "access-json", "--format", "json", "--fail-on", "critical")
    assert res.returncode in (0, 1), res.stderr
    assert "secret-token-value" not in res.stdout
    assert Path(log).is_file()
