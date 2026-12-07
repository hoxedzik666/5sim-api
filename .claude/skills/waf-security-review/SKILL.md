---
name: waf-security-review
description: Security review of the WAF engine, rules and gateway config - bypass and evasion analysis, input bounds, fail-open behaviour, real IP trust, event and log data exposure, admin surfaces - with findings by severity. Use before a release or after significant WAF changes.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Workflow: WAF security review

Security review of the WAF engine, rules and gateway config - bypass and evasion analysis, input bounds, fail-open behaviour, real IP trust, event and log data exposure, admin surfaces - with findings by severity. Use before a release or after significant WAF changes.

## Agents
- `waf-project-manager`: delegate to the `waf-project-manager` subagent (Agent tool)
- `infra-security-reviewer`: delegate to the `infra-security-reviewer` subagent (Agent tool)
- `waf-threat-analyst`: delegate to the `waf-threat-analyst` subagent (Agent tool)
- `security-architect`: delegate to the `security-architect` subagent (Agent tool)
- `reverse-proxy-engineer`: delegate to the `reverse-proxy-engineer` subagent (Agent tool)

## Steps
1. **infra-security-reviewer**: Run aie config audit, aie lua check and aie nginx lint; review the engine for unbounded loops, code loading, global state and data in events. Skills: `lua-security`, `owasp-review`.
2. **waf-threat-analyst**: Probe detection offline for evasions (encoding, case, whitespace, parameter pollution, alternate targets) with aie waf analyze and fixtures. Skills: `attack-pattern-classification`, `waf-testing`.
3. **reverse-proxy-engineer**: Check real IP trust, header handling, routes that bypass the access phase and body size limits. Skills: `trusted-proxy-configuration`, `nginx-routing`.
4. **security-architect**: Consolidate findings, rate them and decide which block release. Skills: `threat-modeling`.

## Gates (stop and ask the owner)
- Findings rated high or critical block release until the owner decides.
- No testing against production or external hosts.

## Verification
- [ ] `aie config audit --fail-on high` result recorded.
- [ ] Every finding has evidence (file and line or reproduction command).

## Report
- Findings by severity with evidence and fix.
- Coverage (what was reviewed) and gaps.
- Release recommendation.
