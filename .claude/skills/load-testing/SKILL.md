---
name: load-testing
description: Run small, bounded load tests against local or owner-authorized lab targets only - fixed request counts, limited concurrency, comparable baselines - and never against external or production systems. Use when capacity or overhead must be estimated.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Bounded load testing

Run small, bounded load tests against local or owner-authorized lab targets only - fixed request counts, limited concurrency, comparable baselines - and never against external or production systems. Use when capacity or overhead must be estimated.

## When to use
- Estimating WAF overhead or the effect of a config change under concurrency.
- The owner asks for a capacity estimate in a lab.

## Required tools
- aie bench

## Procedure
1. Confirm the target is loopback or a private lab address the owner approved; `aie bench` refuses public and link-local targets.
2. Warm up, then run `aie bench URL --requests N --concurrency C` for the direct upstream and the WAF route with the same N and C.
3. Increase concurrency stepwise (1, 4, 16, 64) and stop at errors or saturation.
4. Report p50/p90/p99, req/s and errors per step with the commands.

## Best practices
- Run each measurement at least twice; report the spread.
- Keep other load off the machine during the run.

## Limits and boundaries
- Hard caps: 5000 requests and 64 concurrency per run. Never point load at Cloudflare, third-party APIs or production.

## Checklist
- [ ] Target authorized and local.
- [ ] Same parameters for baseline and change.
- [ ] Errors recorded, not only latency.

## Done when
- The report shows a table per step and states the limits of the environment.

## Examples

`aie bench http://127.0.0.1:8080/ --requests 2000 --concurrency 16` vs the same against :5000 shows the gateway adds about 1 ms at p50.

## Related skills
`latency-analysis`, `performance-profiling`, `openresty-performance`
