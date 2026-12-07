---
name: backup-recovery
description: Make backups restorable - what is backed up (Postgres, Redis if needed, configs, certificates), where, how often, encryption, retention and a tested restore into a scratch database - without touching live data. Use before destructive or schema changes and when validating the backup process.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Backup and recovery

Make backups restorable - what is backed up (Postgres, Redis if needed, configs, certificates), where, how often, encryption, retention and a tested restore into a scratch database - without touching live data. Use before destructive or schema changes and when validating the backup process.

## When to use
- Before any destructive or schema-changing step.
- Periodic proof that backups restore.

## Required tools
- aie docker volumes
- aie compose audit

## Procedure
1. Inventory state - named volumes (`aie docker volumes`), bind mounts, external secrets - and mark which are backed up.
2. Run `bash scripts/backup.sh` before risky steps (the project rule) and note the file name, never its contents.
3. Restore into a scratch database with `bash scripts/restore_test.sh` (never over live data) and check row counts or a health query.
4. Record RPO/RTO achieved and gaps (unbacked volumes, unencrypted copies).

## Best practices
- Follow the 3-2-1 idea: copies in more than one place, one off-host.
- Backups are sensitive data; never print or commit them (backups/ and appdb_dump_*.sql).

## Limits and boundaries
- Restores over live databases need explicit owner approval.

## Checklist
- [ ] Every stateful volume classified.
- [ ] Backup taken before the risky step.
- [ ] Restore tested into scratch.

## Done when
- A restore test result and the backup inventory are in the report.

## Examples

Before adding a NOT NULL column: backup.sh, restore_test.sh into appdb_restore_check, migration tested there first.

## Related skills
`infrastructure-backup-validation`, `docker-volumes`, `docker-deployment`
