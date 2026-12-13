#!/usr/bin/env bash
set -Eeuo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)

usage() {
    cat <<'HELP'
Usage: bash scripts/compose-payments.sh [--server|--local]
       --platform-env FILE [--platform-env FILE ...] --payments-env FILE
       [--monitoring-json FILE] [--profile payments-infra|payments-app|payments-bot|own-node]
       [check|up]

check is the default. It renders all profiles with unresolved host paths and
role env files, and pipes the JSON to the checker without printing the model.
For local v2, supply platform interpolation files in the same order as the
root Compose include. An alternate local state directory uses PLATFORM_LOCAL_DIR.
up requires one explicit profile, targets stagenet payment services only and
uses local images. The platform and its database migrations must already be ready.
HELP
}

fail() {
    printf 'compose-payments: %s\n' "$1" >&2
    exit 2
}

input_path() {
    realpath -e -- "$1" 2>/dev/null || fail "An input file is missing"
}

base=$root/infra/compose.yml
payments_env=
platform_env=()
baseline=()
profile=
action=check
while (($#)); do
    case $1 in
        --help|-h) usage; exit 0 ;;
        --server) base=$root/infra/compose.yml; shift ;;
        --local) base=$root/docker-compose.yml; shift ;;
        --platform-env|--payments-env|--monitoring-json|--profile)
            (($# >= 2)) || fail "An option requires a value"
            case $1 in
                --platform-env) platform_env+=("$(input_path "$2")") ;;
                --payments-env) payments_env=$(input_path "$2") ;;
                --monitoring-json) baseline=(--baseline "$(input_path "$2")") ;;
                --profile) profile=$2 ;;
            esac
            shift 2 ;;
        check|up)
            action=$1
            shift
            (($# == 0)) || fail "Unexpected arguments after command"
            ;;
        *) fail "Unknown option or command" ;;
    esac
done

[[ -n $payments_env && ${#platform_env[@]} -gt 0 ]] || fail "Supply platform and payments interpolation files"
case $action:$profile in
    check:|up:payments-infra|up:payments-app|up:payments-bot|up:own-node) ;;
    *) fail "up requires one allowed profile. check always validates all profiles" ;;
esac

umask 077
keys_file=$(mktemp)
trap 'rm -f -- "$keys_file"' EXIT

# Read only names for collision detection. Payments interpolation has a small,
# namespaced allow-list. Role credentials belong in the separate role file.
if ! python3 - "$keys_file" "$payments_env" "${platform_env[@]}" <<'PY'
import json
import re
import sys
from pathlib import Path

output, payments, *platform = map(Path, sys.argv[1:])
allowed = {
    "XMR_TOR_TAG", "XMR_WALLET_TAG", "XMR_WALLET_FILE", "XMR_MONEROPAY_TAG",
    "XMR_NODES_HOST_FILE", "XMR_SECRETS_DIR",
    "XMR_WORKER_PAYMENTS_ENV_FILE", "XMR_BOT_ENV_FILE", "XMR_PRIMARY_SECRET_FILE",
    "XMR_WITNESS_1_SECRET_FILE", "XMR_WITNESS_2_SECRET_FILE", "XMR_PAYMENTS_ENABLED",
}

def names(path, *, strict=False):
    keys = set()
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.match(r"^\s*(?:export[ \t]+)?([A-Za-z_][A-Za-z_0-9]*)\s*=", line)
        if strict and (not match or match[1] not in allowed or match[1] in keys):
            raise ValueError
        if match:
            keys.add(match[1])
    return keys

try:
    payment_keys = names(payments, strict=True)
    platform_keys = set().union(*(names(file) for file in platform))
    if payment_keys & platform_keys:
        raise ValueError
    output.write_text(json.dumps({
        "payments": sorted(payment_keys), "local": [], "platform": sorted(platform_keys),
    }))
except (OSError, ValueError):
    sys.exit(1)
PY
then
    fail "Invalid interpolation files, duplicate keys or platform key collision"
fi

# Do not inherit Compose options, project selection or interpolation values.
clean_env=(env -i "PATH=$PATH" "HOME=$HOME" COMPOSE_DISABLE_ENV_FILE=1)
if [[ -n ${PLATFORM_LOCAL_DIR:-} ]]; then
    [[ $PLATFORM_LOCAL_DIR == /* ]] || fail "PLATFORM_LOCAL_DIR must be absolute"
    clean_env+=("PLATFORM_LOCAL_DIR=$PLATFORM_LOCAL_DIR")
fi
compose=("${clean_env[@]}" docker compose)
for file in "${platform_env[@]}" "$payments_env"; do
    compose+=(--env-file "$file")
done
compose+=(-f "$base" -f "$root/infra/compose.payments.yml")

if ! "${compose[@]}" --profile payments-infra --profile payments-app --profile payments-bot --profile own-node \
    config --format json --no-path-resolution --no-env-resolution 2>/dev/null |
    python3 "$root/scripts/check_payments_compose.py" --env-keys "$keys_file" "${baseline[@]}"; then
    fail "Static Compose validation failed. Check the profiles and interpolation inputs."
fi

[[ $action == up ]] || exit 0

# Keep base services out of the start operation. The application profile
# starts the three payment dependencies, waits, then starts the worker alone.
case $profile in
    own-node)
        "${compose[@]}" --profile "$profile" up -d --no-deps --no-build --pull never monerod
        ;;
    payments-bot)
        "${compose[@]}" --profile "$profile" up -d --no-deps --no-build --pull never bot
        ;;
    payments-infra|payments-app)
        "${compose[@]}" --profile "$profile" up -d --wait --wait-timeout 600 --no-build --pull never moneropay
        if [[ $profile == payments-app ]]; then
            "${compose[@]}" --profile "$profile" up -d --no-deps --no-build --pull never worker-payments
        fi
        ;;
esac
