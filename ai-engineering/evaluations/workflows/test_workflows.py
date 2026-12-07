"""The 14 workflows exist, reference real agents/skills, and have gates and verification."""

from __future__ import annotations

import re

from conftest import REPO, contract_commands

WAF = {"waf-new-module", "waf-new-rule", "waf-security-review", "waf-performance-review", "waf-regression-test",
       "openresty-config-review", "lua-code-review"}
DOCKER = {"docker-service-onboarding", "docker-compose-review", "docker-security-audit", "docker-network-review",
          "container-incident-investigation", "infrastructure-deployment-review", "infrastructure-backup-validation"}


def _workflows(system):
    return {s.name: s for s in system.skills.values() if s.kind == "workflow"}


def test_all_workflows_present(system):
    assert set(_workflows(system)) == WAF | DOCKER


def test_references_resolve(system):
    for name, wf in _workflows(system).items():
        for agent in wf.workflow["agents"]:
            assert agent in system.agents, (name, agent)
        for step in wf.workflow["steps"]:
            assert step["agent"] in system.agents and step["agent"] in wf.workflow["agents"], (name, step)
            for skill in step.get("skills") or []:
                assert skill in system.skills, (name, skill)


def test_gates_and_verification_are_concrete(system):
    commands = contract_commands()
    for name, wf in _workflows(system).items():
        assert wf.workflow["gates"] and wf.workflow["report"], name
        verify = " ".join(wf.workflow["verify"])
        mentioned = re.findall(r"`(aie [^`]+)`", verify)
        for m in mentioned:
            assert any(m == c or m.startswith(c + " ") for c in commands), (name, m)


def test_workflows_rendered_for_both_tools(system):
    for name in _workflows(system):
        claude = (REPO / ".claude/skills" / name / "SKILL.md").read_text(encoding="utf-8")
        codex = (REPO / ".agents/skills" / name / "SKILL.md").read_text(encoding="utf-8")
        for text in (claude, codex):
            for heading in ("## Agents", "## Steps", "## Gates (stop and ask the owner)", "## Verification", "## Report"):
                assert heading in text, (name, heading)
        assert "(Agent tool)" in claude and "spawn the" in codex


def test_orchestrator_preloads_entry_workflows(system):
    pm = system.agents["waf-project-manager"]
    assert {"waf-new-module", "waf-new-rule", "docker-service-onboarding", "infrastructure-deployment-review"} <= set(pm.skills)
