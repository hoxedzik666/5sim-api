---
name: lua-development
description: Write idiomatic, safe Lua 5.1/LuaJIT for the WAF engine in waf/lua - locals only, module tables, explicit error values, bounded loops, no runtime code loading. Use whenever you add or change Lua code.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Lua development for the WAF

Write idiomatic, safe Lua 5.1/LuaJIT for the WAF engine in waf/lua - locals only, module tables, explicit error values, bounded loops, no runtime code loading. Use whenever you add or change Lua code.

## When to use
- Adding a function or module under waf/lua/waf/.
- Fixing a bug in the WAF engine or its tools (waf/tools/*.lua).
- Reviewing Lua written by another agent.

## Required tools
- aie lua check
- aie test lua
- luajit waf/tests/run.lua

## Procedure
1. Read the module and its test file (waf/tests/test_<module>.lua) end to end before editing.
2. Write the test that shows the new behaviour or the bug, run `luajit waf/tests/run.lua`, see it fail.
3. Implement: `local M = {}` module table, `local` for every variable and function, `return M` at the end.
4. Run `aie lua check waf/lua` and both interpreters (`luajit` and `lua5.1`) on the test runner.
5. Re-read the diff for globals, unbounded loops over request data and string building in loops.

## Best practices
- Lua 5.1 compatibility: no goto, no integer division `//`, no `utf8` library; LuaJIT extensions only behind a check.
- Cache library functions in locals in hot modules (`local find = string.find`) only when profiling shows it matters.
- Use `string.find(s, needle, 1, true)` for literal search; Lua patterns treat `.%-+*?[^$()` specially.
- Keep modules small and single-purpose; pass dependencies (stores, config) as arguments for testability.

## Limits and boundaries
- No `ngx.*` outside waf/lua/waf/ngx_adapter.lua - the core must run under plain LuaJIT.
- No `load`, `loadstring`, `dofile`, `os.execute`, `io.popen` in engine code (`aie lua check` flags them).

## Checklist
- [ ] Test written first and passing under luajit and lua5.1.
- [ ] `aie lua check waf/lua` reports no findings.
- [ ] No module-level mutable state that leaks between requests.
- [ ] Malformed input (nil, number instead of string, huge string) has defined behaviour.

## Done when
- Tests and `aie lua check` are green and the diff contains only the intended change.

## Examples

```lua
local M = {}
local find = string.find
function M.has_any(value, needles)
  for i = 1, #needles do
    if find(value, needles[i], 1, true) then return true end
  end
  return false
end
return M
```

## Related skills
`lua-modular-architecture`, `lua-error-handling`, `lua-testing`
