#!/usr/bin/env bash
# CI / local check: `docker compose config --quiet` of the platform stack with a DUMMY env and DUMMY
# secret files, in a scratch copy of the repository (agents and CI never read the real .env or
# secrets). Also validates the deploy mock stack and the example release manifest.
#
#   bash infra/deploy/ci-compose-config.sh            # from the repository root
#
# Needs docker compose v2, python3 with PyYAML. Exit 0 = every file validates.
set -Eeuo pipefail
REPO=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../.." && pwd)
S=$(mktemp -d)
trap 'rm -rf -- "$S"' EXIT

mkdir -p "$S/infra"
cp -r "$REPO/infra/." "$S/infra/"
rm -rf "$S/infra/secrets"
mkdir -p "$S/infra/secrets" "$S/sessions"
printf 'DUMMY=1\n' > "$S/.env"     # placeholder for env_file ../.env; never the real file

# Dummy interpolation values (non-secret names from infra/README.md and infra/deploy).
cat > "$S/platform.env" <<'EOF'
HUB_TAG=v0.0.0
WAF_TAG=v0.0.0
PANEL_TAG=v0.0.0
HUB_IMAGE=ghcr.io/owner/operations-hub@sha256:1111111111111111111111111111111111111111111111111111111111111111
WAF_IMAGE=ghcr.io/owner/waf-gateway@sha256:2222222222222222222222222222222222222222222222222222222222222222
PANEL_IMAGE=ghcr.io/owner/platform-panels@sha256:3333333333333333333333333333333333333333333333333333333333333333
POSTGRES_DB=dummy
POSTGRES_USER=dummy
WAF_KEY_ID=k0
PUBLIC_HOST=shop.example.com
JOURNAL_GID=999
EOF

rc=0
check() { # label compose-file...
    local label=$1 args=() f secrets
    shift
    for f in "$@"; do args+=(-f "$f"); done
    # one dummy file per declared file secret (path relative to the compose file's directory)
    secrets=$(python3 - "$@" <<'PY'
import os, sys, yaml
for path in sys.argv[1:]:
    data = yaml.safe_load(open(path)) or {}
    for name, spec in (data.get("secrets") or {}).items():
        f = (spec or {}).get("file")
        if f and "$" not in f:
            print(os.path.normpath(os.path.join(os.path.dirname(path), f)))
PY
)
    while IFS= read -r f; do
        [[ -n $f ]] || continue
        mkdir -p "$(dirname "$f")"
        [[ -e $f ]] || printf 'dummy' > "$f"
    done <<< "$secrets"
    if (cd "$S" && docker compose --env-file "$S/platform.env" "${args[@]}" config --quiet); then
        echo "compose config ok: $label"
    else
        echo "compose config FAILED: $label" >&2
        rc=1
    fi
}

check "infra/compose.yml" "$S/infra/compose.yml"
if [[ -f $S/infra/compose.monitoring.yml ]]; then
    check "infra/compose.yml + compose.monitoring.yml" "$S/infra/compose.yml" "$S/infra/compose.monitoring.yml"
fi
mkdir -p "$S/mock-secrets" && printf 'dummy' > "$S/mock-secrets/mock_db_password"
printf 'V2DEP_SECRETS_DIR=%s\n' "$S/mock-secrets" >> "$S/platform.env"
check "infra/deploy/tests/mock/compose.yml" "$S/infra/deploy/tests/mock/compose.yml"

if bash "$REPO/infra/deploy/manifest.sh" check "$REPO/infra/deploy/release-manifest.example" --prefix ghcr.io/owner/ >/dev/null; then
    echo "manifest example ok"
else
    echo "manifest example FAILED" >&2
    rc=1
fi
exit "$rc"
