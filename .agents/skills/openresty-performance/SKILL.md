---
name: openresty-performance
description: Tune the gateway for latency and throughput - workers versus CPU limits, keepalive to upstreams, shared dict sizing, log volume, Lua cost per request and body inspection. Use before increasing traffic, enabling body inspection or when latency regresses.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# OpenResty performance

Tune the gateway for latency and throughput - workers versus CPU limits, keepalive to upstreams, shared dict sizing, log volume, Lua cost per request and body inspection. Use before increasing traffic, enabling body inspection or when latency regresses.

## When to use
- WAF route p99 is noticeably above direct upstream p99.
- CPU limit changes or worker count is reconsidered.

## Required tools
- aie bench
- aie logs analyze
- aie docker report

## Procedure
1. Measure WAF vs direct upstream with `aie bench` on the local stack (same requests, same concurrency).
2. Compare $request_time and $upstream_response_time in the JSON access log to isolate gateway cost.
3. Check worker_processes against the container CPU limit, keepalive in upstream blocks, and log volume.
4. Change one thing at a time and re-measure.

## Best practices
- worker_processes auto follows host CPUs, not cgroup limits on every version - set it explicitly when CPU-limited.
- Keep body inspection off unless a rule needs it; it buffers bodies and adds memory per request.

## Limits and boundaries
- Local numbers show relative cost only; capacity planning needs a staging run approved by the owner.

## Checklist
- [ ] Baseline and after numbers with commands.
- [ ] One change per measurement.
- [ ] Worker count, keepalive and log volume checked against the CPU limit.

## Done when
- The overhead is quantified and within budget, or the bottleneck is named with evidence.

## Examples

Enabling keepalive 16 to the shop upstream cut p99 by removing a TCP handshake per request.

## Related skills
`lua-performance`, `latency-analysis`, `performance-profiling`
