---
name: lua-testing
description: Test WAF Lua with the project runner (waf/tests/run.lua) - one suite per module, fakes instead of ngx, deterministic cases, both LuaJIT and Lua 5.1. Use whenever Lua code changes.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Testing Lua modules

Test WAF Lua with the project runner (waf/tests/run.lua) - one suite per module, fakes instead of ngx, deterministic cases, both LuaJIT and Lua 5.1. Use whenever Lua code changes.

## When to use
- Any change under waf/lua or waf/tools.
- A bug report needs a reproducer.

## Required tools
- aie test lua
- luajit waf/tests/run.lua
- lua5.1 waf/tests/run.lua

## Procedure
1. Add cases to waf/tests/test_<module>.lua; each test is `function T.behaviour_name(t) ... end`.
2. Use the helpers t.eq, t.ok, t.raises, t.contains; build inputs inline so each test reads on its own.
3. Replace ngx dependencies with small fakes (store with incr/get; no ngx global).
4. Run under both interpreters; a failure prints suite.test and the message.

## Best practices
- Name tests after the behaviour they protect (`experimental_cannot_block_in_enforce`).
- Keep fixtures for detection in waf/fixtures (shared with aie), unit inputs inline.

## Limits and boundaries
- Unit tests cannot exercise ngx.re (regex) - those rules are reported as skipped; cover them in integration tests in the OpenResty image.

## Checklist
- [ ] New behaviour and its failure mode both tested.
- [ ] Suite registered in run.lua.
- [ ] Green under luajit and lua5.1.

## Done when
- `aie test lua` passes and the new test fails without the change.

## Examples

```lua
function T.ratelimit_turns_allow_into_challenge(t)
  local d = core.evaluate(clean, rs, opts)  -- second request over limit
  t.eq(d.action, "challenge")
end
```

## Related skills
`lua-unit-testing`, `waf-testing`, `regression-testing`
