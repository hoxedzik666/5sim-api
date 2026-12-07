---
name: performance-profiling
description: Profile where CPU and time go in the WAF path - rule x target x transform counts, per-module timing in the offline engine, LuaJIT trace aborts, nginx worker CPU - and turn the profile into one targeted change. Use when benchmarks show WAF overhead above budget.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Performance profiling

Profile where CPU and time go in the WAF path - rule x target x transform counts, per-module timing in the offline engine, LuaJIT trace aborts, nginx worker CPU - and turn the profile into one targeted change. Use when benchmarks show WAF overhead above budget.

## When to use
- Benchmarks show the WAF adds more than the latency budget.
- A ruleset grew and per-request cost must be understood.

## Required tools
- aie waf score-test
- aie bench
- aie test lua

## Procedure
1. Count work per request from the compiled ruleset (rules, targets, values, transforms) for representative fixtures.
2. Time `core.evaluate` offline over the fixture set in a loop (LuaJIT, warmed up) and compare per-module by stubbing modules out.
3. On OpenResty, check LuaJIT trace aborts with `-jv` style diagnostics in a lab build, and worker CPU under `aie bench` load.
4. Change the biggest cost centre only and re-measure.

## Best practices
- Profile with realistic request sizes; tiny requests hide transform cost.
- Keep the measurement harness out of production code.

## Limits and boundaries
- Production profiling (perf, systemtap) needs owner approval and is out of scope here.

## Checklist
- [ ] Work counts written.
- [ ] Hot spot measured, not guessed.
- [ ] One change, re-measured.

## Done when
- Before/after numbers show the change helped, or the profile shows the budget is unrealistic.

## Examples

html_entity_decode ran on all headers for one XSS rule; restricting the rule to args and body cut evaluate time by 40% on header-heavy requests.

## Related skills
`lua-performance`, `latency-analysis`, `openresty-performance`
