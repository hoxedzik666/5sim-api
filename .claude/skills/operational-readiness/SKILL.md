---
name: operational-readiness
description: Decide whether a service or WAF change is ready to run - health checks, limits, logs, metrics, alerts, runbooks, backups, rollback, security review and monitor-mode soak - with evidence for each item. Use before go-live or before switching the WAF to enforce.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Operational readiness review

Decide whether a service or WAF change is ready to run - health checks, limits, logs, metrics, alerts, runbooks, backups, rollback, security review and monitor-mode soak - with evidence for each item. Use before go-live or before switching the WAF to enforce.

## When to use
- A new service or major change is about to go live.
- Switching WAF mode from monitor to challenge or enforce.

## Required tools
- aie config audit
- aie docker report
- aie waf fp-report
- aie waf score-test
- aie diag report

## Procedure
1. Walk the checklist below and attach evidence (command output, file, link) per item.
2. For WAF mode changes require a monitor-mode soak with the false-positive report reviewed and rules promoted to validated with reviewed_by.
3. List gaps with owner decisions (accept, fix before go-live).
4. Give a go/no-go recommendation; the owner decides.

## Best practices
- Readiness is evidence, not intent; missing evidence is a gap.
- Re-run the review after any gap is fixed.

## Limits and boundaries
- The agent recommends; it does not flip production modes or deploy.

## Checklist
- [ ] Health, limits, logs, metrics and alerts in place.
- [ ] Backup, rollback and runbook tested.
- [ ] Security review done; WAF soak and FP review done for mode changes.

## Done when
- A readiness table with evidence and a go/no-go recommendation exists.

## Examples

Enforce switch: 7 days monitor, fp-report shows WAF-1401 firing on a partner crawler - rule kept experimental, others validated, enforce approved by the owner for validated rules only.

## Related skills
`docker-deployment`, `alerting`, `infrastructure-deployment-review`
