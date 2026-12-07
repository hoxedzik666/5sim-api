---
name: infrastructure-backup-validation
description: Validate that backups exist, cover every stateful component and restore - inventory volumes and data, take a backup, restore into a scratch database, check integrity and record RPO and RTO - without touching live data. Use periodically and before risky changes.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Workflow: backup validation

Validate that backups exist, cover every stateful component and restore - inventory volumes and data, take a backup, restore into a scratch database, check integrity and record RPO and RTO - without touching live data. Use periodically and before risky changes.

## Agents
- `devops-engineer`: delegate to the `devops-engineer` subagent (Agent tool)
- `docker-engineer`: delegate to the `docker-engineer` subagent (Agent tool)
- `infra-security-reviewer`: delegate to the `infra-security-reviewer` subagent (Agent tool)

## Steps
1. **docker-engineer**: Inventory stateful volumes and bind mounts (aie docker volumes, compose files). Skills: `docker-volumes`.
2. **devops-engineer**: Run scripts/backup.sh and scripts/restore_test.sh into a scratch database; check integrity with a health query or row counts. Skills: `backup-recovery`.
3. **infra-security-reviewer**: Check backup storage, permissions and encryption; confirm backups are not in the repository. Skills: `secrets-management`.

## Gates (stop and ask the owner)
- Restores over live data and deletion of old backups need owner approval.

## Verification
- [ ] Restore test ran into a scratch database, or marked not run with reason.
- [ ] Every stateful component is classified.

## Report
- Inventory, backup and restore results, RPO and RTO.
- Gaps and recommendations.
