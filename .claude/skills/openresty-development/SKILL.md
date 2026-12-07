---
name: openresty-development
description: Build features on OpenResty (nginx + lua-nginx-module + LuaJIT) the way this project does - pure Lua core, thin ngx adapter, rules loaded in init, per-request state in ngx.ctx, verified with aie nginx lint and the image build. Use for any change that touches nginx and Lua together.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# OpenResty development

Build features on OpenResty (nginx + lua-nginx-module + LuaJIT) the way this project does - pure Lua core, thin ngx adapter, rules loaded in init, per-request state in ngx.ctx, verified with aie nginx lint and the image build. Use for any change that touches nginx and Lua together.

## When to use
- Wiring a new Lua capability into nginx phases.
- Changing how the WAF is loaded, configured or run in the container.

## Required tools
- aie nginx lint
- aie lua check
- aie test lua
- docker build -f waf/docker/Dockerfile .

## Procedure
1. Locate the phase that owns the work (see openresty-lua-phases) and the module that should hold the logic.
2. Put logic in a pure module with unit tests; call it from waf/lua/waf/ngx_adapter.lua.
3. Declare every shared dict and env var the code needs in waf/conf/nginx.conf (`lua_shared_dict`, `env`).
4. Run `aie nginx lint waf/conf/nginx.conf --fail-on medium` and `aie test lua`.
5. Build the image when Docker is available - stage one runs the Lua suite with the image's LuaJIT.

## Best practices
- Check directive and API availability for the pinned OpenResty version before using it.
- Configuration via env (`WAF_MODE`) needs both the `env` directive and `os.getenv` in init.
- Keep init idempotent and loud - an invalid ruleset must stop startup with a clear error.

## Limits and boundaries
- Do not run blocking I/O (io.*, os.execute) in request phases; it blocks the whole worker.

## Checklist
- [ ] Logic unit-tested outside nginx.
- [ ] Lint clean; shared dicts and env declared.
- [ ] Startup failure mode understood (what happens with a broken ruleset).

## Done when
- Lint, Lua tests and (where possible) the image build pass.

## Examples

Adding a per-client allowlist: pure `allowlist.lua` with tests, loaded in init from JSON, consulted in core.evaluate, list stored in a module-level table (read-only after init).

## Related skills
`openresty-lua-phases`, `nginx-configuration`, `lua-modular-architecture`
