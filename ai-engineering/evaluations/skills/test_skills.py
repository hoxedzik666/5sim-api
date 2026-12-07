"""The 64 domain skills exist, are complete, render for both tools and only name real tools."""

from __future__ import annotations

import json
import re

from conftest import AIE_ROOT, REPO, contract_commands, frontmatter

GROUPS = {
    "lua": ["lua-development", "lua-modular-architecture", "lua-error-handling", "lua-performance", "lua-testing",
            "lua-security"],
    "openresty": ["openresty-development", "nginx-configuration", "openresty-lua-phases", "shared-dictionaries",
                  "request-lifecycle", "openresty-performance", "openresty-debugging"],
    "waf": ["waf-architecture", "waf-rule-development", "http-request-inspection", "attack-pattern-classification",
            "risk-scoring", "false-positive-analysis", "waf-event-schema", "honeypot-design", "waf-regression-testing"],
    "docker": ["docker-architecture", "dockerfile-best-practices", "docker-compose", "docker-networking",
               "docker-volumes", "docker-healthchecks", "docker-hardening", "docker-resource-limits",
               "container-debugging", "container-security-audit"],
    "network": ["reverse-proxy", "nginx-routing", "tls-configuration", "cloudflare-origin-security", "dns-management",
                "trusted-proxy-configuration", "network-segmentation"],
    "security": ["threat-modeling", "owasp-review", "secrets-management", "container-security", "network-security",
                 "access-control", "dependency-audit", "security-testing"],
    "qa": ["lua-unit-testing", "integration-testing", "waf-testing", "regression-testing", "load-testing",
           "latency-analysis", "performance-profiling", "incident-analysis"],
    "devops": ["infrastructure-as-code", "docker-deployment", "ci-cd", "backup-recovery", "log-analysis",
               "prometheus-metrics", "grafana-dashboards", "alerting", "operational-readiness"],
}
SECTIONS = ["## When to use", "## Required tools", "## Procedure", "## Best practices", "## Limits and boundaries",
            "## Checklist", "## Done when", "## Examples"]


def _domain_skills(system):
    return {s.name: s for s in system.skills.values() if s.kind == "skill" and s.raw_body is None}


def test_groups_and_count(system):
    skills = _domain_skills(system)
    assert sum(len(v) for v in GROUPS.values()) == 64
    for group, names in GROUPS.items():
        assert sorted(s.name for s in skills.values() if s.group == group) == sorted(names), group


def test_rendered_for_both_tools_with_all_sections(system):
    for name in _domain_skills(system):
        for base in (".claude/skills", ".agents/skills"):
            text = (REPO / base / name / "SKILL.md").read_text(encoding="utf-8")
            meta, body = frontmatter(text)
            assert meta["name"] == name
            assert 40 <= len(meta["description"]) <= 1024 and "<" not in meta["description"]
            for section in SECTIONS:
                assert section in body, (base, name, section)


def test_rendered_skill_rendering_matches_section_titles(system):
    """Guard against a renderer change that silently renames the sections the test above relies on."""
    from aie.adapters import SECTION_TITLES

    titles = {f"## {t}" for _, t, _ in SECTION_TITLES} | {"## Examples"}
    assert set(SECTIONS) == titles


def test_skill_tools_exist(system):
    """Every `aie ...` tool a skill tells agents to use is a real, contracted command."""
    commands = contract_commands()
    for skill in system.skills.values():
        tools = list(skill.sections.get("tools") or [])
        text = json.dumps(skill.sections) + json.dumps(skill.workflow)
        for tool in tools:
            if tool.startswith("aie "):
                assert any(tool == c or tool.startswith(c + " ") for c in commands), (skill.name, tool)
        for mention in re.findall(r"`(aie [a-z][a-z -]*?)`", text):
            mention = mention.strip()
            assert any(mention == c or mention.startswith(c + " ") or c.startswith(mention + " ") for c in commands), \
                (skill.name, mention)


def test_unmanaged_skills_are_left_alone():
    manifest = json.loads((AIE_ROOT / "adapters/manifest.json").read_text(encoding="utf-8"))["files"]
    for name in ("design", "design-system", "ui-ux-pro-max", "ui-styling", "web-design-guidelines", "brand",
                 "banner-design", "slides"):
        for base in (".claude/skills", ".agents/skills"):
            rel = f"{base}/{name}/SKILL.md"
            assert rel not in manifest, rel
            assert (REPO / rel).is_file(), rel


def test_delivery_hub_process_skills_still_present(system):
    for name in ("verify-before-reporting", "job-debug", "safe-schema-change", "5sim-audit", "capture-project-learning"):
        assert name in system.skills and system.skills[name].raw_body
