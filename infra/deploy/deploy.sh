#!/usr/bin/env bash
# PROPOSED — not deployed; see .docs/operations/deploy-and-rollback.md and INFRA_V2_CONTRACTS D11.
#
# Deploy one release of the `platform` stack on the VPS (run as root; from GitHub Actions through the
# SSH forced command infra/deploy/ssh-gate.sh -> sudo, or by the owner on the host).
#
#   deploy.sh <tag> --manifest <file|->  [--first-deploy] [--dry-run]
#   deploy.sh <tag>                      [--dry-run]        # redeploy a release already stored on the host
#
# Steps (each failure has its own exit code, lib.sh):
#   1. lock (one deploy/rollback at a time), validate the manifest (tag, image prefix, digests)
#   2. preflight: disk, compose config, secret files by name, wg0, registry token by name, PUBLIC_HOST,
#      current release recorded (or --first-deploy)                       -> 3 on failure, no change
#   3. pull the three digests (temporary registry login, logout after)   -> 6 on failure, no change
#   4. data services up (db, redis, waf-db, waf-redis) and healthy
#   5. backup (scripts/backup.sh per database and/or infra/backup restic) -> 5 on failure, no change
#   6. one-shot migrations (migrate, panels-migrate) - only after the backup succeeded
#   7. `docker compose up -d`, health gate per service, image digests verified, smoke checks
#   8. success: release recorded in /var/lib/platform/releases (current/previous/history.log)
#   Any failure in 6-7: automatic rollback to the current release (images only, no migrations)
#   -> 20 when the previous release is healthy again, 21 when it is not (owner action).
#
# DB migrations are forward-only. An image rollback is safe only because every migration must be
# backward compatible with the previous release (expand/contract, see the runbook). A migration that
# breaks the old code needs the restore runbook, not this script.
set -Eeuo pipefail
umask 077
PD_NAME=deploy
SELF_DIR=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
# shellcheck source=infra/deploy/lib.sh
. "$SELF_DIR/lib.sh"

usage() { sed -n '6,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2; }

TAG=
MANIFEST_SRC=
FIRST_DEPLOY=0
while (( $# > 0 )); do
    case $1 in
        --manifest) [[ $# -ge 2 ]] || { usage; exit "$PD_EXIT_USAGE"; }; MANIFEST_SRC=$2; shift 2 ;;
        --first-deploy) FIRST_DEPLOY=1; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h | --help) usage; exit 0 ;;
        -*) usage; exit "$PD_EXIT_USAGE" ;;
        *) [[ -z $TAG ]] || { usage; exit "$PD_EXIT_USAGE"; }; TAG=$1; shift ;;
    esac
done
[[ $TAG =~ $PD_TAG_RE ]] || { pd_log "invalid or missing tag (expected vX.Y.Z[-pre])"; usage; exit "$PD_EXIT_USAGE"; }
if [[ $EUID -ne 0 && $DRY_RUN != 1 ]]; then pd_die "$PD_EXIT_USAGE" "must run as root (or with --dry-run)"; fi

pd_load_config "${PLATFORM_DEPLOY_CONF:-/etc/platform/deploy.conf}"
pd_lock

STAGE=$(mktemp -d "${TMPDIR:-/tmp}/platform-deploy.$TAG.XXXXXX")
# shellcheck disable=SC2329  # invoked by the EXIT trap
cleanup() { rm -rf -- "$STAGE"; }
trap cleanup EXIT

# ---------------------------------------------------------------- 1. manifest
case $MANIFEST_SRC in
    -) head -c 8192 > "$STAGE/manifest.env" ;;
    '')
        [[ -f $(pd_release_dir "$TAG")/manifest.env ]] || pd_die "$PD_EXIT_USAGE" "no --manifest given and release $TAG is not stored on this host"
        cp -- "$(pd_release_dir "$TAG")/manifest.env" "$STAGE/manifest.env"
        ;;
    *) [[ -f $MANIFEST_SRC ]] || pd_die "$PD_EXIT_USAGE" "manifest file not found"; head -c 8192 -- "$MANIFEST_SRC" > "$STAGE/manifest.env" ;;
esac
pd_manifest_validate "$STAGE/manifest.env" "$CFG_IMAGE_PREFIX" "$TAG" || pd_die "$PD_EXIT_USAGE" "manifest rejected"
pd_write_compose_env "$STAGE/compose.env" "$TAG"
pd_log "release $TAG (commit ${M_GIT_COMMIT:0:12}) from $M_SOURCE_REPOSITORY"
for k in "${PD_IMAGE_KEYS[@]}"; do ref="M_$k"; pd_log "  $k ${!ref}"; done

PREV=$(pd_current)

# ---------------------------------------------------------------- 2. preflight (nothing changes)
PD_RELEASE_ENV=$STAGE/compose.env
pd_preflight "$FIRST_DEPLOY" || pd_die "$PD_EXIT_PREFLIGHT" "preflight failed - nothing changed"
pd_log "preflight passed (current release: ${PREV:-none})"

# Failure after this point: record and roll back.
MIGRATED=0
fail_and_rollback() {
    local reason=$1 failed_dir rc
    trap - ERR
    pd_log "DEPLOY FAILED at: $reason"
    if [[ $DRY_RUN != 1 ]]; then
        failed_dir="$CFG_RELEASES_DIR/failed/$TAG-$(date -u +%Y%m%dT%H%M%SZ)"
        mkdir -p -- "$failed_dir"
        cp -- "$STAGE/manifest.env" "$STAGE/compose.env" "$failed_dir/"
        printf 'reason=%s\nmigrated=%s\nprevious=%s\n' "$reason" "$MIGRATED" "${PREV:-}" > "$failed_dir/result"
    fi
    if [[ $MIGRATED == 1 ]]; then
        pd_log "NOTE: migrations of $TAG were applied and stay applied (forward-only). The previous images"
        pd_log "      must work with the new schema (expand/contract). If they do not: restore runbook."
    fi
    if [[ -z $PREV ]]; then
        pd_history deploy "$TAG" failed-no-previous "$reason"
        pd_die "$PD_EXIT_ROLLBACK_FAILED" "first deploy failed and there is no previous release to roll back to"
    fi
    pd_log "ROLLBACK to $PREV"
    rc=0
    PD_NAME=deploy/rollback pd_activate_previous "$PREV" || rc=$?
    if (( rc == 0 )); then
        pd_history deploy "$TAG" rolled-back "$reason; running $PREV"
        pd_log "rollback to $PREV succeeded; current release stays $PREV"
        exit "$PD_EXIT_ROLLED_BACK"
    fi
    pd_history deploy "$TAG" rollback-failed "$reason; rollback to $PREV failed"
    pd_die "$PD_EXIT_ROLLBACK_FAILED" "ROLLBACK TO $PREV FAILED - the stack is not healthy; follow the runbook (restore, manual compose up)"
}

# ---------------------------------------------------------------- 3. images
pd_ensure_images "$TAG" || pd_die "$PD_EXIT_PULL" "image pull failed - nothing changed"

# ---------------------------------------------------------------- 4. data services
mapfile -t ALL_SERVICES < <(pd_all_services)
DATA=()
for s in $CFG_DATA_SERVICES; do pd_in_list "$s" "${ALL_SERVICES[@]}" && DATA+=("$s"); done
if (( ${#DATA[@]} > 0 )); then
    pd_log "data services: ${DATA[*]}"
    pd_run pd_compose up -d --no-build --no-deps "${DATA[@]}" >&2 || pd_die "$PD_EXIT_PREFLIGHT" "data services did not start"
    pd_wait_services "$CFG_HEALTH_TIMEOUT" "${DATA[@]}" || pd_die "$PD_EXIT_PREFLIGHT" "data services not healthy - app containers untouched"
fi

# ---------------------------------------------------------------- 5. backup
pd_backup "$FIRST_DEPLOY" "$TAG" || pd_die "$PD_EXIT_BACKUP" "backup failed - no migration ran, app containers untouched"

# ---------------------------------------------------------------- 6. migrations (after the backup)
for s in $CFG_MIGRATE_SERVICES; do
    pd_in_list "$s" "${ALL_SERVICES[@]}" || continue
    pd_log "migration: $s"
    MIGRATED=1
    pd_run pd_compose up -d --no-build --no-deps --force-recreate "$s" >&2 || fail_and_rollback "migration $s did not start"
    pd_wait_services "$CFG_MIGRATE_TIMEOUT" "$s" || fail_and_rollback "migration $s failed"
done

# ---------------------------------------------------------------- 7. start, health gate, verify, smoke
pd_log "starting release $TAG"
pd_run pd_compose up -d --no-build >&2 || fail_and_rollback "compose up"
pd_wait_services "$CFG_HEALTH_TIMEOUT" "${ALL_SERVICES[@]}" || fail_and_rollback "health gate"
if [[ $DRY_RUN != 1 ]]; then pd_verify_images || fail_and_rollback "image digest check"; fi
pd_smoke || fail_and_rollback "smoke checks"

# ---------------------------------------------------------------- 8. record
if [[ $DRY_RUN == 1 ]]; then
    pd_log "[dry-run] would record release $TAG in $CFG_RELEASES_DIR"
    exit "$PD_EXIT_OK"
fi
DEST=$(pd_release_dir "$TAG")
mkdir -p -- "$DEST"
chmod 0700 "$DEST"
cp -- "$STAGE/manifest.env" "$STAGE/compose.env" "$DEST/"
pd_release_image_ids > "$DEST/image-ids"
printf 'deployed_at=%s\nmigrated=%s\nprevious=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$MIGRATED" "${PREV:-}" > "$DEST/result"
pd_set_current "$TAG"
pd_history deploy "$TAG" ok "previous=${PREV:-none}"
pd_log "release $TAG deployed (previous: ${PREV:-none})"
exit "$PD_EXIT_OK"
