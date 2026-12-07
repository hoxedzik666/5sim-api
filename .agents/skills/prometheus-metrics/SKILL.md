---
name: prometheus-metrics
description: Define useful metrics for the gateway and WAF - requests by status and action, rule hits, evaluation time histogram, errors, rate-limit hits - with bounded label cardinality and no sensitive labels. Use when adding metrics or designing what to measure.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Prometheus-style metrics

Define useful metrics for the gateway and WAF - requests by status and action, rule hits, evaluation time histogram, errors, rate-limit hits - with bounded label cardinality and no sensitive labels. Use when adding metrics or designing what to measure.

## When to use
- Adding observability to the WAF or gateway.
- Logs are being used for numbers a metric should provide.

## Required tools
- aie logs analyze
- aie waf events

## Procedure
1. List the questions metrics must answer (Is the WAF blocking? Is it slow? Is it failing open?).
2. Define each metric: name with unit suffix (`waf_eval_seconds`), type (counter, histogram), labels from a fixed set (mode, action, rule_id, category).
3. Choose collection (an exporter reading shared dict counters on a loopback-only endpoint, or log-derived metrics) and document it in monitoring/.
4. Verify locally that values change when fixtures are replayed.

## Best practices
- Never use client IP, path or user agent as a label (unbounded and sensitive).
- Counters for events, histograms for durations; avoid gauges for things that should be rates.

## Limits and boundaries
- No metrics stack runs in this repository yet; metric endpoints are proposals until implemented and tested.

## Checklist
- [ ] Each metric answers a named question.
- [ ] Labels bounded and non-sensitive.
- [ ] Collection path documented.

## Done when
- The metric list is in the observability standard and at least one metric is verified locally, or marked proposed.

## Examples

`waf_requests_total{mode,action}`, `waf_rule_hits_total{rule_id}`, `waf_eval_seconds` histogram with buckets 0.0005-0.05, `waf_eval_errors_total`.

## Related skills
`grafana-dashboards`, `alerting`, `log-analysis`
