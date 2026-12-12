#!/usr/bin/env bash
# PROPOSED — not deployed. Platform installer entry point (ADR-019): a thin wrapper so the owner runs
# `sudo ./install.sh` from the repository root. Everything lives in infra/installer/install.sh;
# owner guide: .docs/operations/install.md. `./install.sh --help` lists phases and options.
set -Eeuo pipefail
here=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
exec bash "$here/infra/installer/install.sh" "$@"
