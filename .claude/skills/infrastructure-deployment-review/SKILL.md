---
name: infrastructure-deployment-review
description: Review a planned deployment of the stack or the WAF - runbook, backups, migrations, health-gated start, smoke checks, rollback, monitor-mode rollout and readiness evidence - and give a go/no-go recommendation to the owner. Use before any deployment.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Workflow: infrastructure deployment review

Review a planned deployment of the stack or the WAF - runbook, backups, migrations, health-gated start, smoke checks, rollback, monitor-mode rollout and readiness evidence - and give a go/no-go recommendation to the owner. Use before any deployment.

## Agents
- `waf-project-manager`: delegate to the `waf-project-manager` subagent (Agent tool)
- `devops-engineer`: delegate to the `devops-engineer` subagent (Agent tool)
- `docker-engineer`: delegate to the `docker-engineer` subagent (Agent tool)
- `infra-security-reviewer`: delegate to the `infra-security-reviewer` subagent (Agent tool)
- `observability-engineer`: delegate to the `observability-engineer` subagent (Agent tool)

## Steps
1. **devops-engineer**: Write or check the runbook (backup, build, migrate, start, smoke checks, rollback) and CI status. Skills: `docker-deployment`, `ci-cd`, `backup-recovery`.
2. **docker-engineer**: Validate compose and Dockerfiles and the start order. Skills: `docker-compose`, `docker-healthchecks`.
3. **observability-engineer**: Confirm logs, metrics and alerts cover the change. Skills: `alerting`, `log-analysis`.
4. **infra-security-reviewer**: Confirm the security review is done and no high findings are open. Skills: `container-security-audit`, `owasp-review`.
5. **waf-project-manager**: Compile the readiness table and the go/no-go recommendation. Skills: `operational-readiness`.

## Gates (stop and ask the owner)
- The deployment itself is executed by the owner; agents do not deploy.
- WAF mode changes beyond monitor need explicit owner approval.

## Verification
- [ ] `aie config audit --fail-on high` passes.
- [ ] Runbook steps tested on a non-production stack or marked not run.

## Report
- Readiness table with evidence.
- Go/no-go recommendation and open risks.
