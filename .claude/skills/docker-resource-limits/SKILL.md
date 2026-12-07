---
name: docker-resource-limits
description: Set and tune CPU, memory and pids limits so one service cannot starve the host - sizing from measurements, OOM and throttling signals, and matching application worker counts to limits. Use when adding services or diagnosing OOM kills and CPU throttling.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Container resource limits

Set and tune CPU, memory and pids limits so one service cannot starve the host - sizing from measurements, OOM and throttling signals, and matching application worker counts to limits. Use when adding services or diagnosing OOM kills and CPU throttling.

## When to use
- A service has no limits (audit finding no-resource-limits).
- Containers are OOM-killed or slow under CPU throttling.

## Required tools
- aie compose audit
- aie docker health
- aie bench

## Procedure
1. Measure normal and peak usage (docker stats over a representative run, or `aie bench` load locally).
2. Set memory limit at peak plus headroom; CPU limit to the share the host can give; pids_limit to cover workers and threads.
3. Align app concurrency - gunicorn workers, nginx worker_processes - with the CPU limit.
4. Watch restarts (`aie docker health` restart counts) and exit code 137 (OOM).

## Best practices
- Data stores get memory limits above their configured caches (shared_buffers, maxmemory).
- Document limits next to the service with the measurement that justified them.

## Limits and boundaries
- Limits that are too tight cause outages; change production limits only with the owner's approval.

## Checklist
- [ ] Memory, CPU and pids limits set with a reason.
- [ ] App concurrency matches CPU.
- [ ] Limits checked against observed usage (aie docker report) or marked unmeasured.

## Done when
- Services run under load without OOM or sustained throttling.

## Examples

WAF: cpus 1.0, memory 256m, pids_limit 256 - two shared dicts of 10m each plus LuaJIT per worker fit with headroom.

## Related skills
`performance-profiling`, `docker-hardening`, `openresty-performance`
