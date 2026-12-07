---
name: shared-dictionaries
description: Use nginx shared dictionaries correctly for rate limits, behavioural counters and caches - declaration, sizing, atomic incr with init_ttl, eviction and failure handling. Use when adding cross-worker state.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# lua_shared_dict usage

Use nginx shared dictionaries correctly for rate limits, behavioural counters and caches - declaration, sizing, atomic incr with init_ttl, eviction and failure handling. Use when adding cross-worker state.

## When to use
- Counting requests per client or key across workers.
- Caching data that all workers need.

## Required tools
- aie nginx lint
- aie test lua

## Procedure
1. Declare `lua_shared_dict name size;` in nginx.conf; `aie nginx lint` fails when code uses an undeclared dict.
2. Size it: keys x (key length + value + ~100 bytes overhead), plus headroom; 10m holds roughly 50-80k small counters.
3. Use atomic operations - `incr(key, 1, 0, ttl)` (init and init_ttl need lua-nginx-module 0.10.12+), avoid get-then-set races.
4. Handle the second return value (nil, err) and the forcible flag; decide fail-open or fail-closed and log it.
5. Test with a fake store implementing the same method signatures.

## Best practices
- Prefix keys per purpose (`rl:`, `flagged:`) and bound key length.
- Prefer short TTLs over manual cleanup.

## Limits and boundaries
- Shared dicts are per host, not per cluster; multi-node rate limits need Redis or similar.

## Checklist
- [ ] Declared and sized.
- [ ] Atomic operations only.
- [ ] Error and eviction paths handled and tested.

## Done when
- Lint shows no undeclared/unused dicts and tests cover the store failure path.

## Examples

`ratelimit.check` treats a nil from incr as allowed (fail-open) and returns the error so the event and error log record it.

## Related skills
`openresty-lua-phases`, `openresty-performance`, `lua-error-handling`
