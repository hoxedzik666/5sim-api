#!/usr/bin/env bash
# shellcheck disable=SC2015,SC2016  # `check && ok || bad` (ok never fails); literal $(id) is a test input
# Local end-to-end test of infra/deploy against a MOCK Compose project `v2dep` on the local Docker
# daemon. Touches only things named v2dep*: project v2dep, container v2dep-registry (registry:2 on
# 127.0.0.1), images 127.0.0.1:<port>/v2dep/* and v2dep-*, networks v2dep_*. No real secrets (one
# throw-away test password/token generated here), nothing leaves the host.
#
#   bash infra/deploy/tests/run-mock-test.sh            # run all scenarios, clean up afterwards
#   V2DEP_KEEP=1 bash infra/deploy/tests/run-mock-test.sh  # keep containers/images for inspection
#
# Needs: root (deploy.sh checks root-owned config), docker + compose v2, jq, flock, the images
# python:3.13-slim-bookworm, openresty/openresty:1.27.1.2-alpine, postgres:16-alpine, registry:2.
# Optional V2DEP_PYTHON = a python with `bcrypt` -> the registry requires a login (tests the
# temporary-DOCKER_CONFIG login path of pd_ensure_images); without it the registry is anonymous.
set -Eeuo pipefail

HERE=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
DEPLOY_DIR=$(cd "$HERE/.." && pwd)
REPO=$(cd "$DEPLOY_DIR/../.." && pwd)
MOCK=$HERE/mock
PORT=${V2DEP_REGISTRY_PORT:-5550}
REG=127.0.0.1:$PORT
PREFIX=$REG/v2dep/
PROJECT=v2dep
WORK=$(mktemp -d /tmp/v2dep.XXXXXX)
chmod 0700 "$WORK"
PASS=0
FAIL=0
RESULTS=()

[[ $EUID -eq 0 ]] || { echo "run as root (the deploy scripts require a root-owned config)" >&2; exit 2; }

say() { printf '\n=== %s\n' "$*"; }
ok() { PASS=$((PASS + 1)); RESULTS+=("PASS  $*"); printf 'PASS  %s\n' "$*"; }
bad() { FAIL=$((FAIL + 1)); RESULTS+=("FAIL  $*"); printf 'FAIL  %s\n' "$*"; }
# Dummy interpolation values inline only (never exported: shell env would override deploy.sh's env files).
mcompose() { HUB_TAG=x WAF_TAG=x PANEL_TAG=x HUB_IMAGE=x PANEL_IMAGE=x docker compose -p "$PROJECT" -f "$MOCK/compose.yml" --env-file "$WORK/platform.env" "$@"; }

cleanup() {
    if [[ ${V2DEP_KEEP:-0} == 1 ]]; then
        echo "V2DEP_KEEP=1: leaving project $PROJECT, v2dep-registry and $WORK"
        return
    fi
    HUB_TAG=x WAF_TAG=x PANEL_TAG=x HUB_IMAGE=x PANEL_IMAGE=x \
        docker compose -p "$PROJECT" -f "$MOCK/compose.yml" --env-file "$WORK/platform.env" down --remove-orphans >/dev/null 2>&1 || true
    docker rm -f v2dep-registry >/dev/null 2>&1 || true
    { docker image ls -q --filter "reference=$REG/v2dep/*"; docker image ls -q --filter 'reference=v2dep-*'; } \
        | sort -u | xargs -r docker image rm -f >/dev/null 2>&1 || true
    rm -rf -- "$WORK"
}
trap cleanup EXIT

# Refuse to run next to an existing v2dep project (we would take it over).
if docker ps -a --filter "label=com.docker.compose.project=$PROJECT" -q | grep -q .; then
    echo "a compose project $PROJECT already exists; remove it first" >&2
    exit 2
fi

# ---------------------------------------------------------------- registry (local only)
say "local registry $REG"
mkdir -p "$WORK/registry" "$WORK/dockercfg" "$WORK/secrets" "$WORK/logs"
LOGIN=0
TOKEN=$(head -c 18 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')   # throw-away test credential
printf '%s' "$TOKEN" > "$WORK/token"
chmod 0600 "$WORK/token"
if [[ -n ${V2DEP_PYTHON:-} ]] && "$V2DEP_PYTHON" -c 'import bcrypt' 2>/dev/null; then
    "$V2DEP_PYTHON" -c 'import bcrypt,sys; print("v2dep:" + bcrypt.hashpw(open(sys.argv[1],"rb").read(), bcrypt.gensalt()).decode())' \
        "$WORK/token" > "$WORK/registry/htpasswd"
    docker run -d --name v2dep-registry -p "$REG:5000" \
        -e REGISTRY_AUTH=htpasswd -e REGISTRY_AUTH_HTPASSWD_REALM=v2dep \
        -e REGISTRY_AUTH_HTPASSWD_PATH=/auth/htpasswd -v "$WORK/registry/htpasswd:/auth/htpasswd:ro" \
        registry:2 >/dev/null
    LOGIN=1
else
    docker run -d --name v2dep-registry -p "$REG:5000" registry:2 >/dev/null
fi
for _ in $(seq 1 30); do
    code=$(curl -s -o /dev/null -w '%{http_code}' "http://$REG/v2/" || true)
    [[ $code == 200 || $code == 401 ]] && break
    sleep 1
done
echo "registry up (auth: $LOGIN)"
if [[ $LOGIN == 1 ]]; then
    DOCKER_CONFIG=$WORK/dockercfg docker login "$REG" -u v2dep --password-stdin < "$WORK/token" >/dev/null 2>&1
fi

# ---------------------------------------------------------------- images
say "build and push mock images"
declare -A DIGEST
build_push() { # repo variant dockerfile [MODE]
    local repo=$1 variant=$2 file=$3 mode=${4:-good} ref out
    ref="$REG/v2dep/$repo:$variant"
    docker build -q -f "$MOCK/$file" --build-arg MODE="$mode" --build-arg VERSION="$repo-$variant" -t "$ref" "$MOCK" >/dev/null
    out=$(DOCKER_CONFIG=$WORK/dockercfg docker push "$ref" 2>&1)
    DIGEST[$repo:$variant]=$(printf '%s\n' "$out" | grep -oE 'digest: sha256:[0-9a-f]{64}' | tail -n1 | cut -d' ' -f2)
    [[ ${DIGEST[$repo:$variant]} =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "push of $ref gave no digest" >&2; exit 1; }
    echo "  $repo:$variant ${DIGEST[$repo:$variant]:0:19}"
    # Drop the local copy: deploy.sh must pull by digest like on the VPS.
    docker image rm -f "$ref" >/dev/null
}
for v in good1 good2; do
    build_push operations-hub "$v" Dockerfile.app
    build_push platform-panels "$v" Dockerfile.app
    build_push waf-gateway "$v" Dockerfile.gw
done
build_push operations-hub badhealth Dockerfile.app badhealth
build_push operations-hub badready Dockerfile.app badready
build_push operations-hub badmigrate Dockerfile.app badmigrate

manifest() { # tag hubvariant panelvariant wafvariant
    bash "$DEPLOY_DIR/manifest.sh" write --tag "$1" --commit "$(printf '%040d' 0 | tr 0 a)" --repo v2dep/mock \
        --hub "${PREFIX}operations-hub@${DIGEST[operations-hub:$2]}" \
        --panel "${PREFIX}platform-panels@${DIGEST[platform-panels:$3]}" \
        --waf "${PREFIX}waf-gateway@${DIGEST[waf-gateway:$4]}" > "$WORK/$1.manifest"
}
manifest v1.0.0 good1 good1 good1
manifest v1.1.0 good2 good2 good2
manifest v1.2.0 badhealth good2 good2
manifest v1.3.0 badready good2 good2
manifest v1.4.0 badmigrate good2 good2

# ---------------------------------------------------------------- host-like configuration
say "configuration in $WORK"
printf 'mock-only-password' > "$WORK/secrets/mock_db_password"
mkdir -p "$WORK/releases" "$WORK/repo/scripts"
cp "$REPO/scripts/backup.sh" "$WORK/repo/scripts/backup.sh"   # writes into $WORK/repo/backups only
cat > "$WORK/platform.env" <<EOF
PUBLIC_HOST=shop.example.com
V2DEP_SECRETS_DIR=$WORK/secrets
EOF
cat > "$WORK/deploy.conf" <<EOF
COMPOSE_FILES=$MOCK/compose.yml
COMPOSE_PROJECT=$PROJECT
PLATFORM_ENV_FILE=$WORK/platform.env
RELEASES_DIR=$WORK/releases
LOCK_FILE=$WORK/deploy.lock
IMAGE_PREFIX=$PREFIX
REGISTRY=$REG
REGISTRY_USER=v2dep
REGISTRY_TOKEN_FILE=$WORK/token
REGISTRY_LOGIN=$LOGIN
HUB_LOCAL_NAME=v2dep-operations-hub
WAF_LOCAL_NAME=v2dep-waf-gateway
PANEL_LOCAL_NAME=v2dep-platform-panels
DATA_SERVICES=db
MIGRATE_SERVICES="migrate panels-migrate"
HEALTH_TIMEOUT=45
MIGRATE_TIMEOUT=45
MIN_UPTIME=2
POLL_INTERVAL=1
MIN_FREE_MB=200
REQUIRE_WG=0
BACKUP_DRIVER=scripts
BACKUP_TARGETS=hub:v2dep-db-1
BACKUP_KEEP=14
BACKUP_REPO_DIR=$WORK/repo
SMOKE_EDGE_NETWORK=${PROJECT}_edge
SMOKE_EDGE_IP=10.251.0.250
SMOKE_GATEWAY_URL=http://10.251.0.20:8080
SMOKE_GATEWAY_PATHS=/healthz
SMOKE_EXEC_CHECKS="shop:5000:/readyz waf-panel:8000:/healthz"
SMOKE_RETRIES=2
EOF
chmod 0600 "$WORK/deploy.conf"
export PLATFORM_DEPLOY_CONF=$WORK/deploy.conf

run() { # name expected_rc command...
    local name=$1 want=$2 rc
    shift 2
    set +e
    "$@" > "$WORK/logs/$name.log" 2>&1
    rc=$?
    set -e
    if [[ $rc == "$want" ]]; then ok "$name: exit $rc"; else bad "$name: exit $rc (expected $want) - log: $WORK/logs/$name.log"; tail -n 25 "$WORK/logs/$name.log"; fi
}
current() { head -n1 "$WORK/releases/current" 2>/dev/null || echo none; }
previous() { head -n1 "$WORK/releases/previous" 2>/dev/null || echo none; }
expect_eq() { if [[ $2 == "$3" ]]; then ok "$1 = $3"; else bad "$1 = $2 (expected $3)"; fi; }
image_of() { docker inspect -f '{{.Image}}' "$(mcompose ps -q "$1")" 2>/dev/null || echo none; }
id_of() { docker image inspect -f '{{.Id}}' "$1" 2>/dev/null || echo missing; }

D=$DEPLOY_DIR

# ---------------------------------------------------------------- scenarios
say "1 refusals before any change"
# A stale variable in the caller's shell must not override the release (lib.sh unsets it).
export HUB_IMAGE=stale-value-from-shell
run invalid-tag 2 bash "$D/deploy.sh" 1.0 --manifest "$WORK/v1.0.0.manifest"
run tag-mismatch 2 bash "$D/deploy.sh" v9.9.9 --manifest "$WORK/v1.0.0.manifest"
sed "s#$PREFIX#ghcr.io/evil/#" "$WORK/v1.0.0.manifest" > "$WORK/foreign.manifest"
run foreign-prefix 2 bash "$D/deploy.sh" v1.0.0 --manifest "$WORK/foreign.manifest"
printf 'MANIFEST_VERSION=1\nRELEASE_TAG=v1.0.0\nRELEASE_TAG=v1.0.0\n' > "$WORK/dup.manifest"
run duplicate-key 2 bash "$D/deploy.sh" v1.0.0 --manifest "$WORK/dup.manifest"
run no-first-deploy-flag 3 bash "$D/deploy.sh" v1.0.0 --manifest "$WORK/v1.0.0.manifest"
run dry-run-first 0 bash "$D/deploy.sh" v1.0.0 --manifest "$WORK/v1.0.0.manifest" --first-deploy --dry-run
expect_eq "containers after dry-run" "$(mcompose ps -a -q | wc -l | tr -d ' ')" 0
expect_eq "current after dry-run" "$(current)" none

unset HUB_IMAGE
say "2 first deploy v1.0.0 (manifest on stdin, like the SSH gate)"
run deploy-v1.0.0 0 bash -c "bash '$D/deploy.sh' v1.0.0 --manifest - --first-deploy < '$WORK/v1.0.0.manifest'"
expect_eq "current" "$(current)" v1.0.0
expect_eq "shop image" "$(image_of shop)" "$(id_of "${PREFIX}operations-hub@${DIGEST[operations-hub:good1]}")"
grep -q 'pulling' "$WORK/logs/deploy-v1.0.0.log" && ok "v1.0.0 images pulled by digest" || bad "no pull logged"

say "3 deploy v1.1.0 (success)"
run deploy-v1.1.0 0 bash "$D/deploy.sh" v1.1.0 --manifest "$WORK/v1.1.0.manifest"
expect_eq "current" "$(current)" v1.1.0
expect_eq "previous" "$(previous)" v1.0.0
expect_eq "shop image" "$(image_of shop)" "$(id_of "${PREFIX}operations-hub@${DIGEST[operations-hub:good2]}")"
expect_eq "waf-gateway image" "$(image_of waf-gateway)" "$(id_of "${PREFIX}waf-gateway@${DIGEST[waf-gateway:good2]}")"
expect_eq "waf-panel image" "$(image_of waf-panel)" "$(id_of "${PREFIX}platform-panels@${DIGEST[platform-panels:good2]}")"
n=$(find "$WORK/repo/backups" -name 'hub_*.dump' -type f | wc -l | tr -d ' ')
[[ $n -ge 2 ]] && ok "pre-migration backups written: $n (names only)" || bad "backups: $n"
grep -q $'\tdeploy\tv1.1.0\tok\t' "$WORK/releases/history.log" && ok "history records v1.1.0 ok" || bad "history"

say "4 deploy v1.2.0 - health gate failure triggers automatic rollback"
SHOP_BEFORE=$(mcompose ps -q shop)
run deploy-v1.2.0-badhealth 20 bash "$D/deploy.sh" v1.2.0 --manifest "$WORK/v1.2.0.manifest"
expect_eq "current" "$(current)" v1.1.0
expect_eq "shop image after rollback" "$(image_of shop)" "$(id_of "${PREFIX}operations-hub@${DIGEST[operations-hub:good2]}")"
# compose up itself stops at the unhealthy dependency (shop) before our per-service gate runs.
grep -qE 'DEPLOY FAILED at: (compose up|health gate)' "$WORK/logs/deploy-v1.2.0-badhealth.log" \
    && grep -q 'is unhealthy' "$WORK/logs/deploy-v1.2.0-badhealth.log" && ok "failure reason: unhealthy shop stopped the start" || bad "reason missing"
ls -d "$WORK"/releases/failed/v1.2.0-* >/dev/null 2>&1 && ok "failed release kept for diagnosis" || bad "no failed dir"

say "5 deploy v1.3.0 - smoke failure (healthy container, /readyz 503) triggers rollback"
run deploy-v1.3.0-badready 20 bash "$D/deploy.sh" v1.3.0 --manifest "$WORK/v1.3.0.manifest"
expect_eq "current" "$(current)" v1.1.0
grep -q 'smoke checks' "$WORK/logs/deploy-v1.3.0-badready.log" && ok "failure reason: smoke checks" || bad "reason missing"
expect_eq "shop image after rollback" "$(image_of shop)" "$(id_of "${PREFIX}operations-hub@${DIGEST[operations-hub:good2]}")"

say "6 deploy v1.4.0 - migration failure: app containers untouched, rollback"
SHOP_BEFORE=$(mcompose ps -q shop)
run deploy-v1.4.0-badmigrate 20 bash "$D/deploy.sh" v1.4.0 --manifest "$WORK/v1.4.0.manifest"
grep -q 'migration migrate failed' "$WORK/logs/deploy-v1.4.0-badmigrate.log" && ok "failure reason: migration" || bad "reason missing"
expect_eq "shop container unchanged" "$(mcompose ps -q shop)" "$SHOP_BEFORE"
expect_eq "current" "$(current)" v1.1.0

say "7 lock: a second deploy while one runs"
exec 8>>"$WORK/deploy.lock"
flock -n 8
run locked 4 bash "$D/deploy.sh" v1.1.0
flock -u 8
exec 8>&-

say "8 rollback.sh previous after pruning the v1.0.0 images (re-pull by digest)"
for r in "operations-hub:good1" "platform-panels:good1" "waf-gateway:good1"; do
    repo=${r%%:*}
    docker image rm -f "$PREFIX$repo@${DIGEST[$r]}" "v2dep-$repo:v1.0.0" >/dev/null 2>&1 || true
done
# Informational: with the containerd image store a digest reference can survive `image rm -f`; the
# assertion below is on what the rollback actually had to pull (from its own log).
for r in "operations-hub:good1" "platform-panels:good1" "waf-gateway:good1"; do
    printf 'note  after prune %s: %s\n' "$r" "$(id_of "$PREFIX${r%%:*}@${DIGEST[$r]}" | cut -c1-19)"
done
run rollback-previous 0 bash "$D/rollback.sh" previous
expect_eq "current" "$(current)" v1.0.0
expect_eq "previous" "$(previous)" v1.1.0
expect_eq "shop image" "$(image_of shop)" "$(id_of "${PREFIX}operations-hub@${DIGEST[operations-hub:good1]}")"
expect_eq "waf-panel image" "$(image_of waf-panel)" "$(id_of "${PREFIX}platform-panels@${DIGEST[platform-panels:good1]}")"
pulled=$(grep -c 'rollback: pulling ' "$WORK/logs/rollback-previous.log" || true)
grep 'rollback: pulling ' "$WORK/logs/rollback-previous.log" | sed 's/^.*pulling /note  re-pulled /' | cut -c1-110 || true
[[ $pulled -ge 1 ]] && ok "rollback re-pulled $pulled pruned digest(s) through the registry login" || bad "no pull in rollback"

say "9 rollback.sh <tag>, unknown tag, dry-run"
run rollback-unknown 2 bash "$D/rollback.sh" v7.7.7
run rollback-dry 0 bash "$D/rollback.sh" v1.1.0 --dry-run
expect_eq "current after dry-run" "$(current)" v1.0.0
run rollback-v1.1.0 0 bash "$D/rollback.sh" v1.1.0
expect_eq "current" "$(current)" v1.1.0
expect_eq "shop image" "$(image_of shop)" "$(id_of "${PREFIX}operations-hub@${DIGEST[operations-hub:good2]}")"
run redeploy-stored 0 bash "$D/deploy.sh" v1.1.0
run preflight 0 bash "$D/preflight.sh"
run smoke 0 bash "$D/smoke.sh"
run status 0 bash "$D/status.sh"

say "10 SSH gate refusals (valid commands would exec sudo; not installed here)"
for c in "" "deploy" "deploy v1" "deploy v1.0.0 extra" "deploy v1.0.0;id" 'rollback $(id)' "rollback latest" "status now" "shell" "deploy ../../x"; do
    set +e
    SSH_ORIGINAL_COMMAND=$c bash "$D/ssh-gate.sh" >/dev/null 2>&1 </dev/null
    rc=$?
    set -e
    [[ $rc == 2 ]] && ok "gate refuses '$c'" || bad "gate rc=$rc for '$c'"
done

say "secret hygiene: the test token never appears in any log"
if grep -rqF "$TOKEN" "$WORK/logs" "$WORK/releases"; then bad "token found in logs"; else ok "token absent from logs and release state"; fi

say "summary"
printf '%s\n' "${RESULTS[@]}" | grep -c '^PASS' | xargs printf 'passed: %s\n'
printf 'failed: %s\n' "$FAIL"
echo "history.log:"
cat "$WORK/releases/history.log"
(( FAIL == 0 ))
