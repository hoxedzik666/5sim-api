---
name: docker-deployment
description: Plan and review deployments of the Compose stack - build, migrate, start order with health conditions, rollback image, backup before schema changes, smoke checks - as a reviewed runbook the owner executes. Use when preparing a release or changing how the stack starts.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Docker deployment

Plan and review deployments of the Compose stack - build, migrate, start order with health conditions, rollback image, backup before schema changes, smoke checks - as a reviewed runbook the owner executes. Use when preparing a release or changing how the stack starts.

## When to use
- Preparing a release or a new service rollout.
- Changing start order, migrations or healthchecks.

## Required tools
- aie compose audit --validate
- aie dockerfile audit
- aie diag services
- aie docker report

## Procedure
1. Validate files - `aie compose audit --validate` and `aie dockerfile audit`.
2. Write the runbook: backup (`scripts/backup.sh`), build, migrate (one-shot, service_completed_successfully), start with health conditions, smoke checks (/healthz, /readyz, login page, WAF health).
3. Note the rollback (previous image tag, restore check with `scripts/restore_test.sh`).
4. On a local or staging stack run the runbook and record each step's result.

## Best practices
- Tag images with the git SHA; keep the previous tag available for rollback.
- WAF goes out in monitor mode first after any rule or config change.

## Limits and boundaries
- Agents do not deploy to production or run destructive commands (down -v, prune, restores over live data).

## Checklist
- [ ] Backup and rollback steps present.
- [ ] Health-gated start order.
- [ ] Smoke checks listed with expected results.

## Done when
- The runbook ran on a non-production stack, or each step is marked not run with the reason.

## Examples

Release with a migration: backup.sh, build web+worker, `migrate` service runs alembic upgrade and exits 0, web and worker start after service_completed_successfully, smoke checks green.

## Related skills
`infrastructure-deployment-review`, `backup-recovery`, `operational-readiness`
