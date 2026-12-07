---
name: waf-new-module
description: End-to-end workflow for adding a module to the WAF engine (inspector, detector, scoring or action component) - design and threat model, pure Lua implementation with tests, adapter wiring, fixtures, security and performance review, monitor-mode rollout. Use when a new WAF capability is requested.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Workflow: new WAF module

End-to-end workflow for adding a module to the WAF engine (inspector, detector, scoring or action component) - design and threat model, pure Lua implementation with tests, adapter wiring, fixtures, security and performance review, monitor-mode rollout. Use when a new WAF capability is requested.

## Agents
- `waf-project-manager`: delegate to the `waf-project-manager` subagent (Agent tool)
- `waf-architect`: delegate to the `waf-architect` subagent (Agent tool)
- `security-architect`: delegate to the `security-architect` subagent (Agent tool)
- `lua-engineer`: delegate to the `lua-engineer` subagent (Agent tool)
- `openresty-engineer`: delegate to the `openresty-engineer` subagent (Agent tool)
- `waf-qa-engineer`: delegate to the `waf-qa-engineer` subagent (Agent tool)
- `infra-security-reviewer`: delegate to the `infra-security-reviewer` subagent (Agent tool)
- `performance-engineer`: delegate to the `performance-engineer` subagent (Agent tool)

## Steps
1. **waf-architect**: Write the module design - purpose, interface (inputs, outputs, errors), where it sits in the dependency direction, configuration and failure mode - in the WAF architecture standard or a design note. Skills: `waf-architecture`, `lua-modular-architecture`.
2. **security-architect**: Threat-model the module (hostile input, resource exhaustion, data leaking into events) and add the mitigations as acceptance criteria. Skills: `threat-modeling`.
3. **lua-engineer**: Implement the pure module under waf/lua/waf/ test-first, register its suite in waf/tests/run.lua, keep ngx out of it. Skills: `lua-development`, `lua-unit-testing`, `lua-security`.
4. **openresty-engineer**: Wire it into ngx_adapter.lua or core with any shared dicts or env declared in nginx.conf; keep the fail-open path. Skills: `openresty-development`, `openresty-lua-phases`.
5. **waf-qa-engineer**: Add fixtures and integration cases that prove the behaviour and its failure mode. Skills: `waf-testing`, `waf-regression-testing`.
6. **performance-engineer**: Measure per-request cost offline and with aie bench on the local stack if Docker is available. Skills: `lua-performance`, `latency-analysis`.
7. **infra-security-reviewer**: Review the diff against the threat model and the agent security policy. Skills: `lua-security`, `owasp-review`.

## Gates (stop and ask the owner)
- New dependencies (Lua libraries, OpenResty modules, image changes) need owner approval.
- Any effect outside monitor mode (blocking, challenge) needs owner approval and validated rules.

## Verification
- [ ] `aie test lua` green under LuaJIT and Lua 5.1.
- [ ] `aie lua check waf/lua --fail-on medium` clean.
- [ ] `aie nginx lint waf/conf/nginx.conf --fail-on medium` clean.
- [ ] `aie waf score-test` exact for attack and benign fixtures.

## Report
- Design summary and threat table with mitigations.
- Files changed, tests added, commands run with results.
- Measured overhead or reason it was not measured; open risks.
