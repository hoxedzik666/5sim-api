---
name: lua-unit-testing
description: Write and run deterministic unit tests for WAF Lua modules with waf/tests/run.lua - one suite per module, fakes for ngx-backed stores, edge cases for hostile input, green under LuaJIT and Lua 5.1. Use for every change to waf/lua or waf/tools.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Lua unit tests for the WAF engine

Write and run deterministic unit tests for WAF Lua modules with waf/tests/run.lua - one suite per module, fakes for ngx-backed stores, edge cases for hostile input, green under LuaJIT and Lua 5.1. Use for every change to waf/lua or waf/tools.

## When to use
- A WAF module or tool script changes.
- A bug needs a reproducer before the fix.

## Required tools
- aie test lua
- luajit waf/tests/run.lua
- lua5.1 waf/tests/run.lua

## Procedure
1. Open waf/tests/test_<module>.lua and the module; list the behaviours the change touches.
2. Add `function T.<behaviour>(t)` cases using t.eq, t.ok, t.raises, t.contains; include nil, wrong type, empty and oversized input.
3. Run `aie test lua` (it runs every suite under the available interpreters) and see the new test fail before the fix.
4. Fix, re-run, and keep the suite list in run.lua current.

## Best practices
- One assertion focus per test; the name says what broke when it fails.
- No clock, randomness or network in unit tests; inject them.

## Limits and boundaries
- ngx.re-based (regex) rules cannot run here; they are reported as skipped and need an OpenResty integration test.

## Checklist
- [ ] Failing test seen before the fix.
- [ ] Edge cases for hostile input covered.
- [ ] Green under both interpreters.

## Done when
- `aie test lua` passes and reports the new tests.

## Examples

test_normalize.urldecode_multi_stops_after_limit - a value encoded ten times decodes at most normalize's limit and does not loop.

## Related skills
`lua-testing`, `waf-regression-testing`, `integration-testing`
