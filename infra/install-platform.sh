#!/usr/bin/env bash
# Compatibility entry point. The canonical installer lives at the repository root.
set -Eeuo pipefail
here=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
exec bash "$here/../install.sh" "$@"
