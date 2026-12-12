#!/usr/bin/env bash
# Test driver for infra/installer: sources install.sh WITHOUT running main, applies installer options,
# resolves the answers, then calls one function. Used only by tests/run.sh (no root, no Docker).
#
#   driver.sh [installer options...] -- FUNCTION [ARGS...]
#
# PLATFORM_ROOT / PLATFORM_REPO point at scratch directories; the real host and repository are not touched.
set -Eeuo pipefail
here=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
# shellcheck source=infra/installer/install.sh
. "$here/../install.sh"

declare -a opts=()
while (( $# > 0 )) && [[ $1 != -- ]]; do opts+=("$1"); shift; done
[[ ${1:-} == -- ]] || { echo "driver: missing --" >&2; exit 2; }
shift
fn=${1:?function}
shift
case $fn in
    inst_* | phase_* | chk_* | render_platform_env | load_tags | secret_new | tunnel_token | deploy_local | deploy_d11 \
        | signing_key | signing_key_openssl | preflight_trusted_checkout | registry_token) ;;
    *) echo "driver: function not allowed: $fn" >&2; exit 2 ;;
esac
parse_args "${opts[@]}"
inst_init_paths
inst_clean_env
inst_load_state
inst_merge_answers
inst_apply_defaults
"$fn" "$@"
