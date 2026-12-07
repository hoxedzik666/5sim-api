---
name: grafana-dashboards
description: Design dashboards that answer operational questions for the gateway and WAF - traffic and actions by mode, top rules, latency percentiles, errors and fail-open count - kept as versioned JSON next to the metrics they use. Use when building or reviewing dashboards.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Dashboards

Design dashboards that answer operational questions for the gateway and WAF - traffic and actions by mode, top rules, latency percentiles, errors and fail-open count - kept as versioned JSON next to the metrics they use. Use when building or reviewing dashboards.

## When to use
- Metrics exist and need a view for operators.
- A dashboard is noisy or misses the signal used in incidents.

## Required tools
- aie waf events
- aie logs analyze

## Procedure
1. Start from the questions (from prometheus-metrics) and give each a panel.
2. Top row: request rate, error rate, p99 latency, WAF action split; second row: top rules, fail-open/eval errors, rate-limit hits.
3. Store the dashboard JSON in monitoring/dashboards/ with the datasource as a variable.
4. Check every panel against data from a local replay before calling it done.

## Best practices
- Rates and percentiles, not raw counters.
- Link panels to the runbook for the alert they relate to.

## Limits and boundaries
- Without a running Grafana the dashboard is proposed, not verified.

## Checklist
- [ ] Each panel maps to a question.
- [ ] JSON versioned.
- [ ] Panels checked against data or marked unverified.

## Done when
- The dashboard file exists and its verification status is stated.

## Examples

Panel `WAF would-block (monitor)`: rate of events with recommended block while mode is monitor - the number to watch before switching to enforce.

## Related skills
`prometheus-metrics`, `alerting`, `log-analysis`
