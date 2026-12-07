---
name: docker-volumes
description: Manage persistent data safely - named volumes versus bind mounts, ownership for non-root containers, read-only mounts, backups and the rule that volumes are never deleted without approval. Use when a service stores data or mounts host paths.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Docker volumes and data

Manage persistent data safely - named volumes versus bind mounts, ownership for non-root containers, read-only mounts, backups and the rule that volumes are never deleted without approval. Use when a service stores data or mounts host paths.

## When to use
- A service needs persistent or shared files.
- Permissions fail for a non-root container user.

## Required tools
- aie docker volumes
- aie compose audit

## Procedure
1. Choose named volumes for service data, bind mounts only for host-managed files (and read-only where possible, `:ro`).
2. Match ownership to the container user (uid 10001 for 5sim-api; see scripts/prepare_sessions_dir.sh).
3. List every volume with its backup method and restore test.
4. Check `aie docker volumes` for unused volumes and socket mounts; report, never delete.

## Best practices
- Never mount /var/run/docker.sock.
- Keep secrets out of volumes that are backed up unencrypted.

## Limits and boundaries
- `docker volume rm`, `down -v` and prune are destructive and need the owner's approval plus a backup.

## Checklist
- [ ] Every volume has an owner, purpose and backup.
- [ ] Bind mounts read-only unless writes are required.
- [ ] No Docker socket or host root mounted.

## Done when
- Data survives container recreation and has a tested restore.

## Examples

postgres_data is backed up with scripts/backup.sh and proven with scripts/restore_test.sh before any migration.

## Related skills
`backup-recovery`, `docker-hardening`, `secrets-management`
