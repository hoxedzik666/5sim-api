---
name: docker-compose-review
description: Review compose files and overlays - structure, anchors, start order, healthchecks, restart policies, networks, volumes, limits, logging, secrets and exposure - with the static audit and validation. Use for every change to a compose file.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Workflow: Docker Compose review

Review compose files and overlays - structure, anchors, start order, healthchecks, restart policies, networks, volumes, limits, logging, secrets and exposure - with the static audit and validation. Use for every change to a compose file.

## Agents
- `docker-engineer`: delegate to the `docker-engineer` subagent (Agent tool)
- `docker-security-engineer`: delegate to the `docker-security-engineer` subagent (Agent tool)
- `network-architect`: delegate to the `network-architect` subagent (Agent tool)

## Steps
1. **docker-engineer**: Review structure, overlays, depends_on conditions, healthchecks, restart, limits and logging. Skills: `docker-compose`, `docker-healthchecks`, `docker-resource-limits`.
2. **docker-security-engineer**: Run aie compose audit and review privileges, socket, secrets and writable root filesystems. Skills: `container-security-audit`, `secrets-management`.
3. **network-architect**: Check networks and published ports. Skills: `docker-networking`, `network-segmentation`.

## Gates (stop and ask the owner)
- Removing volumes or changing volume names (data loss risk) needs owner approval.

## Verification
- [ ] `aie compose audit FILES --fail-on high` passes.
- [ ] `--validate` run or marked not run.

## Report
- Findings per service with severity and fix.
- Topology summary.
