---
name: openresty-lua-phases
description: Place Lua work in the right nginx phase - init (load rules), init_worker (timers), access (inspect and decide), header/body filters (response), log (events) - and respect each phase's API limits. Use when adding Lua to nginx or debugging phase-related errors.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# lua-nginx-module phases

Place Lua work in the right nginx phase - init (load rules), init_worker (timers), access (inspect and decide), header/body filters (response), log (events) - and respect each phase's API limits. Use when adding Lua to nginx or debugging phase-related errors.

## When to use
- Deciding where new Lua code runs.
- An error like "API disabled in the context of ..." appears.

## Required tools
- aie nginx lint
- aie logs analyze

## Procedure
1. Map the job to a phase: init_by_lua* (master, once - parse config), init_worker_by_lua* (per worker - timers), access_by_lua* (per request - WAF decision), log_by_lua* (after response - events, metrics).
2. Check the API is allowed there - cosockets and ngx.sleep are unavailable in init, init_worker (except in timers), header_filter, body_filter and log.
3. Pass data between phases with ngx.ctx (per request), never module-level tables.
4. Verify the adapter does not exit the request in log phase and that access returns or calls ngx.exit exactly once.

## Best practices
- Load and validate rules in init so a broken ruleset fails startup instead of every request.
- Keep log-phase work cheap; it delays connection reuse.

## Limits and boundaries
- Phase API rules differ between lua-nginx-module versions; confirm against the docs for the pinned version.

## Checklist
- [ ] Phase chosen with a reason.
- [ ] Only phase-allowed APIs used.
- [ ] Cross-phase data in ngx.ctx.

## Done when
- The code path per phase is documented in the adapter header comment.

## Examples

WAF events are built in log_by_lua (status known, response sent) from ngx.ctx.waf saved in access_by_lua.

## Related skills
`request-lifecycle`, `shared-dictionaries`, `openresty-development`
