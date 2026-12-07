---
name: alerting
description: Write alerts that fire on user impact or real risk - WAF failing open, evaluation errors, block-rate spikes, upstream 5xx, certificate expiry, container restarts - each with a threshold, duration, severity and runbook. Use when adding or tuning alerts.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Alerting

Write alerts that fire on user impact or real risk - WAF failing open, evaluation errors, block-rate spikes, upstream 5xx, certificate expiry, container restarts - each with a threshold, duration, severity and runbook. Use when adding or tuning alerts.

## When to use
- A new failure mode needs paging or a ticket.
- Alerts are noisy or missed an incident.

## Required tools
- aie logs analyze
- aie waf events
- aie docker health

## Procedure
1. List failure modes from incidents and the threat model; keep only those needing human action.
2. For each: condition, `for` duration, severity (page or ticket), runbook link, owner.
3. Back-test the threshold on historical logs with `aie logs analyze` where available.
4. Store rules in monitoring/alerts/ and note which are proposed vs active.

## Best practices
- Alert on symptoms (5xx, latency, fail-open) before causes.
- Every page has a runbook with the first three commands to run.

## Limits and boundaries
- Alert delivery (Telegram, e-mail) uses the owner's channels; never send alerts to third parties.

## Checklist
- [ ] Each alert has duration, severity, runbook and owner.
- [ ] Threshold back-tested or marked untested.
- [ ] No alert without a required action.

## Done when
- Alert rules are versioned with test status per rule.

## Examples

`WafEvalErrors`: rate(waf_eval_errors_total[5m]) > 0 for 10m, severity page, runbook openresty-debugging - the WAF is failing open.

## Related skills
`prometheus-metrics`, `incident-analysis`, `operational-readiness`
