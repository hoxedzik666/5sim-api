---
name: container-debugging
description: Debug failing or misbehaving containers with read-only evidence - status, health, logs, exit codes, restarts, networks, mounts and configuration - before anyone restarts anything. Use when a container exits, restarts, is unhealthy or cannot reach a dependency.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Container debugging

Debug failing or misbehaving containers with read-only evidence - status, health, logs, exit codes, restarts, networks, mounts and configuration - before anyone restarts anything. Use when a container exits, restarts, is unhealthy or cannot reach a dependency.

## When to use
- A container is restarting, exited or unhealthy.
- A service cannot reach another service.

## Required tools
- aie docker status
- aie docker health
- aie docker logs
- aie docker networks
- aie compose audit

## Procedure
1. State: `aie docker status` and `aie docker health` (state, health, restart count, last probe output).
2. Logs: `aie docker logs NAME --since 30m --tail 500` (redacted).
3. Exit codes: 137 OOM or kill, 143 SIGTERM, 1 application error, 126/127 command not found or not executable.
4. Connectivity: shared network (`aie docker networks`), service name DNS, port, healthcheck of the dependency.
5. Configuration drift - compare running image tag and compose file (`aie compose audit`).

## Best practices
- Collect evidence before any restart; a restart destroys the state you need.
- Write down the exact time window for log correlation.

## Limits and boundaries
- `aie docker` has no exec by design; if a shell inside the container is truly needed, ask the owner to run it.

## Checklist
- [ ] State, logs, exit code and connectivity checked.
- [ ] Hypothesis stated with evidence.
- [ ] No restart, removal or prune done without owner approval.

## Done when
- The cause is identified or the missing evidence is named.

## Examples

worker restarts with exit 137 every few minutes: OOM - memory limit below peak; evidence from health restart count and logs ending abruptly.

## Related skills
`incident-analysis`, `docker-healthchecks`, `log-analysis`
