---
name: nginx-routing
description: Route requests with server_name and location blocks correctly - match order (exact, prefix with ^~, regex, longest prefix), internal locations, health endpoints and which routes the WAF inspects. Use when adding a route, excluding a path from inspection or debugging a request that hit the wrong block.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# nginx routing and location matching

Route requests with server_name and location blocks correctly - match order (exact, prefix with ^~, regex, longest prefix), internal locations, health endpoints and which routes the WAF inspects. Use when adding a route, excluding a path from inspection or debugging a request that hit the wrong block.

## When to use
- Adding a location, a health endpoint or a path that must bypass or get stricter inspection.
- A request is handled by an unexpected location.

## Required tools
- aie nginx lint
- aie waf analyze

## Procedure
1. List the server and location blocks in order and apply nginx's rules: `=` exact first, then the longest prefix (stop if it has `^~`), then regexes in file order, else the longest prefix.
2. Write the expected block for each test path in a small table before changing anything.
3. Keep the WAF access phase on every public location; any exception (health check) is exact-match, returns a static body and is documented.
4. Run `aie nginx lint` and test the paths against the local gateway.

## Best practices
- Prefer prefix and exact locations over regex; regex locations are evaluated in order and are easy to shadow.
- Mark helper locations `internal;` so clients cannot reach them directly.
- Never route admin paths of the app around the WAF.

## Limits and boundaries
- Static reasoning about match order is not proof; confirm with a request where a gateway is running.

## Checklist
- [ ] Path-to-location table written and checked.
- [ ] No public location without access_by_lua.
- [ ] Exceptions are exact matches with a reason.

## Done when
- Every test path lands in the intended block, verified by request or by the documented table.

## Examples

`location /waf-health { access_log off; return 200 'ok'; }` bypasses inspection on purpose; `location ~ \.php$` would otherwise never be reached because the app has no PHP.

## Related skills
`reverse-proxy`, `nginx-configuration`, `waf-architecture`
