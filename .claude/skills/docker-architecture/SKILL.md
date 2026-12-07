---
name: docker-architecture
description: Lay out services, networks, volumes and published ports for the whole stack - tiers (edge/proxy, WAF, applications, databases, monitoring, management), one process per container, state in volumes, explicit dependencies. Use when adding a service or reshaping the stack.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Docker architecture

Lay out services, networks, volumes and published ports for the whole stack - tiers (edge/proxy, WAF, applications, databases, monitoring, management), one process per container, state in volumes, explicit dependencies. Use when adding a service or reshaping the stack.

## When to use
- Adding a new service or splitting an existing one.
- Reviewing how the stack is wired before a production change.

## Required tools
- aie compose audit
- aie docker report

## Procedure
1. Dump the current topology - `aie compose audit docker-compose.yml waf/docker/compose.waf.yml --format json` (data.topology).
2. Assign each service to a tier and list what it must reach (service, port) and what must reach it.
3. Design networks per tier boundary, published ports only for entry points (127.0.0.1 behind the gateway), named volumes for state.
4. Write healthchecks, depends_on conditions and restart policies for start order and recovery.
5. Document the flow in the infrastructure standard and an ADR when the topology changes.

## Best practices
- Overlays (`-f a.yml -f b.yml`) for environment differences instead of copies.
- Same image for related processes (web, workers, scheduler) with different commands, as 5sim-api does.

## Limits and boundaries
- Compose is single-host; multi-host HA needs a different orchestrator and an ADR.

## Checklist
- [ ] Every service has a tier, networks, ports, volumes, healthcheck, restart and limits.
- [ ] No data store published publicly.
- [ ] Topology diagram or table updated in the infrastructure standard.

## Done when
- The topology table and Compose files agree and `aie compose audit` has no high findings.

## Examples

WAF overlay joins the `internal` network to reach `shop:5000` and publishes 127.0.0.1:8080 for the origin gateway; the shop's direct port is then removed in production.

## Related skills
`docker-networking`, `docker-compose`, `network-segmentation`
