---
name: lua-modular-architecture
description: Structure WAF Lua code as small, pure, dependency-injected modules (core, inspectors, normalize, detectors, rules, scoring, ratelimit, event, ngx_adapter) with one-way dependencies. Use when adding a module or moving responsibilities between modules.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Lua module architecture

Structure WAF Lua code as small, pure, dependency-injected modules (core, inspectors, normalize, detectors, rules, scoring, ratelimit, event, ngx_adapter) with one-way dependencies. Use when adding a module or moving responsibilities between modules.

## When to use
- A new capability does not fit an existing module's single responsibility.
- A module starts calling ngx APIs or reading global configuration.
- Circular requires or hidden coupling appear.

## Required tools
- aie lua check
- aie test lua

## Procedure
1. Draw the dependency direction: ngx_adapter -> core -> (inspectors, normalize, detectors, scoring, ratelimit, rules) and event; nothing points back to the adapter.
2. Give the new module one job and a documented interface at the top of the file (inputs, outputs, errors).
3. Inject side-effecting dependencies (shared dict stores, clocks, loggers) as arguments, never require them inside pure modules.
4. Add `require` lines at the top only; no conditional requires in hot paths.
5. Add the module's test file to the SUITES list in waf/tests/run.lua.

## Best practices
- Prefer data over code: rules are JSON, not Lua functions.
- Expose constants (allowed operators, targets, transforms) as tables other modules and validators can read.
- Keep the adapter thin - it translates ngx data to a request table and decisions back to ngx actions.

## Limits and boundaries
- Do not split modules for their own sake; three tiny modules that always change together are one module.

## Checklist
- [ ] Module header comment states purpose and interface.
- [ ] No new dependency on ngx from a pure module.
- [ ] New module has its own test suite registered in run.lua.

## Done when
- The change can be explained as "module X now does Y, called by Z" and tests cover the interface.

## Examples

Rate limiting takes a store with `incr(key, value, init, init_ttl)`; tests pass a fake table, OpenResty passes `ngx.shared.waf_ratelimit`.

## Related skills
`lua-development`, `openresty-lua-phases`, `waf-architecture`
