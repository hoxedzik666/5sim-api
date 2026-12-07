---
name: waf-performance-review
description: Measure and review the latency and CPU cost of the WAF - work per request, offline evaluate timing, local bench of WAF versus direct upstream, nginx worker and keepalive settings - and propose targeted changes. Use when overhead is unknown, grows, or traffic is expected to rise.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Workflow: WAF performance review

Measure and review the latency and CPU cost of the WAF - work per request, offline evaluate timing, local bench of WAF versus direct upstream, nginx worker and keepalive settings - and propose targeted changes. Use when overhead is unknown, grows, or traffic is expected to rise.

## Agents
- `waf-project-manager`: delegate to the `waf-project-manager` subagent (Agent tool)
- `performance-engineer`: delegate to the `performance-engineer` subagent (Agent tool)
- `lua-engineer`: delegate to the `lua-engineer` subagent (Agent tool)
- `openresty-engineer`: delegate to the `openresty-engineer` subagent (Agent tool)

## Steps
1. **performance-engineer**: Count work per request from the ruleset and fixtures, run aie bench on the local stack for direct and WAF routes, compare with access log timings. Skills: `performance-profiling`, `latency-analysis`, `load-testing`.
2. **lua-engineer**: Implement the agreed engine optimisation with tests (shared transforms, tighter targets, early exits). Skills: `lua-performance`, `lua-unit-testing`.
3. **openresty-engineer**: Adjust worker, keepalive and logging settings if the profile points there. Skills: `openresty-performance`.
4. **performance-engineer**: Re-measure with the same parameters and report before and after. Skills: `latency-analysis`.

## Gates (stop and ask the owner)
- Load only against loopback or an owner-approved lab.

## Verification
- [ ] Before and after numbers from the same command and environment.
- [ ] `aie test lua` and `aie waf score-test` still green after optimisation.

## Report
- Baseline, change, after numbers with commands.
- Remaining bottleneck and recommendation.
