---
name: lua-code-review
description: Review a Lua change in the WAF - correctness, Lua 5.1/LuaJIT compatibility, module boundaries, error handling and fail-open, input bounds, security sinks, performance in hot loops and test coverage. Use for every Lua diff before it is reported as done.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Workflow: Lua code review

Review a Lua change in the WAF - correctness, Lua 5.1/LuaJIT compatibility, module boundaries, error handling and fail-open, input bounds, security sinks, performance in hot loops and test coverage. Use for every Lua diff before it is reported as done.

## Agents
- `lua-engineer`: delegate to the `lua-engineer` subagent (Agent tool)
- `infra-security-reviewer`: delegate to the `infra-security-reviewer` subagent (Agent tool)
- `waf-qa-engineer`: delegate to the `waf-qa-engineer` subagent (Agent tool)

## Steps
1. **lua-engineer**: Read the diff and the modules it calls; check compatibility, module boundaries, error returns and hot-loop allocations; run aie lua check. Skills: `lua-development`, `lua-modular-architecture`, `lua-error-handling`, `lua-performance`.
2. **infra-security-reviewer**: Trace request data to sinks; check bounds, code loading, globals and data in events and logs. Skills: `lua-security`.
3. **waf-qa-engineer**: Confirm tests cover the new behaviour and its failure path and run under both interpreters. Skills: `lua-unit-testing`.

## Gates (stop and ask the owner)
- Changes to fail-open or fail-closed behaviour need owner approval.

## Verification
- [ ] `aie lua check waf/lua --fail-on medium` clean.
- [ ] `aie test lua` green.

## Report
- Findings with file, line, severity and fix.
- Test coverage of the change.
