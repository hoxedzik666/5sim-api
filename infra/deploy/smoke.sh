#!/usr/bin/env bash
# PROPOSED — not deployed; see .docs/operations/deploy-and-rollback.md ("Smoke checks").
#
# Run the post-deploy smoke checks against the running stack (read-only HTTP GETs):
#   - gateway /healthz with Host: $PUBLIC_HOST from a throw-away container on the edge network
#   - /readyz of shop and web, /healthz of the panels, inside each container on loopback
#
#   smoke.sh [<tag>]      # default: the current release (its waf-gateway image runs the probe)
#
# Exit: 0 all green, 2 usage/unknown release, 1 a check failed.
set -Eeuo pipefail
PD_NAME=smoke
SELF_DIR=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
# shellcheck source=infra/deploy/lib.sh
. "$SELF_DIR/lib.sh"

pd_load_config "${PLATFORM_DEPLOY_CONF:-/etc/platform/deploy.conf}"
tag=${1:-$(pd_current)}
[[ $tag =~ $PD_TAG_RE ]] || { pd_log "no (valid) release tag"; exit "$PD_EXIT_USAGE"; }
pd_load_release "$tag" || { pd_log "release $tag not stored on this host"; exit "$PD_EXIT_USAGE"; }
pd_smoke || exit 1
pd_log "smoke checks green for $tag"
