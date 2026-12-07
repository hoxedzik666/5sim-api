---
name: waf-regression-test
description: Run the full WAF regression suite - Lua unit tests, ruleset validation, attack and benign fixtures in monitor and enforce, false-positive report, nginx lint, agent-system checks - and triage every failure. Use before reporting any WAF change or merging.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Workflow: WAF regression test

Run the full WAF regression suite - Lua unit tests, ruleset validation, attack and benign fixtures in monitor and enforce, false-positive report, nginx lint, agent-system checks - and triage every failure. Use before reporting any WAF change or merging.

## Agents
- `waf-qa-engineer`: delegate to the `waf-qa-engineer` subagent (Agent tool)
- `lua-engineer`: delegate to the `lua-engineer` subagent (Agent tool)
- `waf-rules-engineer`: delegate to the `waf-rules-engineer` subagent (Agent tool)

## Steps
1. **waf-qa-engineer**: Run aie test lua, aie waf rules-validate, aie waf score-test (both modes), aie waf fp-report and aie nginx lint; collect outputs. Skills: `waf-regression-testing`, `regression-testing`.
2. **lua-engineer**: Fix engine failures with a regression test. Skills: `lua-unit-testing`.
3. **waf-rules-engineer**: Fix rule or fixture failures; never loosen a fixture expectation without a reason in the report. Skills: `waf-rule-development`, `false-positive-analysis`.

## Gates (stop and ask the owner)
- Changing an expected result in a fixture needs a written reason accepted by the owner.

## Verification
- [ ] All commands green or failures explained.
- [ ] No test skipped or removed.

## Report
- Command, result and count per suite.
- Failures with cause and fix.
