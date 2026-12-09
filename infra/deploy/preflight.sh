#!/usr/bin/env bash
# PROPOSED — not deployed; see .docs/operations/deploy-and-rollback.md.
#
# Read-only preflight of the host for the CURRENT release (or a stored one): the same checks deploy.sh
# runs before it changes anything. Safe to run at any time; changes nothing.
#
#   preflight.sh [<tag>]      # default: the current release
#
# Exit: 0 ok, 2 usage/unknown release, 3 a check failed.
set -Eeuo pipefail
PD_NAME=preflight
SELF_DIR=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
# shellcheck source=infra/deploy/lib.sh
. "$SELF_DIR/lib.sh"
DRY_RUN=1   # read-only: pd_run never executes here

pd_load_config "${PLATFORM_DEPLOY_CONF:-/etc/platform/deploy.conf}"
tag=${1:-$(pd_current)}
first=0
if [[ -z $tag ]]; then
    pd_log "no current release recorded; checking as a first deploy"
    first=1
else
    [[ $tag =~ $PD_TAG_RE ]] || { pd_log "invalid tag"; exit "$PD_EXIT_USAGE"; }
    pd_load_release "$tag" || { pd_log "release $tag not stored on this host"; exit "$PD_EXIT_USAGE"; }
fi
pd_preflight "$first" || exit "$PD_EXIT_PREFLIGHT"
pd_log "preflight ok"
