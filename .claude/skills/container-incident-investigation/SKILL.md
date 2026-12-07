---
name: container-incident-investigation
description: Investigate a container incident - restart loops, unhealthy services, OOM kills, errors or suspected compromise - by collecting read-only evidence, building a timeline, testing hypotheses and proposing fixes, with no destructive actions. Use when a container misbehaves.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Workflow: container incident investigation

Investigate a container incident - restart loops, unhealthy services, OOM kills, errors or suspected compromise - by collecting read-only evidence, building a timeline, testing hypotheses and proposing fixes, with no destructive actions. Use when a container misbehaves.

## Agents
- `incident-investigator`: delegate to the `incident-investigator` subagent (Agent tool)
- `docker-engineer`: delegate to the `docker-engineer` subagent (Agent tool)
- `openresty-engineer`: delegate to the `openresty-engineer` subagent (Agent tool)
- `infra-security-reviewer`: delegate to the `infra-security-reviewer` subagent (Agent tool)

## Steps
1. **incident-investigator**: Collect evidence read-only (aie docker report, aie docker health, aie docker logs --since, aie logs analyze, aie waf events) and build the timeline. Skills: `incident-analysis`, `container-debugging`, `log-analysis`.
2. **docker-engineer**: Explain container-level causes (limits, healthcheck, dependencies, volumes) from the evidence. Skills: `container-debugging`, `docker-resource-limits`.
3. **openresty-engineer**: Explain gateway-level causes (Lua errors, upstream timeouts, invalid rules) from the evidence. Skills: `openresty-debugging`.
4. **infra-security-reviewer**: If compromise is suspected, list indicators and containment options for the owner. Skills: `container-security-audit`.

## Gates (stop and ask the owner)
- Restarts, rollbacks, removals, prunes and blocking actions need owner approval.
- Preserve evidence before any change; no counter-actions against external systems.

## Verification
- [ ] Every timeline entry cites a source.
- [ ] Root cause reproduced or marked as hypothesis.

## Report
- Timeline, root cause, impact.
- Immediate and follow-up actions with owners.
