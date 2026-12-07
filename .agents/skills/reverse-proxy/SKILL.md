---
name: reverse-proxy
description: Configure the WAF gateway as a reverse proxy to the Delivery Hub - upstream blocks, keepalive, forwarded headers, timeouts, buffering, body size and error pages - without breaking client IP, scheme or request ids. Use when adding or changing proxy_pass, upstreams or forwarded headers.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Reverse proxy in front of the app

Configure the WAF gateway as a reverse proxy to the Delivery Hub - upstream blocks, keepalive, forwarded headers, timeouts, buffering, body size and error pages - without breaking client IP, scheme or request ids. Use when adding or changing proxy_pass, upstreams or forwarded headers.

## When to use
- Adding a new upstream service or route behind the gateway.
- The app sees the wrong client IP, scheme or host, or requests time out at the proxy.

## Required tools
- aie nginx lint
- aie logs analyze
- aie diag services

## Procedure
1. Read waf/conf/nginx.conf, waf/conf/waf.conf and waf/conf/realip.conf; list every proxy_* directive and the context it lives in.
2. Define the upstream once (`upstream shop { server shop:5000; keepalive 16; }`) and use `proxy_http_version 1.1` plus an empty Connection header for keepalive.
3. Set forwarded headers explicitly: Host, X-Real-IP $remote_addr, X-Forwarded-For $proxy_add_x_forwarded_for, X-Forwarded-Proto $scheme, X-Request-Id $request_id.
4. Set proxy_connect_timeout, proxy_read_timeout and proxy_send_timeout to values the upstream can meet, and client_max_body_size to the largest legitimate upload.
5. Run `aie nginx lint waf/conf/nginx.conf --fail-on medium`, then check the app with `aie diag services` on the local stack.

## Best practices
- The app must trust X-Forwarded-* only from the gateway (ProxyFix with exactly one hop), never from the internet.
- Keep proxy_set_header lines in one place; a location that sets any of them drops all inherited ones.
- Return the app's own error pages for 4xx; only use gateway error pages for 502/503/504.

## Limits and boundaries
- Do not change production routing; propose the diff and hand deployment to the owner.

## Checklist
- [ ] Forwarded headers set once and inherited correctly.
- [ ] Timeouts and body size match the upstream's real limits.
- [ ] Keepalive configured with HTTP/1.1 and cleared Connection header.

## Done when
- Lint is clean and a local request shows the right client IP, scheme and request id in the app log.

## Examples

Adding `proxy_set_header X-Debug 1` inside `location /api` silently removed X-Forwarded-For for that location - move the shared headers to an include used by both.

## Related skills
`nginx-routing`, `trusted-proxy-configuration`, `request-lifecycle`
