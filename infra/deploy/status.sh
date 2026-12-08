#!/usr/bin/env bash
# PROPOSED — not deployed; see .docs/operations/deploy-and-rollback.md.
#
# Print the recorded release state (no secrets: tags, digests, history lines).
#   status.sh
set -Eeuo pipefail
PD_NAME=status
SELF_DIR=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
# shellcheck source=infra/deploy/lib.sh
. "$SELF_DIR/lib.sh"
DRY_RUN=1

pd_load_config "${PLATFORM_DEPLOY_CONF:-/etc/platform/deploy.conf}"
cur=$(pd_current)
prev=$(pd_previous)
echo "current:  ${cur:-none}"
echo "previous: ${prev:-none}"
if [[ -n $cur ]] && pd_load_release "$cur"; then
    for k in "${PD_IMAGE_KEYS[@]}"; do ref="M_$k"; echo "  $k=${!ref}"; done
fi
if [[ -f $CFG_RELEASES_DIR/history.log ]]; then
    echo "history (last 10):"
    tail -n 10 -- "$CFG_RELEASES_DIR/history.log"
fi
