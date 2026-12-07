---
name: request-lifecycle
description: Trace a request from Cloudflare through the origin gateway, real-IP resolution, WAF access phase, proxy to the upstream and back to the log phase, to place features and diagnose behaviour. Use when designing a feature that spans phases or explaining where a request was changed or stopped.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Request lifecycle through the gateway

Trace a request from Cloudflare through the origin gateway, real-IP resolution, WAF access phase, proxy to the upstream and back to the log phase, to place features and diagnose behaviour. Use when designing a feature that spans phases or explaining where a request was changed or stopped.

## When to use
- Designing a feature that touches several phases or hops.
- Explaining why a request was blocked, slow or saw the wrong client IP.

## Required tools
- aie nginx lint
- aie waf analyze
- aie logs analyze

## Procedure
1. List the hops: client -> Cloudflare -> origin gateway -> WAF (realip, access_by_lua, proxy_pass) -> upstream -> response -> log_by_lua.
2. For each hop note what headers are set, trusted or stripped and what timeouts apply.
3. Reproduce the decision offline with `aie waf analyze sample.json` using the request as the engine saw it.
4. Correlate with $request_id across the JSON access log, WAF events and upstream logs.

## Best practices
- Keep one request id end to end (X-Request-Id to the upstream).
- Document the chain in the standard, not only in config comments.

## Limits and boundaries
- Hops outside this repository (Cloudflare, gateway) are described from configuration you were given, not observed.

## Checklist
- [ ] Every hop's header and timeout behaviour known.
- [ ] Decision reproduced offline.
- [ ] request_id correlation shown across access log, WAF event and upstream log.

## Done when
- The lifecycle explanation matches logs for a real or test request.

## Examples

A blocked request: realip set $remote_addr from X-Forwarded-For, access phase scored WAF-1001 at 10, mode enforce, action block, log phase emitted the event with status 403.

## Related skills
`openresty-lua-phases`, `reverse-proxy`, `trusted-proxy-configuration`
