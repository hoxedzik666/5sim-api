"""Adapters exist, parse the way each tool discovers them, and carry the same knowledge (parity)."""

from __future__ import annotations

import re
import tomllib

from aie.adapters import agent_instructions
from aie.canonical import NAME_RE, resolve_placeholders
from conftest import REPO, frontmatter

# The 18 roles the master prompt asks for. "security-reviewer" exists already for the Delivery Hub,
# so the infrastructure role is "infra-security-reviewer" (no duplicate agents).
WAF_INFRA_AGENTS = {
    "waf-architect", "infrastructure-architect", "network-architect", "lua-engineer", "openresty-engineer",
    "waf-rules-engineer", "waf-threat-analyst", "docker-engineer", "docker-security-engineer",
    "reverse-proxy-engineer", "devops-engineer", "security-architect", "infra-security-reviewer",
    "waf-qa-engineer", "performance-engineer", "observability-engineer", "incident-investigator",
    "waf-project-manager",
}
DELIVERY_HUB_AGENTS = {
    "repo-architect", "runtime-investigator", "postgres-reviewer", "code-reviewer", "qa-engineer",
    "security-reviewer", "performance-reviewer", "backend-engineer", "frontend-engineer",
}


def test_expected_agent_roster(system):
    waf = {a.name for a in system.agents.values() if a.domain == "waf-infra"}
    hub = {a.name for a in system.agents.values() if a.domain == "delivery-hub"}
    assert waf == WAF_INFRA_AGENTS
    assert hub == DELIVERY_HUB_AGENTS


def test_claude_discovery_simulation(system):
    """Claude Code reads .claude/agents/*.md: YAML frontmatter with name and description."""
    found = {}
    for path in sorted((REPO / ".claude/agents").glob("*.md")):
        meta, body = frontmatter(path.read_text(encoding="utf-8"))
        assert isinstance(meta.get("name"), str) and isinstance(meta.get("description"), str), path
        assert ":" not in meta["name"] and len(meta["name"]) <= 64
        assert meta["name"] == path.stem
        assert body.strip(), f"{path} has an empty prompt"
        found[meta["name"]] = meta
    assert set(found) == set(system.agents)
    for name, meta in found.items():
        agent = system.agents[name]
        assert [t.strip() for t in meta["tools"].split(",")] == agent.tools
        assert meta.get("skills", []) == agent.skills
        for skill in agent.skills:
            assert (REPO / ".claude/skills" / skill / "SKILL.md").is_file(), (name, skill)


def test_codex_discovery_simulation(system):
    """Codex reads .codex/agents/*.toml: name, description, developer_instructions."""
    found = {}
    for path in sorted((REPO / ".codex/agents").glob("*.toml")):
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        for key in ("name", "description", "developer_instructions"):
            assert isinstance(data.get(key), str) and data[key].strip(), (path, key)
        assert data["name"] == path.stem and NAME_RE.match(data["name"])
        found[data["name"]] = data
    assert set(found) == set(system.agents)
    for name, data in found.items():
        agent = system.agents[name]
        if agent.access == "read-only":
            assert data.get("sandbox_mode") == "read-only", name
        for skill in agent.skills:
            assert f".agents/skills/{skill}/SKILL.md" in data["developer_instructions"], (name, skill)
            assert (REPO / ".agents/skills" / skill / "SKILL.md").is_file()


def _canonical_lines(agent, system, target):
    body = resolve_placeholders(agent.body, system, target)
    return [ln.strip() for ln in body.splitlines() if ln.strip()]


def test_parity_no_knowledge_lost(system):
    """Every line of each canonical body reaches both adapters (after per-target placeholders)."""
    for agent in system.agents.values():
        claude = (REPO / ".claude/agents" / f"{agent.name}.md").read_text(encoding="utf-8")
        codex = tomllib.loads((REPO / ".codex/agents" / f"{agent.name}.toml").read_text(encoding="utf-8"))
        for line in _canonical_lines(agent, system, "claude"):
            assert line in claude, (agent.name, "claude", line)
        for line in _canonical_lines(agent, system, "codex"):
            assert line in codex["developer_instructions"], (agent.name, "codex", line)
        assert agent_instructions(agent, system, "claude").strip() in claude
        assert codex["description"] == agent.description


def test_tool_specific_wording_differs_only_where_intended(system):
    """Delegation wording follows the target tool."""
    pm = system.agents["waf-project-manager"]
    claude = agent_instructions(pm, system, "claude")
    codex = agent_instructions(pm, system, "codex")
    assert ".claude/skills/" in claude and ".agents/skills/" not in claude
    assert ".agents/skills/" in codex and ".claude/skills/" not in codex


def test_generated_files_are_marked(system):
    for agent in system.agents.values():
        for rel in (f".claude/agents/{agent.name}.md", f".codex/agents/{agent.name}.toml"):
            assert "Generated from ai-engineering/canonical" in (REPO / rel).read_text(encoding="utf-8"), rel


def test_no_unknown_template_placeholders_left(system):
    for path in [*(REPO / ".claude/agents").glob("*.md"), *(REPO / ".codex/agents").glob("*.toml")]:
        assert not re.search(r"\{\{(policy|prompt):", path.read_text(encoding="utf-8")), path
