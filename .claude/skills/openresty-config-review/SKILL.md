---
name: openresty-config-review
description: Review OpenResty/nginx configuration changes - contexts and inheritance, routing, real IP trust, TLS, timeouts and limits, Lua phase wiring, shared dicts, logging and non-root runtime - with lint and, where possible, an engine test. Use for every change under waf/conf.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Workflow: OpenResty configuration review

Review OpenResty/nginx configuration changes - contexts and inheritance, routing, real IP trust, TLS, timeouts and limits, Lua phase wiring, shared dicts, logging and non-root runtime - with lint and, where possible, an engine test. Use for every change under waf/conf.

## Agents
- `openresty-engineer`: delegate to the `openresty-engineer` subagent (Agent tool)
- `reverse-proxy-engineer`: delegate to the `reverse-proxy-engineer` subagent (Agent tool)
- `infra-security-reviewer`: delegate to the `infra-security-reviewer` subagent (Agent tool)

## Steps
1. **openresty-engineer**: Run aie nginx lint (and --engine-test if OpenResty is installed); check phases, shared dicts, env and non-root paths. Skills: `nginx-configuration`, `openresty-lua-phases`, `shared-dictionaries`.
2. **reverse-proxy-engineer**: Check routing, forwarded headers, real IP trust and timeouts. Skills: `reverse-proxy`, `nginx-routing`, `trusted-proxy-configuration`.
3. **infra-security-reviewer**: Check TLS, exposure, header inheritance and logging of sensitive data. Skills: `tls-configuration`, `network-security`.

## Gates (stop and ask the owner)
- Changes to public listeners, TLS or real IP trust need owner approval before deployment.

## Verification
- [ ] `aie nginx lint waf/conf/nginx.conf --fail-on medium` clean.
- [ ] Engine test result or the reason it was not run.

## Report
- Findings per file and line.
- Lint and engine test results.
