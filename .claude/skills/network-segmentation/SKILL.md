---
name: network-segmentation
description: Split container networks by trust - public edge, application tier, data tier with internal networks - so a compromised service reaches only what it needs. Use when adding services or networks to Compose or reviewing lateral movement risk.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Network segmentation for containers

Split container networks by trust - public edge, application tier, data tier with internal networks - so a compromised service reaches only what it needs. Use when adding services or networks to Compose or reviewing lateral movement risk.

## When to use
- Adding a service or a network to a compose file.
- A review asks what an attacker could reach from a compromised container.

## Required tools
- aie compose audit
- aie docker networks

## Procedure
1. Build a reachability table: service x network, and which service must talk to which (port, protocol).
2. Create networks per tier: `edge` (gateway and WAF), `app` (WAF and app), `data` (app, worker and Postgres/Redis) with `internal: true` where egress is not needed.
3. Attach each service only to the networks in its row; publish ports only on the edge, bound to 127.0.0.1 unless public.
4. Check with `aie compose audit` (topology section) and `aie docker networks` on a running stack.

## Best practices
- Data stores never share a network with the public entry point.
- Name networks after their purpose, not the project.

## Limits and boundaries
- Compose networks do not filter by port; for per-port policy you need host firewall rules or a different runtime.

## Checklist
- [ ] Reachability table matches the compose networks.
- [ ] Data tier on an internal network.
- [ ] Published ports limited to the edge.

## Done when
- The topology output from `aie compose audit` matches the intended table.

## Examples

Moving Postgres and Redis to `data: {internal: true}` removed their path from the WAF container while the app and worker kept access.

## Related skills
`docker-networking`, `network-security`, `docker-architecture`
