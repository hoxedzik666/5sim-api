# shellcheck shell=bash
# PROPOSED — not deployed; see .docs/operations/deploy-and-rollback.md and INFRA_V2_CONTRACTS D11.
#
# Shared functions for infra/deploy/*.sh. Sourced, never executed. Every caller runs with
# `set -Eeuo pipefail` and sets PD_NAME before sourcing.
#
# Rules this library keeps:
#  - Nothing is ever eval'ed or sourced from data: the config file and the release manifest are parsed
#    line by line against allow-lists and regular expressions.
#  - No secret value is read into a variable or printed. Secret files are checked by name with stat
#    (exists, regular, non-empty); the registry token goes from its file straight to
#    `docker login --password-stdin` and the temporary Docker config is deleted after the pull.
#  - `docker compose config` output can contain env_file values, so it is never printed: only
#    `--quiet`, `--services`, or JSON piped into jq that selects names, files and image strings
#    (with --no-env-resolution).
#  - Every state change goes through pd_run, so --dry-run prints it instead.

# shellcheck disable=SC2034  # library: constants and CFG_* settings are used by the sourcing scripts

# ---------------------------------------------------------------- exit codes (documented contract)
readonly PD_EXIT_OK=0
readonly PD_EXIT_USAGE=2          # bad arguments, invalid manifest or config: nothing changed
readonly PD_EXIT_PREFLIGHT=3      # a preflight check failed: nothing changed
readonly PD_EXIT_LOCKED=4         # another deploy/rollback holds the lock: nothing changed
readonly PD_EXIT_BACKUP=5         # backup failed: images may be pulled, nothing started or migrated
readonly PD_EXIT_PULL=6           # registry login or pull failed: nothing changed
readonly PD_EXIT_ROLLED_BACK=20   # deploy failed after changes began; previous release restored and healthy
readonly PD_EXIT_ROLLBACK_FAILED=21  # deploy or rollback failed and the stack is NOT healthy: owner action

# Release tag: v<major>.<minor>.<patch>[-<pre-release>]. Same pattern in release.yml, deploy.yml,
# ssh-gate.sh and manifest.sh. Keeps tags safe as file names and arguments.
readonly PD_TAG_RE='^v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(-[0-9A-Za-z][0-9A-Za-z.-]{0,39})?$'
readonly PD_DIGEST_RE='^sha256:[0-9a-f]{64}$'
readonly PD_SERVICE_RE='^[a-z0-9][a-z0-9_.-]{0,62}$'
readonly PD_HOST_RE='^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$'

# Manifest keys -> repository name of the image (contract: three images, INFRA_V2_CONTRACTS 1).
readonly PD_IMAGE_KEYS=(HUB_IMAGE WAF_IMAGE PANEL_IMAGE)
pd_image_repo() {
    case $1 in
        HUB_IMAGE) echo operations-hub ;;
        WAF_IMAGE) echo waf-gateway ;;
        PANEL_IMAGE) echo platform-panels ;;
        *) return 1 ;;
    esac
}

PD_NAME=${PD_NAME:-platform-deploy}
DRY_RUN=${DRY_RUN:-0}

# Compose gives the caller's environment precedence over --env-file values. A stale HUB_TAG or
# COMPOSE_FILE in an owner's root shell would silently change what gets deployed, so drop them.
unset HUB_TAG WAF_TAG PANEL_TAG HUB_IMAGE WAF_IMAGE PANEL_IMAGE RELEASE_TAG \
    COMPOSE_FILE COMPOSE_PROJECT_NAME COMPOSE_PROFILES COMPOSE_ENV_FILES COMPOSE_PATH_SEPARATOR

# ---------------------------------------------------------------- logging
pd_log() {
    local msg
    msg="$(date -u +%Y-%m-%dT%H:%M:%SZ) ${PD_NAME}: $*"
    printf '%s\n' "$msg" >&2
    if [[ $DRY_RUN != 1 ]] && command -v logger >/dev/null 2>&1; then
        logger -t platform-deploy -- "${PD_NAME}: $*" 2>/dev/null || true
    fi
}
pd_die() {
    local code=$1
    shift
    pd_log "ERROR: $*"
    exit "$code"
}
pd_in_list() {
    local needle=$1 item
    shift
    for item in "$@"; do [[ $item == "$needle" ]] && return 0; done
    return 1
}

# Run a state-changing command, or print it in dry-run mode. Arguments are printed %q-quoted.
pd_run() {
    if [[ $DRY_RUN == 1 ]]; then
        printf '[dry-run] +' >&2
        printf ' %q' "$@" >&2
        printf '\n' >&2
        return 0
    fi
    "$@"
}

# ---------------------------------------------------------------- configuration
# Defaults match infra/compose.yml and the host layout created by infra/host/bootstrap-debian13.sh.
CFG_COMPOSE_FILES=/opt/5sim-api/infra/compose.yml
CFG_COMPOSE_PROJECT=platform
CFG_PLATFORM_ENV_FILE=/etc/platform/platform.env
CFG_RELEASES_DIR=/var/lib/platform/releases
CFG_LOCK_FILE=/run/lock/platform-deploy.lock
CFG_IMAGE_PREFIX=
CFG_REGISTRY=ghcr.io
CFG_REGISTRY_USER=
CFG_REGISTRY_TOKEN_FILE=/etc/platform/ghcr-read-token
CFG_REGISTRY_LOGIN=1
CFG_HUB_LOCAL_NAME=operations-hub
CFG_WAF_LOCAL_NAME=waf-gateway
CFG_PANEL_LOCAL_NAME=platform-panels
CFG_DATA_SERVICES="db redis waf-db waf-redis"
CFG_MIGRATE_SERVICES="migrate panels-migrate"
CFG_APP_SERVICES=
CFG_HEALTH_TIMEOUT=300
CFG_MIGRATE_TIMEOUT=900
CFG_MIN_UPTIME=10
CFG_POLL_INTERVAL=3
CFG_MIN_FREE_MB=3072
CFG_DOCKER_ROOT=/var/lib/docker
CFG_REQUIRE_WG=1
CFG_WG_IF=wg0
CFG_BACKUP_DRIVER=scripts
CFG_BACKUP_TARGETS="hub:platform-db-1 waf:platform-waf-db-1"
CFG_BACKUP_KEEP=14
CFG_BACKUP_REPO_DIR=/opt/5sim-api
# Installed root-owned copy (infra/backup/install.sh): root never runs scripts from a checkout the deploy user can write.
CFG_RESTIC_BACKUP_CMD="/usr/local/lib/platform-backup/backup.sh run"
# Seconds the deploy waits for a running scheduled backup to release its lock (backup.sh LOCK_WAIT).
CFG_BACKUP_LOCK_WAIT=600
CFG_ALLOW_NO_BACKUP=0
CFG_SMOKE_EDGE_NETWORK=platform_edge
CFG_SMOKE_EDGE_IP=172.30.0.250
CFG_SMOKE_GATEWAY_URL=http://172.30.0.20:8080
CFG_SMOKE_GATEWAY_PATHS=/healthz
CFG_SMOKE_EXEC_CHECKS="shop:5000:/readyz web:5000:/readyz waf-panel:8000:/healthz infra-admin:8000:/healthz infra-status:8000:/healthz"
CFG_SMOKE_RETRIES=5
CFG_REQUIRE_REAL_DOMAIN=0
CFG_PLACEHOLDER_HOST=shop.example.com

readonly PD_CONF_KEYS=(COMPOSE_FILES COMPOSE_PROJECT PLATFORM_ENV_FILE RELEASES_DIR LOCK_FILE
    IMAGE_PREFIX REGISTRY REGISTRY_USER REGISTRY_TOKEN_FILE REGISTRY_LOGIN HUB_LOCAL_NAME WAF_LOCAL_NAME
    PANEL_LOCAL_NAME DATA_SERVICES MIGRATE_SERVICES APP_SERVICES HEALTH_TIMEOUT MIGRATE_TIMEOUT MIN_UPTIME
    POLL_INTERVAL MIN_FREE_MB DOCKER_ROOT REQUIRE_WG WG_IF BACKUP_DRIVER BACKUP_TARGETS BACKUP_KEEP
    BACKUP_REPO_DIR RESTIC_BACKUP_CMD BACKUP_LOCK_WAIT ALLOW_NO_BACKUP SMOKE_EDGE_NETWORK SMOKE_EDGE_IP SMOKE_GATEWAY_URL
    SMOKE_GATEWAY_PATHS SMOKE_EXEC_CHECKS SMOKE_RETRIES REQUIRE_REAL_DOMAIN PLACEHOLDER_HOST)

# File must be root-owned and not writable by group/other when we run as root: the config names
# commands (backup) that run as root.
pd_check_root_file() {
    local file=$1 what=$2 owner mode
    [[ -f $file ]] || pd_die "$PD_EXIT_PREFLIGHT" "$what missing: $file"
    if [[ $EUID -eq 0 ]]; then
        owner=$(stat -c %u -- "$file")
        mode=$(stat -c %a -- "$file")
        [[ $owner == 0 ]] || pd_die "$PD_EXIT_PREFLIGHT" "$what $file must be owned by root"
        (( (8#$mode & 8#022) == 0 )) || pd_die "$PD_EXIT_PREFLIGHT" "$what $file must not be group/world writable (mode $mode)"
    fi
}

pd_load_config() {
    local file=$1 line key val n=0
    # Under sudo the environment is reset, so PLATFORM_DEPLOY_CONF cannot come from the deploy user;
    # refuse it anyway if it shows up there.
    if [[ -n ${SUDO_USER:-} && -n ${PLATFORM_DEPLOY_CONF:-} ]]; then
        pd_die "$PD_EXIT_USAGE" "PLATFORM_DEPLOY_CONF is not accepted under sudo"
    fi
    pd_check_root_file "$file" "deploy config"
    while IFS= read -r line || [[ -n $line ]]; do
        n=$((n + 1))
        [[ $line =~ ^[[:space:]]*(#.*)?$ ]] && continue
        [[ $line =~ ^([A-Z][A-Z0-9_]*)=(.*)$ ]] || pd_die "$PD_EXIT_USAGE" "$file line $n: expected KEY=VALUE"
        key=${BASH_REMATCH[1]}
        val=${BASH_REMATCH[2]}
        if [[ $val =~ ^\"(.*)\"$ ]]; then val=${BASH_REMATCH[1]}; fi
        pd_in_list "$key" "${PD_CONF_KEYS[@]}" || pd_die "$PD_EXIT_USAGE" "$file line $n: unknown key $key"
        printf -v "CFG_$key" '%s' "$val"
    done < "$file"
    pd_validate_config
}

pd_validate_config() {
    local v
    [[ $CFG_COMPOSE_PROJECT =~ ^[a-z0-9][a-z0-9_-]{0,62}$ ]] || pd_die "$PD_EXIT_USAGE" "COMPOSE_PROJECT invalid"
    [[ -n $CFG_IMAGE_PREFIX ]] || pd_die "$PD_EXIT_USAGE" "IMAGE_PREFIX must be set (e.g. ghcr.io/<owner>/)"
    [[ $CFG_IMAGE_PREFIX =~ ^[a-z0-9.:-]+(/[a-z0-9._-]+)*/$ ]] || pd_die "$PD_EXIT_USAGE" "IMAGE_PREFIX must be lowercase and end with /"
    for v in HEALTH_TIMEOUT MIGRATE_TIMEOUT MIN_UPTIME POLL_INTERVAL MIN_FREE_MB BACKUP_KEEP BACKUP_LOCK_WAIT SMOKE_RETRIES; do
        local ref="CFG_$v"
        [[ ${!ref} =~ ^[0-9]{1,7}$ ]] || pd_die "$PD_EXIT_USAGE" "$v must be a non-negative integer"
    done
    for v in REGISTRY_LOGIN REQUIRE_WG ALLOW_NO_BACKUP REQUIRE_REAL_DOMAIN; do
        local ref="CFG_$v"
        [[ ${!ref} == 0 || ${!ref} == 1 ]] || pd_die "$PD_EXIT_USAGE" "$v must be 0 or 1"
    done
    for v in $CFG_DATA_SERVICES $CFG_MIGRATE_SERVICES $CFG_APP_SERVICES; do
        [[ $v =~ $PD_SERVICE_RE ]] || pd_die "$PD_EXIT_USAGE" "invalid service name in config: $v"
    done
    for v in $CFG_BACKUP_DRIVER; do
        pd_in_list "$v" scripts restic none || pd_die "$PD_EXIT_USAGE" "BACKUP_DRIVER: unknown driver $v"
    done
    [[ -n $CFG_COMPOSE_FILES ]] || pd_die "$PD_EXIT_USAGE" "COMPOSE_FILES empty"
}

# ---------------------------------------------------------------- lock
pd_lock() {
    local dir
    dir=$(dirname -- "$CFG_LOCK_FILE")
    [[ -d $dir ]] || mkdir -p -- "$dir"
    exec 9>>"$CFG_LOCK_FILE"
    if ! flock -n 9; then
        pd_die "$PD_EXIT_LOCKED" "another deploy or rollback is running (lock $CFG_LOCK_FILE)"
    fi
}

# ---------------------------------------------------------------- release manifest
# Manifest v1 (data only, KEY=VALUE, generated by release.yml through infra/deploy/manifest.sh):
#   MANIFEST_VERSION=1, RELEASE_TAG, GIT_COMMIT, SOURCE_REPOSITORY, CREATED_AT, [BUILD_RUN_URL],
#   HUB_IMAGE, WAF_IMAGE, PANEL_IMAGE  (each <prefix><repo>@sha256:<64 hex>)
# pd_manifest_validate FILE [PREFIX] [TAG] -> sets M_<KEY> variables; returns 1 with a message.
readonly PD_MANIFEST_KEYS=(MANIFEST_VERSION RELEASE_TAG GIT_COMMIT SOURCE_REPOSITORY CREATED_AT BUILD_RUN_URL
    HUB_IMAGE WAF_IMAGE PANEL_IMAGE)
pd_manifest_validate() {
    local file=$1 prefix=${2:-} want_tag=${3:-} line key val n=0 size seen=" " k repo ref digest
    [[ -f $file ]] || { pd_log "manifest: file missing"; return 1; }
    size=$(stat -c %s -- "$file")
    (( size > 0 && size <= 4096 )) || { pd_log "manifest: size $size out of range (1..4096)"; return 1; }
    for k in "${PD_MANIFEST_KEYS[@]}"; do printf -v "M_$k" '%s' ""; done
    while IFS= read -r line || [[ -n $line ]]; do
        n=$((n + 1))
        [[ $line =~ ^(#.*)?$ ]] && continue
        [[ $line =~ ^([A-Z_]+)=([[:graph:]]+)$ ]] || { pd_log "manifest line $n: expected KEY=VALUE without spaces"; return 1; }
        key=${BASH_REMATCH[1]}
        val=${BASH_REMATCH[2]}
        pd_in_list "$key" "${PD_MANIFEST_KEYS[@]}" || { pd_log "manifest line $n: unknown key $key"; return 1; }
        [[ $seen != *" $key "* ]] || { pd_log "manifest line $n: duplicate key $key"; return 1; }
        seen+="$key "
        printf -v "M_$key" '%s' "$val"
    done < "$file"
    [[ $M_MANIFEST_VERSION == 1 ]] || { pd_log "manifest: MANIFEST_VERSION must be 1"; return 1; }
    [[ $M_RELEASE_TAG =~ $PD_TAG_RE ]] || { pd_log "manifest: RELEASE_TAG invalid"; return 1; }
    if [[ -n $want_tag && $M_RELEASE_TAG != "$want_tag" ]]; then
        pd_log "manifest: RELEASE_TAG $M_RELEASE_TAG does not match the requested tag $want_tag"
        return 1
    fi
    [[ $M_GIT_COMMIT =~ ^[0-9a-f]{40}$ ]] || { pd_log "manifest: GIT_COMMIT must be 40 hex"; return 1; }
    [[ $M_SOURCE_REPOSITORY =~ ^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$ ]] || { pd_log "manifest: SOURCE_REPOSITORY invalid"; return 1; }
    [[ $M_CREATED_AT =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] || { pd_log "manifest: CREATED_AT must be UTC ISO-8601"; return 1; }
    if [[ -n $M_BUILD_RUN_URL && ! $M_BUILD_RUN_URL =~ ^https://[A-Za-z0-9.-]+/[A-Za-z0-9_./-]+$ ]]; then
        pd_log "manifest: BUILD_RUN_URL invalid"
        return 1
    fi
    for k in "${PD_IMAGE_KEYS[@]}"; do
        ref="M_$k"
        val=${!ref}
        repo=$(pd_image_repo "$k")
        [[ -n $val ]] || { pd_log "manifest: $k missing"; return 1; }
        [[ $val == *"/$repo@sha256:"* ]] || { pd_log "manifest: $k must be <prefix>$repo@sha256:<digest>"; return 1; }
        digest=${val##*@}
        [[ $digest =~ $PD_DIGEST_RE ]] || { pd_log "manifest: $k digest invalid"; return 1; }
        if [[ -n $prefix && $val != "$prefix$repo@$digest" ]]; then
            pd_log "manifest: $k is not under the allowed image prefix $prefix"
            return 1
        fi
        [[ ${val%@*} =~ ^[a-z0-9.:-]+(/[a-z0-9._-]+)+$ ]] || { pd_log "manifest: $k repository invalid"; return 1; }
    done
    return 0
}

# Compose interpolation file for one release (written next to the stored manifest). Both forms are
# set so the current compose.yml (local name + tag, pull_policy never) and the digest form
# (image: ${HUB_IMAGE}) work; deploy.sh tags the pulled digest with the local name.
pd_write_compose_env() {
    local out=$1 tag=$2
    {
        echo "# generated by infra/deploy for release $tag - do not edit"
        echo "HUB_TAG=$tag"
        echo "WAF_TAG=$tag"
        echo "PANEL_TAG=$tag"
        echo "HUB_IMAGE=$M_HUB_IMAGE"
        echo "WAF_IMAGE=$M_WAF_IMAGE"
        echo "PANEL_IMAGE=$M_PANEL_IMAGE"
        echo "RELEASE_TAG=$tag"
    } > "$out"
}

pd_local_name() {
    case $1 in
        HUB_IMAGE) echo "$CFG_HUB_LOCAL_NAME" ;;
        WAF_IMAGE) echo "$CFG_WAF_LOCAL_NAME" ;;
        PANEL_IMAGE) echo "$CFG_PANEL_LOCAL_NAME" ;;
    esac
}

# ---------------------------------------------------------------- compose wrapper
# PD_RELEASE_ENV = compose.env of the release being activated.
PD_RELEASE_ENV=
pd_compose() {
    local args=(--progress plain -p "$CFG_COMPOSE_PROJECT") f
    for f in $CFG_COMPOSE_FILES; do args+=(-f "$f"); done
    [[ -f $CFG_PLATFORM_ENV_FILE ]] && args+=(--env-file "$CFG_PLATFORM_ENV_FILE")
    [[ -n $PD_RELEASE_ENV ]] && args+=(--env-file "$PD_RELEASE_ENV")
    docker compose "${args[@]}" "$@"
}

pd_all_services() { pd_compose config --services 2>/dev/null; }

# App services = every service except data and one-shot migration services (or APP_SERVICES).
pd_app_services() {
    local s
    if [[ -n $CFG_APP_SERVICES ]]; then
        # shellcheck disable=SC2086  # space-separated list from the config
        printf '%s\n' $CFG_APP_SERVICES
        return
    fi
    while IFS= read -r s; do
        # shellcheck disable=SC2086  # space-separated lists from the config
        pd_in_list "$s" $CFG_DATA_SERVICES $CFG_MIGRATE_SERVICES && continue
        printf '%s\n' "$s"
    done < <(pd_all_services)
}

# Value of a non-secret key from the platform env file (e.g. PUBLIC_HOST); never sourced.
pd_platform_env_get() {
    local key=$1 line
    [[ -f $CFG_PLATFORM_ENV_FILE ]] || return 0
    while IFS= read -r line || [[ -n $line ]]; do
        if [[ $line =~ ^${key}=\"?([^\"]*)\"?$ ]]; then
            printf '%s' "${BASH_REMATCH[1]}"
            return 0
        fi
    done < "$CFG_PLATFORM_ENV_FILE"
}

# ---------------------------------------------------------------- release state
pd_current() { [[ -f $CFG_RELEASES_DIR/current ]] && head -n1 -- "$CFG_RELEASES_DIR/current" || true; }
pd_previous() { [[ -f $CFG_RELEASES_DIR/previous ]] && head -n1 -- "$CFG_RELEASES_DIR/previous" || true; }

pd_write_atomic() { # file content
    local file=$1 tmp
    tmp=$(mktemp "$file.XXXXXX")
    printf '%s\n' "$2" > "$tmp"
    chmod 0600 "$tmp"
    mv -f -- "$tmp" "$file"
}

pd_history() { # action tag result detail
    local line
    line=$(printf '%s\t%s\t%s\t%s\t%s' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "$2" "$3" "${4:-}")
    if [[ $DRY_RUN == 1 ]]; then
        pd_log "[dry-run] history: $line"
        return 0
    fi
    printf '%s\n' "$line" >> "$CFG_RELEASES_DIR/history.log"
}

# Promote: previous <- old current (if different), current <- tag.
pd_set_current() {
    local tag=$1 old
    old=$(pd_current)
    if [[ $DRY_RUN == 1 ]]; then
        pd_log "[dry-run] current <- $tag (previous <- ${old:-none})"
        return 0
    fi
    if [[ -n $old && $old != "$tag" ]]; then pd_write_atomic "$CFG_RELEASES_DIR/previous" "$old"; fi
    pd_write_atomic "$CFG_RELEASES_DIR/current" "$tag"
}

pd_release_dir() { printf '%s/%s' "$CFG_RELEASES_DIR" "$1"; }

# Load a stored release (manifest re-validated every time: the files are root-only but cheap to check).
pd_load_release() {
    local tag=$1 dir
    dir=$(pd_release_dir "$tag")
    [[ -f $dir/manifest.env && -f $dir/compose.env ]] || return 1
    pd_manifest_validate "$dir/manifest.env" "$CFG_IMAGE_PREFIX" "$tag" || return 1
    PD_RELEASE_ENV=$dir/compose.env
}

# ---------------------------------------------------------------- images
# Make sure the three digests of the loaded manifest (M_*) exist locally; log in and pull only what
# is missing. The registry credential lives in a temporary DOCKER_CONFIG that is removed afterwards.
pd_ensure_images() {
    local tag=$1 k ref need=() cfg rc=0 i
    for k in "${PD_IMAGE_KEYS[@]}"; do
        ref="M_$k"
        if ! docker image inspect "${!ref}" >/dev/null 2>&1; then need+=("${!ref}"); fi
    done
    if (( ${#need[@]} > 0 )); then
        if [[ $DRY_RUN == 1 ]]; then
            for ref in "${need[@]}"; do pd_log "[dry-run] would pull $ref"; done
        else
            cfg=$(mktemp -d /tmp/platform-deploy-docker.XXXXXX)
            chmod 0700 "$cfg"
            if [[ $CFG_REGISTRY_LOGIN == 1 ]]; then
                if ! DOCKER_CONFIG=$cfg docker login "$CFG_REGISTRY" --username "$CFG_REGISTRY_USER" \
                        --password-stdin < "$CFG_REGISTRY_TOKEN_FILE" >/dev/null 2>&1; then
                    rm -rf -- "$cfg"
                    pd_log "registry login to $CFG_REGISTRY failed (token file by name: $CFG_REGISTRY_TOKEN_FILE)"
                    return 1
                fi
            fi
            for ref in "${need[@]}"; do
                pd_log "pulling $ref"
                for i in 1 2 3; do
                    if DOCKER_CONFIG=$cfg docker pull --quiet "$ref" >/dev/null; then break; fi
                    if (( i == 3 )); then rc=1; pd_log "pull failed: $ref"; fi
                    sleep $((i * 5))
                done
                (( rc == 0 )) || break
            done
            if [[ $CFG_REGISTRY_LOGIN == 1 ]]; then
                DOCKER_CONFIG=$cfg docker logout "$CFG_REGISTRY" >/dev/null 2>&1 || true
            fi
            rm -rf -- "$cfg"
            (( rc == 0 )) || return 1
        fi
    fi
    # Local names (current compose.yml: <name>:<tag>, pull_policy never) point at the digests.
    for k in "${PD_IMAGE_KEYS[@]}"; do
        ref="M_$k"
        pd_run docker tag "${!ref}" "$(pd_local_name "$k"):$tag"
    done
}

# Image ids of the loaded release, one "KEY=id" per line (dry-run: digest refs instead).
pd_release_image_ids() {
    local k ref
    for k in "${PD_IMAGE_KEYS[@]}"; do
        ref="M_$k"
        printf '%s=%s\n' "$k" "$(docker image inspect -f '{{.Id}}' "${!ref}" 2>/dev/null || echo missing)"
    done
}

# Every running/exited container of the project whose configured image is one of the release
# images (by repository name) must run exactly the release's image id. With "skip-migrate" (used by
# rollbacks, which never re-run migrations) the one-shot MIGRATE_SERVICES containers are ignored: they
# legitimately keep the image of the release that last migrated.
pd_verify_images() {
    local mode=${1:-all} ids svc img repo want got cid key bad=0 checked=0
    ids=$(pd_release_image_ids)
    while IFS=$'\t' read -r svc img; do
        [[ -n $svc ]] || continue
        # shellcheck disable=SC2086  # space-separated list from the config
        if [[ $mode == skip-migrate ]] && pd_in_list "$svc" $CFG_MIGRATE_SERVICES; then continue; fi
        repo=${img%%@*}
        repo=${repo%:*}
        repo=${repo##*/}
        key=
        case $repo in
            "$(pd_image_repo HUB_IMAGE)" | "$CFG_HUB_LOCAL_NAME") key=HUB_IMAGE ;;
            "$(pd_image_repo WAF_IMAGE)" | "$CFG_WAF_LOCAL_NAME") key=WAF_IMAGE ;;
            "$(pd_image_repo PANEL_IMAGE)" | "$CFG_PANEL_LOCAL_NAME") key=PANEL_IMAGE ;;
        esac
        [[ -n $key ]] || continue
        want=$(printf '%s\n' "$ids" | sed -n "s/^$key=//p")
        for cid in $(pd_compose ps -a -q "$svc" 2>/dev/null); do
            got=$(docker inspect -f '{{.Image}}' "$cid")
            checked=$((checked + 1))
            if [[ $got != "$want" ]]; then
                pd_log "image check: $svc runs ${got:0:19} but release expects ${want:0:19}"
                bad=1
            fi
        done
    done < <(pd_compose config --no-env-resolution --format json 2>/dev/null \
                | jq -r '.services | to_entries[] | "\(.key)\t\(.value.image // "")"')
    (( bad == 0 )) || return 1
    pd_log "image check: $checked container(s) run the release digests"
}

# ---------------------------------------------------------------- health gate
# One service -> "ok", "wait:<why>" or "fail:<why>". Services in MIGRATE_SERVICES are one-shot jobs
# (ready = exited 0); every other service is long-running (ready = running and healthy, or running
# for MIN_UPTIME seconds when it has no healthcheck), whatever its restart policy.
pd_service_state() {
    local svc=$1 cid line status health code started now age ok=1 why="" _policy
    local cids
    cids=$(pd_compose ps -a -q "$svc" 2>/dev/null || true)
    if [[ -z $cids ]]; then echo "wait:no container"; return; fi
    now=$(date +%s)
    for cid in $cids; do
        line=$(docker inspect -f '{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}|{{.HostConfig.RestartPolicy.Name}}|{{.State.ExitCode}}|{{.State.StartedAt}}' "$cid" 2>/dev/null) \
            || { echo "wait:inspect"; return; }
        IFS='|' read -r status health _policy code started <<< "$line"
        # shellcheck disable=SC2086  # space-separated list from the config
        if pd_in_list "$svc" $CFG_MIGRATE_SERVICES; then
            # declared one-shot job (migrate, panels-migrate): completion is the signal
            case $status in
                exited) if [[ $code == 0 ]]; then continue; else echo "fail:exited with code $code"; return; fi ;;
                *) ok=0; why="one-shot $status" ;;
            esac
            continue
        fi
        case $status in
            running) ;;
            *) ok=0; why=$status; continue ;;
        esac
        case $health in
            healthy) ;;
            unhealthy) echo "fail:unhealthy"; return ;;
            starting) ok=0; why="health starting" ;;
            none)
                age=$(( now - $(date -d "$started" +%s 2>/dev/null || echo "$now") ))
                if (( age < CFG_MIN_UPTIME )); then ok=0; why="up ${age}s < ${CFG_MIN_UPTIME}s"; fi
                ;;
        esac
    done
    if (( ok == 1 )); then echo ok; else echo "wait:$why"; fi
}

pd_wait_services() { # timeout service...
    local timeout=$1 deadline svc st
    shift
    local pending=("$@") still
    if [[ $DRY_RUN == 1 ]]; then
        pd_log "[dry-run] would wait up to ${timeout}s for: ${pending[*]}"
        return 0
    fi
    deadline=$((SECONDS + timeout))
    while (( ${#pending[@]} > 0 )); do
        still=()
        for svc in "${pending[@]}"; do
            st=$(pd_service_state "$svc")
            case $st in
                ok) pd_log "  $svc: ready" ;;
                fail:*) pd_log "  $svc: FAILED (${st#fail:})"; return 1 ;;
                *) still+=("$svc") ;;
            esac
        done
        (( ${#still[@]} == 0 )) && return 0
        if (( SECONDS >= deadline )); then
            for svc in "${still[@]}"; do pd_log "  $svc: TIMEOUT ($(pd_service_state "$svc"))"; done
            return 1
        fi
        pending=("${still[@]}")
        sleep "$CFG_POLL_INTERVAL"
    done
}

# ---------------------------------------------------------------- smoke checks
# 1. Through the public gateway, from a throw-away container on the edge network (same path as
#    cloudflared, Host = PUBLIC_HOST). Note: the request carries no CF-Connecting-IP, so the gateway
#    logs one `ip_untrusted` line per request (expected; INFRA_V2 4 step 2).
# 2. Inside app containers on loopback (/readyz, panels /healthz) with the image's own python.
pd_smoke() {
    local host path svc port url n ok wafref
    host=$(pd_platform_env_get PUBLIC_HOST)
    [[ -n $host ]] || { pd_log "smoke: PUBLIC_HOST not set in $CFG_PLATFORM_ENV_FILE"; return 1; }
    wafref=$M_WAF_IMAGE
    if [[ $DRY_RUN == 1 ]]; then
        pd_log "[dry-run] would smoke-test ${CFG_SMOKE_GATEWAY_URL}{${CFG_SMOKE_GATEWAY_PATHS// /,}} (Host: $host) from $CFG_SMOKE_EDGE_NETWORK and: $CFG_SMOKE_EXEC_CHECKS"
        return 0
    fi
    for path in $CFG_SMOKE_GATEWAY_PATHS; do
        [[ $path =~ ^/[A-Za-z0-9/_.-]*$ ]] || { pd_log "smoke: invalid path $path"; return 1; }
        url="${CFG_SMOKE_GATEWAY_URL}${path}"
        ok=0
        for ((n = 1; n <= CFG_SMOKE_RETRIES; n++)); do
            if pd_run docker run --rm --log-driver none --network "$CFG_SMOKE_EDGE_NETWORK" \
                    ${CFG_SMOKE_EDGE_IP:+--ip "$CFG_SMOKE_EDGE_IP"} \
                    --read-only --cap-drop ALL --security-opt no-new-privileges --user 65534:65534 \
                    --pids-limit 32 --memory 64m --label platform.role=deploy-smoke \
                    --entrypoint wget "$wafref" -q -T 5 -O /dev/null --header "Host: $host" "$url" >/dev/null 2>&1; then
                ok=1
                break
            fi
            sleep 2
        done
        if (( ok == 1 )); then pd_log "  smoke gateway $path (Host: $host): 2xx"; else pd_log "  smoke gateway $path (Host: $host): FAILED"; return 1; fi
    done
    for svc in $CFG_SMOKE_EXEC_CHECKS; do
        IFS=: read -r svc port path <<< "$svc"
        [[ $svc =~ $PD_SERVICE_RE && $port =~ ^[0-9]{1,5}$ && $path =~ ^/[A-Za-z0-9/_.-]*$ ]] \
            || { pd_log "smoke: invalid SMOKE_EXEC_CHECKS entry"; return 1; }
        # skip services that are not part of this compose project (e.g. not yet rolled out)
        # shellcheck disable=SC2046  # service names match PD_SERVICE_RE (no spaces or globs)
        pd_in_list "$svc" $(pd_all_services) || { pd_log "  smoke $svc: not in compose project, skipped"; continue; }
        ok=0
        for ((n = 1; n <= CFG_SMOKE_RETRIES; n++)); do
            if pd_run pd_compose exec -T "$svc" python -c \
                "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:${port}${path}', timeout=5).status == 200 else 1)" \
                >/dev/null 2>&1; then
                ok=1
                break
            fi
            sleep 2
        done
        if (( ok == 1 )); then pd_log "  smoke $svc $path: 200"; else pd_log "  smoke $svc $path: FAILED"; return 1; fi
    done
}

# ---------------------------------------------------------------- backups (pluggable)
# scripts: scripts/backup.sh per TARGET:container (pg_dump -Fc into <BACKUP_REPO_DIR>/backups).
# restic:  RESTIC_BACKUP_CMD (infra/backup/backup.sh when it exists), split on spaces, never eval'ed.
# none:    only with ALLOW_NO_BACKUP=1 (local tests); refused otherwise.
pd_backup() { # first_deploy(0|1) tag
    local first=$1 tag=$2 drv t name ctr running cmd
    for drv in $CFG_BACKUP_DRIVER; do
        case $drv in
            scripts)
                [[ -f $CFG_BACKUP_REPO_DIR/scripts/backup.sh ]] || { pd_log "backup: $CFG_BACKUP_REPO_DIR/scripts/backup.sh missing"; return 1; }
                for t in $CFG_BACKUP_TARGETS; do
                    name=${t%%:*}
                    ctr=${t#*:}
                    [[ $name =~ ^[a-z]+$ && $ctr =~ ^[A-Za-z0-9][A-Za-z0-9_.-]+$ ]] || { pd_log "backup: invalid BACKUP_TARGETS entry"; return 1; }
                    running=$(docker inspect -f '{{.State.Running}}' "$ctr" 2>/dev/null || echo absent)
                    if [[ $running != true ]]; then
                        if [[ $first == 1 ]]; then
                            pd_log "backup: $name ($ctr) not running - first deploy, nothing to back up"
                            continue
                        fi
                        pd_log "backup: database container $ctr is not running"
                        return 1
                    fi
                    pd_log "backup: $name from $ctr"
                    pd_run env TARGET="$name" DB_CONTAINER="$ctr" KEEP="$CFG_BACKUP_KEEP" \
                        bash "$CFG_BACKUP_REPO_DIR/scripts/backup.sh" >&2 || { pd_log "backup: $name FAILED"; return 1; }
                done
                ;;
            restic)
                read -r -a cmd <<< "$CFG_RESTIC_BACKUP_CMD"
                [[ -x ${cmd[0]} ]] || { pd_log "backup: restic command ${cmd[0]} missing or not executable"; return 1; }
                pd_log "backup: restic (${cmd[0]})"
                pd_run env PLATFORM_DEPLOY_TAG="$tag" LOCK_WAIT="$CFG_BACKUP_LOCK_WAIT" "${cmd[@]}" >&2 || { pd_log "backup: restic FAILED"; return 1; }
                ;;
            none)
                [[ $CFG_ALLOW_NO_BACKUP == 1 ]] || { pd_log "backup: driver none needs ALLOW_NO_BACKUP=1"; return 1; }
                pd_log "backup: WARNING driver none - no backup taken (test configuration)"
                ;;
        esac
    done
}

# ---------------------------------------------------------------- preflight
# Checks that change nothing. Fails with PD_EXIT_PREFLIGHT.
pd_preflight() { # first_deploy(0|1)
    local first=$1 f free_mb ver host name file fails=0 cur
    for f in docker jq flock timeout stat; do
        command -v "$f" >/dev/null 2>&1 || { pd_log "preflight: $f not installed"; fails=1; }
    done
    (( fails == 0 )) || return 1
    docker info >/dev/null 2>&1 || { pd_log "preflight: Docker daemon not reachable"; return 1; }
    ver=$(docker compose version --short 2>/dev/null || echo 0)
    if ! [[ ${ver%%.*} =~ ^[0-9]+$ ]] || (( ${ver%%.*} < 2 )); then
        pd_log "preflight: docker compose v2+ required (got $ver)"
        return 1
    fi
    pd_log "preflight: docker compose $ver"
    for f in $CFG_COMPOSE_FILES; do [[ -f $f ]] || { pd_log "preflight: compose file missing: $f"; fails=1; }; done
    # disk space
    for f in "$CFG_DOCKER_ROOT" "$CFG_RELEASES_DIR"; do
        [[ -d $f ]] || continue
        free_mb=$(df -Pm -- "$f" | awk 'NR==2 {print $4}')
        if (( free_mb < CFG_MIN_FREE_MB )); then
            pd_log "preflight: only ${free_mb} MB free on $f (< ${CFG_MIN_FREE_MB})"
            fails=1
        else
            pd_log "preflight: ${free_mb} MB free on $f"
        fi
    done
    # compose config valid with this release (output suppressed: it may contain env_file values)
    if pd_compose config --quiet >/dev/null 2>&1; then
        pd_log "preflight: compose config valid"
    else
        pd_log "preflight: compose config INVALID (run: docker compose ... config --quiet)"
        fails=1
    fi
    # secret files: names only (exists, regular file, non-empty); values never read
    while IFS=$'\t' read -r name file; do
        [[ -n $name ]] || continue
        if [[ -z $file ]]; then pd_log "preflight: secret $name is not a file secret"; continue; fi
        if [[ -f $file && -s $file ]]; then :; else pd_log "preflight: secret $name missing or empty"; fails=1; fi
    done < <(pd_compose config --no-env-resolution --format json 2>/dev/null \
                | jq -r '(.secrets // {}) | to_entries[] | "\(.key)\t\(.value.file // "")"')
    pd_log "preflight: secret files checked by name"
    # WireGuard (management plane and this deploy path depend on it)
    if [[ $CFG_REQUIRE_WG == 1 ]]; then
        if [[ -n $(ip link show dev "$CFG_WG_IF" up 2>/dev/null) ]]; then
            pd_log "preflight: $CFG_WG_IF up"
        else
            pd_log "preflight: $CFG_WG_IF is not up"
            fails=1
        fi
    fi
    # registry token by name and mode
    if [[ $CFG_REGISTRY_LOGIN == 1 ]]; then
        if [[ -z $CFG_REGISTRY_USER ]]; then pd_log "preflight: REGISTRY_USER not set"; fails=1; fi
        if [[ -f $CFG_REGISTRY_TOKEN_FILE && -s $CFG_REGISTRY_TOKEN_FILE ]]; then
            if [[ $EUID -eq 0 ]] && [[ $(stat -c '%u %a' -- "$CFG_REGISTRY_TOKEN_FILE") != "0 600" && $(stat -c '%u %a' -- "$CFG_REGISTRY_TOKEN_FILE") != "0 400" ]]; then
                pd_log "preflight: registry token file must be root-owned 0600/0400"
                fails=1
            fi
        else
            pd_log "preflight: registry token file missing or empty"
            fails=1
        fi
    fi
    # backup driver available (the backup itself runs later, right before the migrations)
    for f in $CFG_BACKUP_DRIVER; do
        case $f in
            scripts) [[ -f $CFG_BACKUP_REPO_DIR/scripts/backup.sh ]] || { pd_log "preflight: scripts/backup.sh missing under $CFG_BACKUP_REPO_DIR"; fails=1; } ;;
            restic) [[ -x ${CFG_RESTIC_BACKUP_CMD%% *} ]] || { pd_log "preflight: restic backup command missing: ${CFG_RESTIC_BACKUP_CMD%% *}"; fails=1; } ;;
            none) [[ $CFG_ALLOW_NO_BACKUP == 1 ]] || { pd_log "preflight: BACKUP_DRIVER none needs ALLOW_NO_BACKUP=1"; fails=1; } ;;
        esac
    done
    pd_log "preflight: backup driver(s): $CFG_BACKUP_DRIVER"
    # domain
    host=$(pd_platform_env_get PUBLIC_HOST)
    if [[ -z $host ]]; then
        pd_log "preflight: PUBLIC_HOST not set in $CFG_PLATFORM_ENV_FILE"
        fails=1
    elif [[ ! $host =~ $PD_HOST_RE ]]; then
        pd_log "preflight: PUBLIC_HOST is not a valid lowercase host name"
        fails=1
    elif [[ $host == "$CFG_PLACEHOLDER_HOST" ]]; then
        if [[ $CFG_REQUIRE_REAL_DOMAIN == 1 ]]; then
            pd_log "preflight: PUBLIC_HOST is still the placeholder $host (REQUIRE_REAL_DOMAIN=1)"
            fails=1
        else
            pd_log "preflight: WARNING PUBLIC_HOST is the placeholder $host (D12)"
        fi
    fi
    # release history
    [[ -d $CFG_RELEASES_DIR ]] || { pd_log "preflight: $CFG_RELEASES_DIR missing (run the bootstrap)"; fails=1; }
    cur=$(pd_current)
    if [[ -z $cur ]]; then
        if [[ $first == 1 ]]; then
            pd_log "preflight: no current release recorded (first deploy)"
        else
            pd_log "preflight: no current release recorded; use --first-deploy for the first release"
            fails=1
        fi
    else
        if pd_load_release_check "$cur"; then
            pd_log "preflight: current release $cur recorded"
        else
            pd_log "preflight: current release $cur has no valid stored manifest (rollback impossible)"
            fails=1
        fi
        [[ $first == 0 ]] || { pd_log "preflight: --first-deploy given but release $cur is recorded"; fails=1; }
    fi
    (( fails == 0 ))
}

# Validate a stored release without changing PD_RELEASE_ENV or M_* of the caller.
pd_load_release_check() {
    local tag=$1 dir
    dir=$(pd_release_dir "$tag")
    [[ -f $dir/manifest.env && -f $dir/compose.env ]] || return 1
    ( pd_manifest_validate "$dir/manifest.env" "$CFG_IMAGE_PREFIX" "$tag" ) >/dev/null 2>&1
}

# ---------------------------------------------------------------- activation (used by rollback)
# Bring the stored release TAG up WITHOUT running migrations (images are forward-compatible by the
# expand/contract rule; the older migrate image would fail on a newer schema revision), wait for
# health, verify digests and smoke-test.
pd_activate_previous() { # tag
    local tag=$1 svcs
    pd_load_release "$tag" || { pd_log "release $tag: no valid stored manifest/compose.env"; return 1; }
    pd_ensure_images "$tag" || return 1
    mapfile -t svcs < <(pd_app_services)
    (( ${#svcs[@]} > 0 )) || { pd_log "no app services found"; return 1; }
    pd_log "activating $tag (no migrations): ${svcs[*]}"
    pd_run pd_compose up -d --no-build --no-deps "${svcs[@]}" >&2 || return 1
    pd_wait_services "$CFG_HEALTH_TIMEOUT" "${svcs[@]}" || return 1
    [[ $DRY_RUN == 1 ]] || pd_verify_images skip-migrate || return 1
    pd_smoke || return 1
}
