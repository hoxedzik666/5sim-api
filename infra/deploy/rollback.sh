#!/usr/bin/env bash
# PROPOSED — not deployed; see .docs/operations/deploy-and-rollback.md and INFRA_V2_CONTRACTS D11.
#
# Switch the `platform` stack back to a release stored on this host (run as root; from GitHub Actions
# through infra/deploy/ssh-gate.sh -> sudo, or by the owner).
#
#   rollback.sh previous [--dry-run]   # the release before the current one
#   rollback.sh <tag>    [--dry-run]   # any release in /var/lib/platform/releases/<tag>/
#
# Images only: the stored digests are pulled again if they were pruned, the app services are
# recreated with --no-deps (migrate/panels-migrate are NOT run: an older migrate image fails on a
# newer schema revision), then health gate, digest check and smoke checks as in deploy.sh.
# Database migrations are forward-only. If the schema of the current release is not compatible with
# the target release (expand/contract rule broken), this rollback will fail its health/smoke checks:
# restore the pre-deploy backup instead (.docs/operations/backup-and-restore.md).
#
# Exit codes: 0 ok, 2 usage/unknown release, 3 preflight, 4 locked, 6 pull failed,
# 21 rollback failed (stack not healthy: owner action).
set -Eeuo pipefail
umask 077
PD_NAME=rollback
SELF_DIR=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
# shellcheck source=infra/deploy/lib.sh
. "$SELF_DIR/lib.sh"

usage() { sed -n '7,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2; }

TARGET=
while (( $# > 0 )); do
    case $1 in
        --dry-run) DRY_RUN=1; shift ;;
        -h | --help) usage; exit 0 ;;
        -*) usage; exit "$PD_EXIT_USAGE" ;;
        *) [[ -z $TARGET ]] || { usage; exit "$PD_EXIT_USAGE"; }; TARGET=$1; shift ;;
    esac
done
[[ $TARGET == previous || $TARGET =~ $PD_TAG_RE ]] || { usage; exit "$PD_EXIT_USAGE"; }
if [[ $EUID -ne 0 && $DRY_RUN != 1 ]]; then pd_die "$PD_EXIT_USAGE" "must run as root (or with --dry-run)"; fi

pd_load_config "${PLATFORM_DEPLOY_CONF:-/etc/platform/deploy.conf}"
pd_lock

CUR=$(pd_current)
if [[ $TARGET == previous ]]; then
    TARGET=$(pd_previous)
    [[ -n $TARGET ]] || pd_die "$PD_EXIT_USAGE" "no previous release recorded"
    [[ $TARGET =~ $PD_TAG_RE ]] || pd_die "$PD_EXIT_USAGE" "recorded previous release is not a valid tag"
fi
pd_load_release_check "$TARGET" || pd_die "$PD_EXIT_USAGE" "release $TARGET is not stored on this host (or its manifest is invalid)"
[[ $TARGET != "$CUR" ]] || pd_log "target $TARGET is already the current release - re-activating it (repair)"

pd_log "rollback: ${CUR:-none} -> $TARGET (images only; migrations are forward-only)"
if [[ -n $CUR && -f $(pd_release_dir "$CUR")/result ]] && grep -qx 'migrated=1' "$(pd_release_dir "$CUR")/result"; then
    pd_log "NOTE: release $CUR ran database migrations. $TARGET must be compatible with that schema"
    pd_log "      (expand/contract). If health or smoke checks fail below, use the restore runbook."
fi

# Light preflight with the target's compose.env: daemon, compose config, disk, secrets, wg0.
pd_load_release "$TARGET" || pd_die "$PD_EXIT_USAGE" "release $TARGET could not be loaded"
docker info >/dev/null 2>&1 || pd_die "$PD_EXIT_PREFLIGHT" "Docker daemon not reachable"
pd_compose config --quiet >/dev/null 2>&1 || pd_die "$PD_EXIT_PREFLIGHT" "compose config invalid with release $TARGET"

pd_ensure_images "$TARGET" || pd_die "$PD_EXIT_PULL" "could not pull the images of $TARGET - nothing changed"

rc=0
pd_activate_previous "$TARGET" || rc=$?
if (( rc != 0 )); then
    pd_history rollback "$TARGET" failed "from=${CUR:-none}"
    pd_die "$PD_EXIT_ROLLBACK_FAILED" "ROLLBACK TO $TARGET FAILED - stack not healthy; owner action (runbook)"
fi
pd_set_current "$TARGET"
pd_history rollback "$TARGET" ok "from=${CUR:-none}"
pd_log "rollback to $TARGET complete (previous is now ${CUR:-none})"
exit "$PD_EXIT_OK"
