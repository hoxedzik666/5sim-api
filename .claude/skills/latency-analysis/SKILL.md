---
name: latency-analysis
description: Break request latency into gateway, WAF and upstream time using access log fields and bounded benchmarks, find the slow component and quantify regressions. Use when users or monitoring report slowness or a change may add latency.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Latency analysis

Break request latency into gateway, WAF and upstream time using access log fields and bounded benchmarks, find the slow component and quantify regressions. Use when users or monitoring report slowness or a change may add latency.

## When to use
- p99 latency rose or timeouts appeared.
- A change adds work to the request path.

## Required tools
- aie logs analyze
- aie bench
- aie waf analyze

## Procedure
1. Get the JSON access log for the window and run `aie logs analyze --kind access --slow 1.0`.
2. Compare $request_time with $upstream_response_time per route to split gateway and upstream cost.
3. For gateway cost, reproduce locally with `aie bench` with the WAF on and in monitor mode, then with the access phase removed in a test config.
4. Name the dominant component with numbers and propose one change.

## Best practices
- Percentiles, not averages; report the sample size.
- Compare the same routes and time windows.

## Limits and boundaries
- Log timings have millisecond resolution; sub-millisecond WAF cost needs benchmarks.

## Checklist
- [ ] Gateway vs upstream split computed.
- [ ] Slow routes listed with counts.
- [ ] Reproduction or reason it was not possible.

## Done when
- The slow component is named with evidence and a measurable next step.

## Examples

p99 2.1 s on /d/* with upstream_response_time 2.0 s - the app, not the WAF; handed to the Delivery Hub performance reviewer.

## Related skills
`performance-profiling`, `load-testing`, `log-analysis`
