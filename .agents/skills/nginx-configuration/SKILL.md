---
name: nginx-configuration
description: Write and review nginx.conf for the WAF gateway - contexts and inheritance, non-root runtime paths, logging, limits, timeouts, includes and safe defaults. Use when changing any .conf file under waf/conf.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# nginx configuration

Write and review nginx.conf for the WAF gateway - contexts and inheritance, non-root runtime paths, logging, limits, timeouts, includes and safe defaults. Use when changing any .conf file under waf/conf.

## When to use
- Adding or changing directives, includes, upstreams or server blocks.
- Running the gateway as a non-root user or with a read-only filesystem.

## Required tools
- aie nginx lint
- aie nginx lint --engine-test

## Procedure
1. Read the whole include tree (nginx.conf -> realip.conf, waf.conf); note which context each directive lives in.
2. Make the change in the narrowest context that works; remember array directives like add_header and proxy_set_header are inherited only if the child defines none.
3. Keep non-root needs - pid and *_temp_path under /tmp, listen on a port above 1024, logs to /dev/stdout and /dev/stderr.
4. Run `aie nginx lint waf/conf/nginx.conf`; use --engine-test where OpenResty is installed.

## Best practices
- server_tokens off; explicit client_max_body_size, client_body_timeout, client_header_timeout.
- JSON access logs with escape=json and $request_id for correlation.
- One concern per include file; container paths mapped with --map when linting.

## Limits and boundaries
- Static lint cannot prove runtime behaviour; say when the engine test was not run.

## Checklist
- [ ] Context of every new directive checked.
- [ ] Inheritance of add_header/proxy_set_header considered.
- [ ] Lint clean at --fail-on medium.

## Done when
- Lint passes and the change is explained per server/location.

## Examples

Adding add_header in a location silently drops X-Content-Type-Options set at server level - repeat the server headers there or move them to an include.

## Related skills
`nginx-routing`, `reverse-proxy`, `openresty-debugging`
