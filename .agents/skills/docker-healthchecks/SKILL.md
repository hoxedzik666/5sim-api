---
name: docker-healthchecks
description: Write healthchecks that reflect real readiness - cheap local probes, sensible interval/timeout/retries/start_period, dependency-aware start order and no external calls. Use when adding a service or debugging unhealthy or flapping containers.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Docker healthchecks

Write healthchecks that reflect real readiness - cheap local probes, sensible interval/timeout/retries/start_period, dependency-aware start order and no external calls. Use when adding a service or debugging unhealthy or flapping containers.

## When to use
- A service has no healthcheck or flaps between healthy and unhealthy.
- depends_on needs service_healthy.

## Required tools
- aie docker health
- aie compose audit
- aie diag services

## Procedure
1. Probe the process itself over loopback (HTTP /healthz, pg_isready, redis-cli ping) using a binary present in the image.
2. Set start_period for slow starts, timeout below interval, retries 3.
3. Use a deeper readiness endpoint (/readyz) for monitoring, the cheap liveness one for Docker.
4. Verify with `aie docker health` (status, last output, restart count).

## Best practices
- Healthchecks never call external services or the database from a stateless liveness probe.
- Workers without HTTP get `healthcheck: disable: true` with a comment, or a process-level check.

## Limits and boundaries
- Docker only marks a container unhealthy; restarting on unhealthy needs an orchestrator or a watchdog.

## Checklist
- [ ] Probe uses a binary in the image.
- [ ] Timings set; probe is local and cheap.
- [ ] depends_on uses condition service_healthy where start order matters.

## Done when
- The container reports healthy after start and unhealthy when the process stops serving.

## Examples

`wget -q -O /dev/null http://127.0.0.1:8080/waf-health` - the WAF location returns 200 without touching Lua or the upstream.

## Related skills
`docker-compose`, `operational-readiness`, `alerting`
