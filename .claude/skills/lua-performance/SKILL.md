---
name: lua-performance
description: Keep per-request Lua cheap - bounded input, literal finds, few allocations, no repeated transforms, LuaJIT-friendly code. Use when adding work to the request path or when the WAF adds measurable latency.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Lua performance in the request path

Keep per-request Lua cheap - bounded input, literal finds, few allocations, no repeated transforms, LuaJIT-friendly code. Use when adding work to the request path or when the WAF adds measurable latency.

## When to use
- A new rule target, transform or detector runs on every request.
- Latency measurements show WAF overhead above the budget.
- Code uses string concatenation or table creation inside loops over request values.

## Required tools
- aie bench
- aie waf score-test
- aie test lua

## Procedure
1. Measure first - baseline with `aie bench` on the local stack and note p50/p99.
2. Count work per request: rules x targets x values x transforms; find the multiplier you are changing.
3. Remove the cost - cap input (normalize.MAX_LEN), cache transformed values per target when several rules share transforms, prefer plain find.
4. Re-measure with the same command and report both numbers.

## Best practices
- Avoid `..` in loops; collect into a table and `table.concat` once.
- Avoid closures and varargs in hot loops; LuaJIT cannot compile some of them (NYI).
- Avoid `pairs` order assumptions; sort keys only when order matters for determinism.

## Limits and boundaries
- No micro-optimisation without a measurement that shows the gain.

## Checklist
- [ ] Before/after numbers from the same environment.
- [ ] Input sizes bounded.
- [ ] No new per-value allocation in the hottest loop.

## Done when
- The latency budget is met and the measurement is in the report.

## Examples

Two rules both apply urldecode_multi+lowercase to every arg: computing the transformed args once per request halves transform cost.

## Related skills
`openresty-performance`, `performance-profiling`, `latency-analysis`
