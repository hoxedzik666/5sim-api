---
name: docker-networking
description: Design and analyse Docker networks - bridge networks per tier, internal networks without egress, DNS service discovery, published ports versus network membership, and what Docker networks do not isolate. Use when deciding which containers can talk or analysing reachability.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Docker networking

Design and analyse Docker networks - bridge networks per tier, internal networks without egress, DNS service discovery, published ports versus network membership, and what Docker networks do not isolate. Use when deciding which containers can talk or analysing reachability.

## When to use
- Adding a service that needs to reach or be reached by others.
- Reviewing isolation between tiers.

## Required tools
- aie docker networks
- aie compose audit

## Procedure
1. List networks and members (`aie docker networks`, or topology from `aie compose audit --format json`).
2. Build the reachability table - same network means every port is reachable between members.
3. Put data stores on networks shared only with their clients; mark networks without egress `internal: true`.
4. Check published ports separately - they bypass network membership and may bypass host firewalls (Docker inserts its own iptables rules).

## Best practices
- Service names are DNS names on user-defined networks; avoid container IPs and links.
- Keep the management plane on its own network.

## Limits and boundaries
- Docker networks are not a security boundary against a compromised container on the same network; add auth and TLS between tiers that need it.

## Checklist
- [ ] Reachability table matches intent.
- [ ] Published ports reviewed separately.
- [ ] Internal networks used for tiers with no egress need.

## Done when
- Each allowed path has a reason and every other path is closed by network design.

## Examples

5sim-api puts web, workers, db and redis on one `internal` network: any app container can reach Postgres on 5432 - acceptable inside one app, but a monitoring container joined there would reach it too.

## Related skills
`network-segmentation`, `network-security`, `docker-architecture`
