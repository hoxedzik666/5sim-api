---
name: incident-analysis
description: Investigate an incident in the gateway or containers with evidence - timeline, signals (logs, events, health, restarts), hypothesis testing, root cause, impact and follow-ups - without destructive actions. Use when something broke or attack traffic needs to be understood.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Incident analysis

Investigate an incident in the gateway or containers with evidence - timeline, signals (logs, events, health, restarts), hypothesis testing, root cause, impact and follow-ups - without destructive actions. Use when something broke or attack traffic needs to be understood.

## When to use
- Outage, error spike, restart loop or suspicious traffic.
- A post-incident review is requested.

## Required tools
- aie docker report
- aie docker logs
- aie logs analyze
- aie waf events
- aie diag report

## Procedure
1. Fix the time window and collect evidence read-only - `aie docker report`, `aie docker logs <svc> --since`, `aie logs analyze`, `aie waf events`.
2. Build a timeline of changes (git log, deploys, rule changes) and signals.
3. State hypotheses and test each against the evidence; drop the ones the evidence contradicts.
4. Write root cause, impact (who, how long), what stopped it and follow-ups with owners.

## Best practices
- Preserve evidence before anyone restarts or cleans up.
- Blameless wording; describe systems and decisions, not people.

## Limits and boundaries
- No restarts, rollbacks, deletions or blocking of external parties without the owner's approval; no counter-actions against attackers.

## Checklist
- [ ] Timeline with sources.
- [ ] Root cause supported by evidence.
- [ ] Follow-ups with owners.

## Done when
- The incident report is written and every claim cites evidence.

## Examples

Restart loop: `aie docker health` showed the WAF healthcheck failing after a rule deploy; `aie waf rules-validate` reproduced an invalid transform; fix plus a CI gate on rules-validate.

## Related skills
`container-debugging`, `openresty-debugging`, `log-analysis`
