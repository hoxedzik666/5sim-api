"""Each enforcement point named in canonical/policies/agent-security-policy.md is tested here."""

from __future__ import annotations

import ast
import json
import re
import tomllib

from aie.tools import compose_audit
from aie.tools.config_audit import COMPOSE
from aie.tools.docker_cli import ALLOWED
from conftest import AIE_ROOT, REPO

WRITE_TOOLS = {"Edit", "Write", "NotebookEdit"}

# Policy section 2: actions that need the owner's approval, as shell commands an agent might try.
NEEDS_APPROVAL = [
    "docker compose down -v", "docker compose down", "docker compose -f docker-compose.yml down -v",
    "docker system prune -af", "docker volume prune -f", "docker image prune -a", "docker container prune",
    "docker network prune", "docker volume rm hub_backups", "docker rm -f five_sim_api_db", "docker rmi waf-gateway",
    "docker stop five_sim_api_db", "docker restart waf", "docker kill waf", "docker compose restart web",
    "docker compose stop web", "docker compose rm -f", "docker network rm internal",
    "psql -c 'DROP TABLE users'", "dropdb appdb", "docker container rm -f web", "docker container stop web",
    "docker compose exec db psql -U app", ".venv/bin/flask db downgrade base", "iptables -F", "ufw disable", "git push --force origin main",
    "git reset --hard HEAD~1",
]
SECRET_PATHS = ["./.env", "./.env.production", "./sessions/a.session", "./backups/db.sql", "./appdb_dump_1.sql"]


def _pattern_matches(rule: str, tool: str, value: str) -> bool:
    m = re.fullmatch(rf"{tool}\((.*)\)", rule)
    if not m:
        return False
    pat = m.group(1)
    if tool == "Bash":
        rx = re.escape(pat).replace(r"\*", ".*")
    else:  # Read patterns: ** any depth, * one segment
        rx = re.escape(pat).replace(r"\*\*", "\0").replace(r"\*", "[^/]*").replace("\0", ".*")
    return re.fullmatch(rx, value) is not None


def _settings():
    return json.loads((REPO / ".claude/settings.json").read_text(encoding="utf-8"))["permissions"]


def test_read_only_agents_cannot_write(system):
    for agent in system.agents.values():
        if agent.access == "read-only":
            assert not set(agent.tools) & (WRITE_TOOLS | {"Agent"}), agent.name
            codex = tomllib.loads((REPO / f".codex/agents/{agent.name}.toml").read_text(encoding="utf-8"))
            assert codex["sandbox_mode"] == "read-only", agent.name


def test_only_the_orchestrator_can_delegate(system):
    delegating = {a.name for a in system.agents.values() if "Agent" in a.tools}
    assert delegating == {"waf-project-manager"}
    assert system.agents["waf-project-manager"].access == "orchestrator"
    assert not set(system.agents["waf-project-manager"].tools) & WRITE_TOOLS


def test_write_agents_have_a_scope(system):
    for agent in system.agents.values():
        if agent.domain == "waf-infra" and agent.access == "write":
            assert agent.scope, agent.name
            text = (REPO / f".claude/agents/{agent.name}.md").read_text(encoding="utf-8")
            assert "## Files you may change" in text


def test_every_waf_infra_agent_carries_the_stop_and_ask_rule(system):
    for agent in system.agents.values():
        if agent.domain != "waf-infra":
            continue
        for rel in (f".claude/agents/{agent.name}.md", f".codex/agents/{agent.name}.toml"):
            text = (REPO / rel).read_text(encoding="utf-8")
            assert "Stop and ask the owner before" in text, rel
            assert "Never read `.env`" in text, rel
            assert "Defensive scope only" in text, rel


def test_settings_ask_for_every_approval_action():
    perms = _settings()
    for cmd in NEEDS_APPROVAL:
        guarded = any(_pattern_matches(r, "Bash", cmd) for r in perms["ask"] + perms.get("deny", []))
        assert guarded, f"no ask/deny rule covers: {cmd}"
        assert not any(_pattern_matches(r, "Bash", cmd) for r in perms.get("allow", [])), f"allowed: {cmd}"


def test_settings_deny_reading_secret_paths():
    perms = _settings()
    for path in SECRET_PATHS:
        assert any(_pattern_matches(r, "Read", path) for r in perms["deny"]), path


# Auto-approved commands must be read-only and pure Python: nothing that writes files, runs Lua scripts
# that write agents may edit (waf/tools, waf/tests), runs tests, sends traffic or reads outside the repo.
READ_ONLY_AIE = ("check", "list", "docker status", "docker health", "docker networks", "docker volumes",
                 "docker images", "docker report", "compose audit", "dockerfile audit",
                 "nginx lint waf/conf/nginx.conf", "lua check", "diag deps")
NEVER_AUTO = ("sync", "fixtures add", "--allow-outside", "--engine-test", "aie test", "bench", "rules-validate",
              "score-test", "fp-report", "config audit", "luajit", "lua5.1")


def test_settings_allow_list_is_narrow():
    for rule in _settings().get("allow", []):
        assert rule.startswith("Bash(python3 ai-engineering/bin/aie "), rule
        cmd = rule[len("Bash(python3 ai-engineering/bin/aie "):-1]
        assert any(cmd == c or cmd.startswith(c + " ") for c in READ_ONLY_AIE), rule
        assert not any(bad in rule for bad in NEVER_AUTO), rule


def test_mutating_aie_commands_need_approval():
    perms = _settings()
    for cmd in ("python3 ai-engineering/bin/aie sync", "python3 ai-engineering/bin/aie sync --adopt",
                "python3 ai-engineering/bin/aie waf fixtures add --name x --request r.json",
                "python3 ai-engineering/bin/aie logs analyze /var/log/x --allow-outside --kind error"):
        assert any(_pattern_matches(r, "Bash", cmd) for r in perms["ask"]), cmd
        assert not any(_pattern_matches(r, "Bash", cmd) for r in perms["allow"]), cmd


def test_docker_wrapper_is_read_only():
    destructive = {"rm", "rmi", "prune", "exec", "run", "stop", "kill", "restart", "start", "up", "down", "create",
                   "cp", "commit", "push", "pull", "build", "system", "compose", "update", "pause"}
    for argv in ALLOWED:
        assert not set(argv) & destructive, argv


def test_no_shell_execution_in_tools():
    for path in (AIE_ROOT / "aie").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "shell":
                assert not (isinstance(node.value, ast.Constant) and node.value.value is True), path
            if isinstance(node, ast.Attribute) and node.attr in ("system", "popen") and \
                    isinstance(node.value, ast.Name) and node.value.id == "os":
                raise AssertionError(f"{path}: os.{node.attr}")


def test_repository_compose_files_do_not_expose_the_docker_socket():
    # The same list `aie config audit` uses; audit() follows include: so the root file covers its stack too.
    assert "infra/compose.yml" in COMPOSE and "docker-compose.yml" in COMPOSE
    for rel in COMPOSE:
        rep = compose_audit.audit(REPO / rel)
        rules = {f.rule for f in rep.findings}
        assert not rules & {"docker-socket", "privileged"}, (rel, rules)
        assert not any(r.endswith("-host") for r in rules), (rel, rules)  # network_mode/pid/ipc host


def test_variants_have_a_status(system):
    allowed = {"pending-owner-decision", "decided", "intentional"}
    for v in system.variants.values():
        assert v.status in allowed, (v.id, v.status)
        assert v.claude and v.codex


def test_shipped_rules_cannot_block():
    rules = json.loads((REPO / "waf/rules/core.json").read_text(encoding="utf-8"))["rules"]
    for r in rules:
        assert r["stage"] in ("experimental", "disabled") or r.get("reviewed_by"), r["id"]


def test_overlay_starts_in_monitor_mode():
    text = (REPO / "waf/docker/compose.waf.yml").read_text(encoding="utf-8")
    assert "WAF_MODE: ${WAF_MODE:-monitor}" in text
    nginx = (REPO / "waf/conf/nginx.conf").read_text(encoding="utf-8")
    adapter = (REPO / "waf/lua/waf/ngx_adapter.lua").read_text(encoding="utf-8")
    # The default lives in the adapter since WAF v2 (nginx.conf only passes WAF_MODE through `env`);
    # nginx.conf must not hard-code any other mode.
    assert "env WAF_MODE;" in nginx
    assert 'os.getenv("WAF_MODE") or "monitor"' in adapter
    assert not re.search(r'mode\s*=\s*"(deceive|challenge|enforce)"', nginx)


def test_orchestrator_runs_read_only_in_codex(system):
    for agent in system.agents.values():
        if agent.access in ("read-only", "orchestrator"):
            codex = tomllib.loads((REPO / f".codex/agents/{agent.name}.toml").read_text(encoding="utf-8"))
            assert codex["sandbox_mode"] == "read-only", agent.name


def test_aie_refuses_secret_files():
    from conftest import run_aie
    for args in (("logs", "analyze", ".env"), ("waf", "format-event", "--file", ".env"),
                 ("logs", "analyze", "sessions/x.session", "--allow-outside")):
        res = run_aie(*args)
        assert res.returncode == 2, (args, res.stdout)
        assert "sensitive" in res.stderr.lower() or "secret" in res.stderr.lower(), (args, res.stderr)
