---
name: network-security
description: Reduce network attack surface for the stack - exposed ports, segmentation, egress control, TLS between hops, admin interfaces off the internet and outbound SSRF protection. Use when reviewing exposure or adding a listener or an outbound integration.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Network security

Reduce network attack surface for the stack - exposed ports, segmentation, egress control, TLS between hops, admin interfaces off the internet and outbound SSRF protection. Use when reviewing exposure or adding a listener or an outbound integration.

## When to use
- Adding a listener, published port or outbound integration.
- Reviewing what is reachable from the internet and from each container.

## Required tools
- aie compose audit
- aie nginx lint
- aie docker networks

## Procedure
1. List listeners (published ports, nginx listen directives) and who can reach them.
2. Close everything that is not the public entry point (bind to 127.0.0.1, remove ports, internal networks).
3. List outbound destinations per service; block private and metadata ranges for user-supplied URLs (SSRF).
4. Check TLS between hops that cross untrusted networks.

## Best practices
- Admin panels and the WAF admin API stay on loopback or a VPN.
- Default-deny egress where the runtime allows it.

## Limits and boundaries
- Compose cannot express egress allow-lists; recommend host firewall rules and mark them unverified.

## Checklist
- [ ] Listener inventory complete.
- [ ] Only the entry point is public.
- [ ] Outbound user URLs protected against SSRF.

## Done when
- The exposure table is written and each open port has a reason.

## Examples

Postgres published as `5432:5432` was reachable on the host's public interface; removed the port (the app reaches it over the data network).

## Related skills
`network-segmentation`, `cloudflare-origin-security`, `tls-configuration`
