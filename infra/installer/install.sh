#!/usr/bin/env bash
# PROPOSED — not deployed. Platform installer (ADR-019 step 1). Binding contract:
# .docs/architecture/PLATFORM_INSTALLER_AND_SITE_BUILDER.md section 1; owner guide: .docs/operations/install.md.
#
# Owner-run, as root, on a clean Debian 13 (trixie) host, from the repository checkout:
#
#   ./install.sh [--dry-run] [--answers FILE] [--mode tunnel|lab] [--yes] [--from PHASE | --only PHASE[,PHASE]]
#
# Two modes (owner decision 2026-12-12, hybrid):
#   tunnel  production under D11: no local image build and no production compose up. The signing key,
#           host config and isolated test run are prepared here; deploy is pending until GitHub Actions
#           Deploy is manually approved.
#   lab     local build (tag local-<git sha>) and local compose up; no tunnel.
#
# Phases (each records `<phase>=done <UTC time>` in /var/lib/platform/install.state; a plain re-run
# resumes with the first phase not done, and always re-runs preflight, test and summary):
#   preflight  root, Debian 13, amd64/arm64, RAM, disk, HTTPS egress, repository checkout, file modes
#   answers    domain, owner e-mail, mode, ... -> /etc/platform/install.answers (0600, no secrets)
#   host       infra/host/bootstrap-debian13.sh --apply (default steps only)
#   secrets    infra/secrets/* (missing ones only), ../.env via scripts/setup_env.py, hub_* copied from .env
#   images     lab: operations-hub, platform-panels, WAF signing key (once), waf-gateway (local-<git sha>)
#              tunnel: WAF signing key (once) + waf/keys/<id>.pub only
#   registry   infra/gateway/apps.json from waf/apps/apps.example.json with PUBLIC_HOST (+ EXTRA_HOSTS)
#   pki        infra/pki/pki.sh steps (passphrases typed by the owner) -> infra/mgmt/tls
#   platform   /etc/platform/platform.env, external hub volumes, /etc/platform/deploy.conf if missing
#   deploy     lab: compose up data -> migrate + panels-migrate (exit 0) -> apps -> gateways; health gate
#              tunnel: records pending-d11; production deploy is available only via the manually approved
#              GitHub Actions Deploy workflow after the isolated test phase passes
#   seed       WAF panel import-config of the registry as a DRAFT (publishing stays an owner step)
#   test       isolated infra/test/run.sh all; in lab mode also read-only live health probes
#   owners     one-time setup codes (hub, WAF panel); infra-admin owner on the TTY
#              (seed and owners are SKIPPED, not failed, while the platform project is not running)
#   summary    URLs, hosts line, CA / device certificate paths, explicit next steps
#
# Options:
#   --dry-run          print every action; change nothing (works without root and without Docker)
#   --answers FILE     answers as KEY=VALUE (see infra/installer/answers.example); never sourced
#   --mode MODE        tunnel (production, Cloudflare tunnel) or lab (no tunnel, loopback management)
#   --yes              non-interactive: no prompts; fail when a required answer or input is missing
#   --from PHASE       run PHASE and every later phase, whatever the state file says
#   --only P[,P]       run exactly these phases (pipeline order)
#   -h, --help         this text
# Environment: PLATFORM_ROOT (prefix for /etc, /var/lib, /var/log; tests), PLATFORM_PKI_DIR (default
# /etc/platform/pki), PLATFORM_HEALTH_TIMEOUT (seconds, default 600), PLATFORM_TMPDIR (optional private
# scratch parent; root defaults to /run).
# Exit: 0 ok, 2 usage/answers, 3 precondition, 4 locked, 5 phase failed (re-run --from it), 6 test FAIL.
set -Eeuo pipefail
set +x          # never trace: the tunnel token passes through a shell variable
umask 022

SELF_DIR=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
REPO=${PLATFORM_REPO:-$(cd "$SELF_DIR/../.." && pwd)}
# shellcheck source=infra/installer/lib.sh
. "$SELF_DIR/lib.sh"
# shellcheck source=infra/installer/checks.sh
. "$SELF_DIR/checks.sh"

YES=0
ANSWERS_ARG=""
SEL_HOW=default
SEL_ARG=""
declare -a INST_TMP=()
HUB_TAG="" WAF_TAG="" PANEL_TAG=""
PHASE_STATUS="done"    # a phase may set pending-d11 (deploy)
PENDING=0

usage() { sed -n '5,49p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

inst_cleanup() {
    local d
    for d in "${INST_TMP[@]}"; do
        [[ -n $d && -d $d ]] || continue
        # Runtime scratch is private; unlink on cleanup. `shred` cannot promise erasure on SSD/COW filesystems.
        rm -rf -- "$d"
    done
    return 0
}
inst_on_err() {
    local rc=$1 line=$2
    trap - ERR
    inst_log "ERROR: phase $CURRENT_PHASE failed (exit $rc, ${BASH_SOURCE[1]##*/} line $line)."
    inst_log "Fix the cause, then re-run: ./install.sh --from $CURRENT_PHASE   (log: $LOG_FILE)"
    exit "$IE_PHASE"
}
inst_tmpdir() { # -> new 0700 temp dir on stdout (removed on exit; /run tmpfs when running as root)
    local d base=${PLATFORM_TMPDIR:-}
    if [[ -z $base ]]; then
        if is_root && [[ -d /run && -w /run ]]; then base=/run; else base=${TMPDIR:-/tmp}; fi
    fi
    d=$(mktemp -d "$base/platform-install.XXXXXX")
    chmod 0700 "$d"
    printf '%s' "$d"
}
can_prompt() { [[ $YES == 0 && -t 0 && -r /dev/tty ]]; }
need_cmd() { command -v "$1" >/dev/null 2>&1 || inst_block "$IE_PRECOND" "$1 not found (the host phase installs it)"; }
is_root() { [[ $EUID -eq 0 ]]; }
path_has_symlink_component() { # absolute or relative path -> true when any existing component is a symlink
    local path=$1 current=/ part
    [[ $path == /* ]] || path="$PWD/$path"
    local -a parts=()
    IFS=/ read -r -a parts <<< "${path#/}"
    for part in "${parts[@]}"; do
        [[ -n $part && $part != . ]] || continue
        current=${current%/}/$part
        [[ -L $current ]] && return 0
    done
    return 1
}

mkdir_owned() { # mode dir  (root:root when running as root)
    local owner
    path_has_symlink_component "$2" && inst_die "$IE_PRECOND" "refusing symlink in directory path: $2"
    if [[ -e $2 ]]; then
        [[ -d $2 ]] || inst_die "$IE_PRECOND" "expected a directory: $2"
        if is_root; then
            owner=$(stat -c %u -- "$2")
            [[ $owner == 0 ]] || inst_die "$IE_PRECOND" "directory is not owned by root: $2"
        fi
        inst_run chmod "$1" "$2"
    elif is_root; then
        inst_run install -d -m "$1" -o root -g root "$2"
    else
        inst_run install -d -m "$1" "$2"
    fi
}

# ════════════════════════════════════════════════════════════════════════════ preflight
phase_preflight() {
    local id="" codename="" line arch mem_kb avail_kb path f
    if ! is_root; then inst_block "$IE_PRECOND" "must run as root (sudo ./install.sh)"; fi
    if [[ -r $OS_RELEASE ]]; then
        while IFS= read -r line; do
            [[ $line =~ ^ID=\"?([a-z]+)\"?$ ]] && id=${BASH_REMATCH[1]}
            [[ $line =~ ^VERSION_CODENAME=\"?([a-z]+)\"?$ ]] && codename=${BASH_REMATCH[1]}
        done < "$OS_RELEASE"
    fi
    if [[ $id == debian && $codename == trixie ]]; then inst_log "OS: Debian 13 (trixie)"
    else inst_block "$IE_PRECOND" "this installer targets Debian 13 (trixie); found ${id:-unknown}/${codename:-unknown}"; fi
    arch=$(uname -m)
    case $arch in
        x86_64 | aarch64) inst_log "architecture: $arch" ;;
        *) inst_block "$IE_PRECOND" "architecture $arch not supported (amd64 or arm64)" ;;
    esac
    mem_kb=$(awk '/^MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)
    # 4 GiB machines report ~3.8 GiB MemTotal (kernel reservations): accept >= 3.5 GiB.
    if (( mem_kb >= 3670016 )); then inst_log "memory: $((mem_kb / 1024)) MiB"
    else inst_block "$IE_PRECOND" "at least 4 GiB RAM needed (MemTotal $((mem_kb / 1024)) MiB)"; fi
    for path in /var/lib/docker "$REPO"; do
        f=$path
        while [[ ! -d $f ]]; do f=$(dirname -- "$f"); done
        avail_kb=$(df -Pk -- "$f" | awk 'NR == 2 {print $4}')
        if (( avail_kb >= 20 * 1024 * 1024 )); then inst_log "free disk at $f: $((avail_kb / 1024 / 1024)) GiB"
        else inst_block "$IE_PRECOND" "at least 20 GiB free needed at $f (have $((avail_kb / 1024 / 1024)) GiB)"; fi
    done
    for f in infra/compose.yml infra/host/bootstrap-debian13.sh infra/pki/pki.sh infra/test/run.sh scripts/setup_env.py \
             waf/apps/apps.example.json waf/docker/Dockerfile panels/Dockerfile Dockerfile .env.example \
             infra/deploy/deploy.conf.example infra/mgmt/nginx.conf; do
        [[ -f $REPO/$f ]] || inst_block "$IE_PRECOND" "repository checkout incomplete: $f missing in $REPO"
    done
    inst_log "repository: $REPO"
    preflight_modes
    if [[ $DRY_RUN == 1 ]]; then preflight_trusted_checkout; fi
    if [[ $DRY_RUN == 1 ]]; then
        inst_plan "would check HTTPS egress to download.docker.com:443 (Docker apt repository)"
    elif command -v curl >/dev/null 2>&1; then
        curl -fsS --proto '=https' --max-time 15 -o /dev/null https://download.docker.com/linux/debian/gpg \
            || inst_die "$IE_PRECOND" "no HTTPS egress to download.docker.com (needed for Docker CE)"
        inst_log "HTTPS egress: ok"
    else
        timeout 10 bash -c '</dev/tcp/download.docker.com/443' 2>/dev/null \
            || inst_die "$IE_PRECOND" "no TCP egress to download.docker.com:443"
        inst_log "HTTPS egress (TCP 443): ok"
    fi
    preflight_old_stack
}

# Containers read the mounted config as other uids and the images COPY files with their modes, so the
# paths below must be world-readable (a umask 007/077 checkout breaks them at runtime; infra/test/run.sh).
preflight_modes() {
    local bad
    bad=$(cd "$REPO" && find panels waf infra/gateway infra/mgmt/nginx.conf infra/socket-proxy infra/waf-db infra/waf-redis \
        -name __pycache__ -prune -o \( -type f ! -perm -o=r -print \) -o \( -type d ! -perm -o=rx -print \) 2>/dev/null | head -5)
    if [[ -n $bad ]]; then
        inst_block "$IE_PRECOND" "files the containers read are not world-readable (umask 007/077 checkout?), e.g. ${bad//$'\n'/, }. Fix (tracked files only): bash infra/test/run.sh fix-perms"
    else
        inst_log "file modes: container-mounted paths are world-readable"
    fi
}

# Host scripts and test image builds run with elevated privileges. Require a clean, root-owned checkout
# so an unprivileged account cannot replace source files during installation. On resume, the public WAF
# signing key generated by the installer is the only permitted untracked file.
preflight_trusted_checkout() {
    local top owner mode rel path dir status git_meta
    if [[ $DRY_RUN == 1 ]]; then
        inst_plan "would require a clean Git checkout owned by root, with no group/world-writable source paths"
        return 0
    fi
    need_cmd git
    top=$(git -C "$REPO" rev-parse --show-toplevel 2>/dev/null) \
        || inst_block "$IE_PRECOND" "installer requires a Git checkout"
    [[ $(readlink -f -- "$top") == $(readlink -f -- "$REPO") ]] \
        || inst_block "$IE_PRECOND" "REPO must be the root of its Git checkout"
    for git_meta in "$REPO" "$REPO/.git"; do
        [[ -e $git_meta ]] || continue
        owner=$(stat -c %u -- "$git_meta")
        mode=$(stat -c %a -- "$git_meta")
        if [[ $owner != 0 ]] || (( (8#$mode & 022) != 0 )); then
            inst_block "$IE_PRECOND" "repository metadata and root must be root-owned and not group/world-writable"
        fi
    done
    local -a status_args=(status --porcelain --untracked-files=all -- .)
    if [[ -n ${ANS[WAF_KEY_ID]:-} ]]; then
        status_args+=(":(exclude)waf/keys/${ANS[WAF_KEY_ID]}.pub")
    fi
    status=$(git -C "$REPO" "${status_args[@]}")
    [[ -z $status ]] || inst_block "$IE_PRECOND" "checkout has local modifications or untracked files; use a clean trusted checkout before running as root"
    while IFS= read -r -d '' rel; do
        path=$REPO/$rel
        [[ ! -L $path && -f $path ]] \
            || inst_block "$IE_PRECOND" "tracked source path is not a regular file: $rel"
        owner=$(stat -c %u -- "$path")
        mode=$(stat -c %a -- "$path")
        if [[ $owner != 0 ]] || (( (8#$mode & 022) != 0 )); then
            inst_block "$IE_PRECOND" "tracked source files must be root-owned and not group/world-writable"
        fi
        dir=$(dirname -- "$path")
        while [[ $dir == "$REPO"/* ]]; do
            owner=$(stat -c %u -- "$dir")
            mode=$(stat -c %a -- "$dir")
            if [[ $owner != 0 ]] || (( (8#$mode & 022) != 0 )); then
                inst_block "$IE_PRECOND" "tracked source directories must be root-owned and not group/world-writable"
            fi
            dir=$(dirname -- "$dir")
        done
    done < <(git -C "$REPO" ls-files -z)
    inst_log "source checkout: clean, root-owned and not group/world-writable"
}

# DATA SAFETY (infra/compose.yml header): never run this stack's db next to another db on the same volume.
preflight_old_stack() {
    local vol=${ANS[HUB_PG_VOLUME]:-5sim-api_postgres_data} line other=""
    if ! command -v docker >/dev/null 2>&1 || ! docker info >/dev/null 2>&1; then
        inst_log "docker not running yet: old-stack check deferred to the deploy phase"
        return 0
    fi
    while IFS= read -r line; do
        [[ -n $line && ${line#*|} != "$INST_PROJECT" ]] && other+=" ${line%%|*}"
    done < <(docker ps --filter "volume=$vol" --format '{{.Names}}|{{.Label "com.docker.compose.project"}}' 2>/dev/null || true)
    if [[ -n $other ]]; then
        inst_block "$IE_PRECOND" "volume $vol is in use by container(s) outside project $INST_PROJECT:$other. Back up (scripts/backup.sh) and stop the old stack first; two PostgreSQL servers on one data directory corrupt it"
    else
        inst_log "hub database volume $vol: not used by another stack"
    fi
}

# ════════════════════════════════════════════════════════════════════════════ answers
ask() { # key prompt -> sets ANS[key] after validation (3 tries)
    local key=$1 prompt=$2 val def try
    def=$(inst_default_answer "$key")
    for try in 1 2 3; do
        read -r -p "$prompt${def:+ [$def]}: " val < /dev/tty || inst_die "$IE_USAGE" "no input"
        val=${val:-$def}
        if [[ -z $val ]] && inst_in_list "$key" EXTRA_HOSTS ADMIN_USER; then ANS[$key]=""; return 0; fi
        if inst_validate "$key" "$val"; then ANS[$key]=$val; return 0; fi
        (( try < 3 )) && printf 'please try again\n' >&2
    done
    inst_die "$IE_USAGE" "$key: no valid answer"
}

phase_answers() {
    local -a missing=()
    mapfile -t missing < <(inst_missing_answers)
    if (( ${#missing[@]} > 0 )); then
        if ! can_prompt; then
            inst_die "$IE_USAGE" "missing answers: ${missing[*]} (give them in --answers FILE, or run interactively without --yes)"
        fi
        printf '\nThe installer asks only for what it cannot generate. Defaults in [brackets].\n' >&2
        [[ -n ${ANS[PUBLIC_HOST]:-} ]] || ask PUBLIC_HOST "Public shop domain (FQDN, e.g. shop.example.com)"
        [[ -v ANS[EXTRA_HOSTS] ]] || ask EXTRA_HOSTS "Extra public hosts, comma-separated (e.g. www. for www.<domain>; empty = none)"
        [[ -n ${ANS[OWNER_EMAIL]:-} ]] || ask OWNER_EMAIL "Owner e-mail (first admin of the panels)"
        [[ -n ${ANS[MODE]:-} ]] || ask MODE "Exposure mode: tunnel (production, Cloudflare) or lab (no tunnel, ssh -L)"
        [[ -v ANS[ADMIN_USER] ]] || ask ADMIN_USER "Your Linux admin login for the printed ssh-harden step (empty = later)"
    fi
    inst_apply_defaults
    inst_validate_answers || inst_die "$IE_USAGE" "answers invalid (see above); nothing stored"
    [[ ${ANS[WAF_MODE]} == monitor ]] || inst_warn "WAF_MODE=${ANS[WAF_MODE]}: new installs should start in monitor (INFRA_V2 9); the owner decides"
    printf '\nAnswers (stored in %s, mode 0600, no secrets):\n' "$ANSWERS_FILE"
    inst_print_answers
    if can_prompt; then
        local ok
        read -r -p "Continue with these answers? [Y/n] " ok < /dev/tty || ok=n
        [[ -z $ok || $ok == [Yy]* ]] || inst_die "$IE_USAGE" "stopped; edit $ANSWERS_FILE or pass --answers FILE"
    fi
    if [[ $DRY_RUN == 1 ]]; then
        inst_plan "would write $ANSWERS_FILE (0600) with the answers above"
        return 0
    fi
    mkdir_owned 0700 "$ETC_DIR"
    (umask 077 && inst_render_answers | inst_write_file "$ANSWERS_FILE" 0600)
    inst_log "answers stored in $ANSWERS_FILE"
}

# ════════════════════════════════════════════════════════════════════════════ host
phase_host() {
    local -a args=(--apply)
    # A clean host runs no container yet: let the bootstrap restart dockerd so userland-proxy:false,
    # ip, log driver and address pools apply (mgmt-gateway needs userland-proxy:false). With running
    # containers it only reloads and the owner restarts in a maintenance window.
    if ! command -v docker >/dev/null 2>&1 || [[ -z $(docker ps -q 2>/dev/null || true) ]]; then
        args+=(--allow-docker-restart)
    else
        inst_warn "containers are running: dockerd is reloaded, not restarted (bootstrap --allow-docker-restart later)"
    fi
    inst_run bash "$REPO/infra/host/bootstrap-debian13.sh" "${args[@]}"
    if [[ $DRY_RUN == 0 ]]; then
        if ! command -v docker >/dev/null 2>&1 || ! docker info >/dev/null 2>&1; then
            inst_die "$IE_PHASE" "Docker is not running after the host bootstrap"
        fi
        docker compose version >/dev/null 2>&1 || inst_die "$IE_PHASE" "docker compose plugin missing after the host bootstrap"
    fi
}

# ════════════════════════════════════════════════════════════════════════════ secrets
secret_new() { # name kind
    if [[ $DRY_RUN == 1 ]]; then
        if [[ -e $SECRETS_DIR/$1 ]]; then inst_plan "keep $1 (exists)"; else inst_plan "would create $1 ($2, 0444, no newline)"; fi
        return 0
    fi
    inst_py secret-new "$SECRETS_DIR" "$1" "$2"
}

tunnel_token() {
    local f=$SECRETS_DIR/tunnel_token tok="" placeholder=0
    if [[ ${ANS[MODE]} == lab ]]; then
        if [[ -e $f ]]; then inst_log "  kept: tunnel_token (lab mode: not used)"; return 0; fi
        if [[ $DRY_RUN == 1 ]]; then inst_plan "would write the lab placeholder into tunnel_token (cloudflared is not started)"; return 0; fi
        printf '%s' "$INST_TUNNEL_PLACEHOLDER" | inst_py secret-new "$SECRETS_DIR" tunnel_token stdin
        return 0
    fi
    if [[ -e $f ]]; then
        if cmp -s -- "$f" <(printf '%s' "$INST_TUNNEL_PLACEHOLDER"); then placeholder=1
        else inst_log "  kept: tunnel_token"; return 0; fi
    fi
    if [[ $DRY_RUN == 1 ]]; then
        if can_prompt; then inst_plan "would ask for the Cloudflare tunnel token (read -rs, hidden) and write it to tunnel_token"
        else inst_block "$IE_USAGE" "tunnel mode needs the Cloudflare tunnel token: run interactively (it is read with read -rs) or create infra/secrets/tunnel_token yourself (0444, no newline)"; fi
        return 0
    fi
    can_prompt || inst_die "$IE_USAGE" "tunnel mode needs the Cloudflare tunnel token: run without --yes on a terminal, or create infra/secrets/tunnel_token yourself (0444, no newline) and re-run --from secrets"
    printf 'Cloudflare tunnel token (Zero Trust > Networks > Tunnels > your tunnel > install command; input hidden): ' >&2
    IFS= read -rs tok < /dev/tty || true
    printf '\n' >&2
    tok=${tok//[[:space:]]/}
    if (( placeholder == 1 )); then
        printf '%s' "$tok" | inst_py secret-replace-placeholder "$SECRETS_DIR" tunnel_token "$INST_TUNNEL_PLACEHOLDER" || { tok=""; inst_die "$IE_USAGE" "tunnel token not stored"; }
    else
        printf '%s' "$tok" | inst_py secret-new "$SECRETS_DIR" tunnel_token stdin || { tok=""; inst_die "$IE_USAGE" "tunnel token not stored"; }
    fi
    tok=""
    unset tok
}

phase_secrets() {
    local n
    need_cmd python3
    mkdir_owned 0700 "$SECRETS_DIR"
    inst_log "file secrets in $SECRETS_DIR (missing ones only; values never shown)"
    for n in "${INST_HEX_SECRETS[@]}"; do secret_new "$n" hex32; done
    for n in "${INST_FERNET_SECRETS[@]}"; do secret_new "$n" fernet; done
    tunnel_token
    inst_log "hub .env (scripts/setup_env.py keeps every existing value)"
    inst_run python3 -I "$REPO/scripts/setup_env.py" --profile production --env-file "$HUB_ENV" --example "$HUB_ENV_EXAMPLE"
    local -a pairs=("POSTGRES_DB=${ANS[POSTGRES_DB]}" "POSTGRES_USER=${ANS[POSTGRES_USER]}"
                    "PUBLIC_BASE_URL=https://${ANS[PUBLIC_HOST]}" "ADMIN_EMAIL=${ANS[OWNER_EMAIL]}" "TRUSTED_PROXIES=1")
    if [[ $DRY_RUN == 1 ]]; then
        inst_plan "would set in .env only where missing or empty: ${pairs[*]} (POSTGRES_DB/POSTGRES_USER must match if set)"
        inst_plan "would copy POSTGRES_PASSWORD -> hub_db_password and REDIS_PASSWORD -> hub_redis_password (create only; stop if a file differs)"
        return 0
    fi
    inst_py env-ensure "$HUB_ENV" "$REPO/scripts" POSTGRES_DB,POSTGRES_USER "${pairs[@]}"
    inst_py hub-secrets "$HUB_ENV" "$REPO/scripts" "$SECRETS_DIR"
    if is_root; then chown root:root -- "$SECRETS_DIR"; fi
}

# ════════════════════════════════════════════════════════════════════════════ images
signing_key() {
    local id=${ANS[WAF_KEY_ID]} key=$SECRETS_DIR/waf_config_signing_key pub=$REPO/waf/keys/${ANS[WAF_KEY_ID]}.pub tmp
    local -a run=(docker run --rm --network none --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges
                  --pull never --user 0:0)
    mkdir_owned 0700 "$SECRETS_DIR"
    [[ ! -L $key ]] || inst_die "$IE_PRECOND" "refusing symlink at $key"
    [[ ! -L $pub ]] || inst_die "$IE_PRECOND" "refusing symlink at $pub"
    if [[ -e $key ]]; then
        if [[ $DRY_RUN == 1 ]]; then inst_plan "signing key exists: would check that waf/keys/$id.pub matches it"; return 0; fi
        tmp=$(inst_tmpdir); INST_TMP+=("$tmp")
        "${run[@]}" -v "$key:/key.pem:ro" -v "$tmp:/out" "platform-panels:$PANEL_TAG" \
            python -m panels.waf_panel.keys public --key /key.pem --out "/out/$id.pub" >/dev/null \
            || inst_die "$IE_PHASE" "could not derive the public key from the existing signing key"
        if [[ -e $pub ]]; then
            cmp -s -- "$tmp/$id.pub" "$pub" || inst_die "$IE_PRECOND" "waf/keys/$id.pub does not belong to infra/secrets/waf_config_signing_key (WAF_KEY_ID changed?). Fix by hand; nothing overwritten"
            inst_log "  signing key: kept ($id; public key matches waf/keys/$id.pub)"
        else
            install -m 0644 -- "$tmp/$id.pub" "$pub"
            inst_log "  signing key: kept; wrote missing waf/keys/$id.pub"
        fi
        return 0
    fi
    [[ -e $pub ]] && inst_block "$IE_PRECOND" "waf/keys/$id.pub exists but infra/secrets/waf_config_signing_key does not: restore the secret or choose a new WAF_KEY_ID (--only answers)"
    if [[ $DRY_RUN == 1 ]]; then
        inst_plan "would generate the Ed25519 signing key $id with python -m panels.waf_panel.keys generate (throw-away container, no network)"
        inst_plan "  private -> infra/secrets/waf_config_signing_key (0444); public -> waf/keys/$id.pub (0644; commit it); the gateway image lists it in keys.list"
        return 0
    fi
    tmp=$(inst_tmpdir); INST_TMP+=("$tmp")
    "${run[@]}" -v "$tmp:/out" "platform-panels:$PANEL_TAG" \
        python -m panels.waf_panel.keys generate --out-dir /out --key-id "$id" >/dev/null \
        || inst_die "$IE_PHASE" "signing key generation failed"
    [[ ! -e $key && ! -L $key ]] || inst_die "$IE_PRECOND" "$key appeared meanwhile; nothing overwritten"
    install -m 0444 -- "$tmp/$id.pem" "$key"
    install -m 0644 -- "$tmp/$id.pub" "$pub"
    inst_cleanup
    INST_TMP=()
    inst_log "  signing key $id: private key in infra/secrets/waf_config_signing_key, public key in waf/keys/$id.pub (commit the .pub)"
}

# Tunnel mode has no local panels image, so the key is made with the host's openssl: an unencrypted
# PKCS#8 PEM Ed25519 key (what panels.waf_panel.keys writes and snapshot.load_private_key reads) and
# the raw 32-byte public key in base64 (snapshot.public_key_line), checked by the SPKI prefix.
pub_from_key() { # private key PEM -> .pub line on stdout
    openssl pkey -in "$1" -pubout -outform DER 2>/dev/null | inst_py spki-to-pub
}
signing_key_openssl() {
    local id=${ANS[WAF_KEY_ID]} key=$SECRETS_DIR/waf_config_signing_key pub=$REPO/waf/keys/${ANS[WAF_KEY_ID]}.pub tmp line
    need_cmd openssl
    mkdir_owned 0700 "$SECRETS_DIR"
    [[ ! -L $key ]] || inst_die "$IE_PRECOND" "refusing symlink at $key"
    [[ ! -L $pub ]] || inst_die "$IE_PRECOND" "refusing symlink at $pub"
    if [[ -e $key ]]; then
        if [[ $DRY_RUN == 1 ]]; then inst_plan "signing key exists: would check that waf/keys/$id.pub matches it (openssl)"; return 0; fi
        line=$(pub_from_key "$key") || inst_die "$IE_PRECOND" "infra/secrets/waf_config_signing_key is not an Ed25519 private key"
        if [[ -e $pub ]]; then
            [[ $(head -n 1 -- "$pub") == "$line" ]] || inst_die "$IE_PRECOND" "waf/keys/$id.pub does not belong to infra/secrets/waf_config_signing_key (WAF_KEY_ID changed?). Fix by hand; nothing overwritten"
            inst_log "  signing key: kept ($id; public key matches waf/keys/$id.pub)"
        else
            printf '%s\n' "$line" | inst_write_file "$pub" 0644
            inst_log "  signing key: kept; wrote missing waf/keys/$id.pub"
        fi
        return 0
    fi
    [[ -e $pub ]] && inst_block "$IE_PRECOND" "waf/keys/$id.pub exists but infra/secrets/waf_config_signing_key does not: restore the secret or choose a new WAF_KEY_ID (--only answers)"
    if [[ $DRY_RUN == 1 ]]; then
        inst_plan "would generate the Ed25519 signing key $id with openssl genpkey (unencrypted PKCS#8 PEM, as panels.waf_panel.keys)"
        inst_plan "  private -> infra/secrets/waf_config_signing_key (0444); public -> waf/keys/$id.pub (0644)"
        return 0
    fi
    tmp=$(inst_tmpdir); INST_TMP+=("$tmp")
    (umask 077 && openssl genpkey -algorithm ed25519 -out "$tmp/key.pem" 2>/dev/null) || inst_die "$IE_PHASE" "openssl genpkey ed25519 failed"
    line=$(pub_from_key "$tmp/key.pem") || inst_die "$IE_PHASE" "could not derive the public key"
    [[ ! -e $key && ! -L $key ]] || inst_die "$IE_PRECOND" "$key appeared meanwhile; nothing overwritten"
    install -m 0444 -- "$tmp/key.pem" "$key"
    printf '%s\n' "$line" | inst_write_file "$pub" 0644
    inst_cleanup
    INST_TMP=()
    inst_log "  signing key $id: private key in infra/secrets/waf_config_signing_key, public key in waf/keys/$id.pub"
}

phase_images() {
    local tag
    if [[ ${ANS[MODE]} == tunnel ]]; then
        inst_log "tunnel mode (D11): no local image build; release.yml builds and publishes the three images"
        signing_key_openssl
        cat <<EOF
The gateway trusts only the public keys baked into its image (waf/keys/*.pub -> keys.list at build time).
Before the first production deploy:
  git add waf/keys/${ANS[WAF_KEY_ID]}.pub && git commit -m "waf: signing key ${ANS[WAF_KEY_ID]}" && git push
  then tag a release (vX.Y.Z) so .github/workflows/release.yml builds waf-gateway with this key.
EOF
        return 0
    fi
    need_cmd docker
    tag=$(inst_compute_tag)
    [[ $tag =~ $INST_TAG_RE ]] || inst_die "$IE_PHASE" "computed image tag invalid"
    HUB_TAG=$tag WAF_TAG=$tag PANEL_TAG=$tag
    if inst_repo_dirty; then inst_warn "the checkout has uncommitted changes; tag $tag names the commit, not the work tree"; fi
    inst_log "image tag: $tag"
    inst_run docker build -f "$REPO/Dockerfile" -t "operations-hub:$tag" "$REPO"
    inst_run docker build -f "$REPO/panels/Dockerfile" -t "platform-panels:$tag" "$REPO"
    signing_key
    # After the key: waf/docker/Dockerfile writes keys.list from waf/keys/*.pub at build time.
    inst_run docker build -f "$REPO/waf/docker/Dockerfile" -t "waf-gateway:$tag" "$REPO"
    if [[ $DRY_RUN == 1 ]]; then inst_plan "would record HUB_TAG/WAF_TAG/PANEL_TAG=$tag in $TAGS_FILE"; return 0; fi
    install -d -m 0755 "$STATE_DIR"
    printf 'HUB_TAG=%s\nWAF_TAG=%s\nPANEL_TAG=%s\n' "$tag" "$tag" "$tag" | inst_write_file "$TAGS_FILE" 0644
}

load_tags() {
    local -A t=()
    if [[ ${ANS[MODE]} == tunnel ]]; then
        # D11: infra/deploy tags the pulled digests as <local name>:<release tag>.
        HUB_TAG=$(inst_current_release) WAF_TAG=$HUB_TAG PANEL_TAG=$HUB_TAG
        return 0
    fi
    if [[ -f $TAGS_FILE ]]; then
        inst_parse_kv "$TAGS_FILE" t HUB_TAG WAF_TAG PANEL_TAG
        HUB_TAG=${t[HUB_TAG]:-} WAF_TAG=${t[WAF_TAG]:-} PANEL_TAG=${t[PANEL_TAG]:-}
    fi
    if [[ -z $HUB_TAG || -z $WAF_TAG || -z $PANEL_TAG ]]; then
        HUB_TAG=$(inst_compute_tag) WAF_TAG=$HUB_TAG PANEL_TAG=$HUB_TAG
        [[ $DRY_RUN == 1 ]] || inst_warn "no $TAGS_FILE (images phase not run?): using $HUB_TAG"
    fi
    local v
    for v in "$HUB_TAG" "$WAF_TAG" "$PANEL_TAG"; do [[ $v =~ $INST_TAG_RE ]] || inst_die "$IE_PRECOND" "invalid image tag in $TAGS_FILE"; done
}

# ════════════════════════════════════════════════════════════════════════════ registry
phase_registry() {
    local -a hosts=()
    need_cmd python3
    mapfile -t hosts < <(inst_expand_hosts)
    if [[ $DRY_RUN == 1 ]]; then
        inst_plan "would render $APPS_JSON (0644) from waf/apps/apps.example.json; previous file kept in $STATE_DIR/backup/"
        inst_py render-apps "$APPS_EXAMPLE" - - "${hosts[@]}"
        return 0
    fi
    install -d -m 0700 "$STATE_DIR/backup"
    inst_py render-apps "$APPS_EXAMPLE" "$APPS_JSON" "$STATE_DIR/backup" "${hosts[@]}"
}

# ════════════════════════════════════════════════════════════════════════════ pki
tls_fix_modes() {
    if is_root; then
        inst_run chown 65534:65534 "$TLS_DIR/server.key"
        inst_run chmod 0400 "$TLS_DIR/server.key"
    else
        inst_plan "not root: chown 65534:65534 $TLS_DIR/server.key && chmod 0400 (owner step)"
    fi
    inst_run chmod 0755 "$TLS_DIR"
}

phase_pki() {
    local f present=0 total=${#INST_TLS_FILES[@]} dev=${ANS[DEVICE_NAME]}
    for f in "${INST_TLS_FILES[@]}"; do [[ -e $TLS_DIR/$f ]] && present=$((present + 1)); done
    if (( present == total )); then
        inst_log "TLS material present in infra/mgmt/tls (${INST_TLS_FILES[*]}): PKI skipped"
        tls_fix_modes
        return 0
    fi
    if (( present > 0 )); then
        inst_block "$IE_PRECOND" "infra/mgmt/tls is incomplete ($present of $total: ${INST_TLS_FILES[*]}); complete it with infra/pki/pki.sh export-mgmt (infra/pki/README.md) - nothing overwritten"
        return 0
    fi
    local -a steps=()
    [[ -f $PKI_DIR/server-ca/ca.crt ]] || steps+=(init-server-ca)
    [[ -f $PKI_DIR/client-ca/ca.crt ]] || steps+=(init-client-ca)
    [[ -f $PKI_DIR/mgmt-server/server.crt ]] || steps+=(server-cert)
    [[ -f $PKI_DIR/clients/$dev.p12 ]] || steps+=("client-cert $dev")
    steps+=("export-mgmt $TLS_DIR")
    if ! can_prompt; then
        local joined
        joined=$(printf '%s; ' "${steps[@]}")
        inst_block "$IE_USAGE" "no TLS material in infra/mgmt/tls and no terminal (--yes): run the PKI steps yourself with PKI_DIR=$PKI_DIR bash infra/pki/pki.sh <step> for: ${joined%; } (infra/pki/README.md), or re-run --from pki on a terminal to type the passphrases"
        return 0
    fi
    inst_log "private PKI in $PKI_DIR (outside the repository). openssl asks for each passphrase on the terminal:"
    inst_log "  CA passphrases: keep them offline; the PKCS#12 passphrase: give it to the device user separately"
    local s
    for s in "${steps[@]}"; do
        # shellcheck disable=SC2086  # step strings are built above from validated names
        inst_run env PKI_DIR="$PKI_DIR" bash "$REPO/infra/pki/pki.sh" $s
    done
    tls_fix_modes
    inst_warn "the CA keys (encrypted) are in $PKI_DIR on this host; move $PKI_DIR/*-ca to offline storage when you can (infra/pki/README.md)"
}

# ════════════════════════════════════════════════════════════════════════════ platform
render_platform_env() { # -> platform.env content on stdout
    local k gid
    local -A keep=()
    if [[ -f $PLATFORM_ENV_FILE ]]; then
        inst_parse_kv "$PLATFORM_ENV_FILE" keep "${INST_PLATFORM_KEYS[@]}" "${INST_PLATFORM_KEEP_KEYS[@]}"
    fi
    gid=$(getent group systemd-journal 2>/dev/null | cut -d: -f3 || true)
    [[ $gid =~ ^[0-9]+$ ]] || gid=""
    printf '# /etc/platform/platform.env - non-secret Compose values (infra/installer; KEY=VALUE, never sourced).\n'
    # Tunnel (D11): image tags come from the release env file infra/deploy writes; never pinned here.
    if [[ ${ANS[MODE]} == lab ]]; then printf 'HUB_TAG=%s\nWAF_TAG=%s\nPANEL_TAG=%s\n' "$HUB_TAG" "$WAF_TAG" "$PANEL_TAG"; fi
    for k in POSTGRES_DB POSTGRES_USER WAF_KEY_ID WAF_MODE WG_ADDR PUBLIC_HOST HUB_PG_VOLUME HUB_BACKUPS_VOLUME; do
        printf '%s=%s\n' "$k" "${ANS[$k]}"
    done
    if [[ -n $gid ]]; then printf 'JOURNAL_GID=%s\n' "$gid"; fi
    for k in "${INST_PLATFORM_KEEP_KEYS[@]}"; do
        if [[ -v keep[$k] ]]; then printf '%s=%s\n' "$k" "${keep[$k]}"; fi
    done
}

phase_platform() {
    local v prefix
    load_tags
    [[ $DRY_RUN == 1 ]] || preflight_old_stack
    if [[ $DRY_RUN == 0 && ${ANS[MODE]} == tunnel ]]; then
        for v in "${ANS[HUB_PG_VOLUME]}" "${ANS[HUB_BACKUPS_VOLUME]}"; do
            if ! docker volume inspect "$v" >/dev/null 2>&1; then
                case $v in
                    5sim-api_postgres_data | 5sim-api_hub_backups) ;;
                    *) inst_die "$IE_PRECOND" "custom production volume $v does not exist; create and validate it deliberately before installation to avoid starting with an empty data volume" ;;
                esac
            fi
        done
    fi
    if [[ $DRY_RUN == 1 ]]; then
        inst_plan "would write $PLATFORM_ENV_FILE (0600):"
        render_platform_env | sed 's/^/    /'
    else
        mkdir_owned 0700 "$ETC_DIR"
        (umask 077 && render_platform_env | inst_write_file "$PLATFORM_ENV_FILE" 0600)
        inst_log "wrote $PLATFORM_ENV_FILE"
        getent group systemd-journal >/dev/null 2>&1 || inst_warn "group systemd-journal not found: JOURNAL_GID not set (needed only for the monitoring overlay)"
    fi
    for v in "${ANS[HUB_PG_VOLUME]}" "${ANS[HUB_BACKUPS_VOLUME]}"; do
        if [[ $DRY_RUN == 0 ]] && docker volume inspect "$v" >/dev/null 2>&1; then
            inst_log "volume $v exists (kept)"
        else
            inst_run docker volume create --label platform.created-by=installer "$v"
        fi
    done
    if [[ -e $DEPLOY_CONF ]]; then
        inst_log "$DEPLOY_CONF exists (not overwritten)"
    else
        inst_run install -m 0600 "$REPO/infra/deploy/deploy.conf.example" "$DEPLOY_CONF"
        inst_log "deploy.conf from the example: set IMAGE_PREFIX / REGISTRY_USER before the first deploy.sh"
    fi
    if [[ ${ANS[MODE]} == tunnel ]]; then
        prefix=$(inst_conf_get "$DEPLOY_CONF" IMAGE_PREFIX)
        if [[ -z $prefix || $prefix == *OWNER* ]]; then
            inst_warn "$DEPLOY_CONF: set IMAGE_PREFIX (ghcr.io/<owner>/) and REGISTRY_USER before the deploy phase"
        fi
    fi
    [[ $REPO == /opt/5sim-api ]] || inst_warn "checkout is $REPO, not /opt/5sim-api: set COMPOSE_FILES and BACKUP_REPO_DIR in $DEPLOY_CONF"
    # web/worker bind-mount ../sessions; Docker would create it root-owned and the hub (uid 10001) could not write.
    if [[ ! -d $REPO/sessions ]]; then
        if is_root || [[ $DRY_RUN == 1 ]]; then inst_run install -d -m 0700 -o 10001 -g 10001 "$REPO/sessions"
        else inst_warn "sessions/ missing: create it owned by uid 10001, mode 0700"; fi
    fi
}

# ════════════════════════════════════════════════════════════════════════════ deploy
phase_deploy() {
    if [[ ${ANS[MODE]} == tunnel ]]; then deploy_d11; else deploy_local; fi
}

# Lab: local images, compose up in four health-gated steps.
deploy_local() {
    local s f
    local -a all=() data=() oneshot=() apps=() gw=()
    load_tags
    if [[ $DRY_RUN == 0 ]]; then
        need_cmd docker
        [[ ${ANS[HUB_PG_VOLUME]} != 5sim-api_postgres_data && ${ANS[HUB_BACKUPS_VOLUME]} != 5sim-api_hub_backups ]] \
            || inst_die "$IE_PRECOND" "lab mode refuses the default production data volumes; set distinct HUB_PG_VOLUME and HUB_BACKUPS_VOLUME values (the lab defaults include _lab_)"
        [[ -f $PLATFORM_ENV_FILE ]] || inst_die "$IE_PRECOND" "$PLATFORM_ENV_FILE missing (phase platform)"
        [[ -f $HUB_ENV ]] || inst_die "$IE_PRECOND" ".env missing (phase secrets)"
        # A missing bind-mount source would be created as an empty DIRECTORY by Docker: refuse instead.
        [[ -f $APPS_JSON ]] || inst_die "$IE_PRECOND" "infra/gateway/apps.json missing (phase registry)"
        for f in "${INST_HEX_SECRETS[@]}" "${INST_FERNET_SECRETS[@]}" "${INST_SPECIAL_SECRETS[@]}"; do
            [[ -s $SECRETS_DIR/$f ]] || inst_die "$IE_PRECOND" "infra/secrets/$f missing or empty (phases secrets / images)"
        done
        for f in "${INST_TLS_FILES[@]}"; do
            [[ -e $TLS_DIR/$f ]] || inst_die "$IE_PRECOND" "infra/mgmt/tls/$f missing (phase pki)"
        done
        for s in "operations-hub:$HUB_TAG" "platform-panels:$PANEL_TAG" "waf-gateway:$WAF_TAG"; do
            docker image inspect "$s" >/dev/null 2>&1 || inst_die "$IE_PRECOND" "image $s missing (phase images)"
        done
        preflight_old_stack
        mapfile -t all < <(inst_services)
        (( ${#all[@]} > 0 )) || inst_die "$IE_PHASE" "docker compose config --services failed (check $PLATFORM_ENV_FILE and .env)"
    else
        all=("${INST_STATIC_SERVICES[@]}")
    fi
    for s in "${all[@]}"; do
        if inst_in_list "$s" "${INST_DATA[@]}"; then data+=("$s")
        elif inst_in_list "$s" "${INST_ONESHOT[@]}"; then oneshot+=("$s")
        elif inst_in_list "$s" "${INST_GATEWAYS[@]}"; then :
        else apps+=("$s"); fi
    done
    inst_in_list waf-gateway "${all[@]}" && gw+=(waf-gateway)
    if inst_in_list mgmt-gateway "${all[@]}"; then
        if inst_wg_addr_present "${ANS[WG_ADDR]}"; then gw+=(mgmt-gateway)
        else inst_warn "mgmt-gateway NOT started: ${ANS[WG_ADDR]} is not on this host. Fix WG_ADDR (--only answers) and re-run --only deploy,test"; fi
    fi
    inst_log "lab mode: cloudflared is not started"

    inst_dc_init
    local -a dc=("${INST_DC[@]}")
    inst_log "1/4 data: ${data[*]}"
    inst_run "${dc[@]}" up -d --no-build "${data[@]}"
    inst_wait "$HEALTH_TIMEOUT" "${data[@]}" || inst_die "$IE_PHASE" "data services not healthy"
    inst_log "2/4 migrations: ${oneshot[*]} (must exit 0)"
    inst_run "${dc[@]}" up -d --no-build "${oneshot[@]}"
    inst_wait "$HEALTH_TIMEOUT" "${oneshot[@]}" || inst_die "$IE_PHASE" "a migration failed"
    inst_log "3/4 applications: ${apps[*]}"
    inst_run "${dc[@]}" up -d --no-build "${apps[@]}"
    inst_wait "$HEALTH_TIMEOUT" "${apps[@]}" || inst_die "$IE_PHASE" "application services not healthy"
    inst_log "4/4 gateways: ${gw[*]}"
    inst_run "${dc[@]}" up -d --no-build "${gw[@]}"
    inst_wait "$HEALTH_TIMEOUT" "${gw[@]}" || inst_die "$IE_PHASE" "gateways not healthy"
}

# Tunnel (D11): the installer prepares and tests the host, then stops before production deployment.
# GitHub Actions Deploy and its required production-environment approval are the only deploy gate.
d11_next_steps() {
    cat <<EOF
Production deploy is pending (D11). The installer cannot deploy production. After the installer test phase passes:
  1. Commit and push waf/keys/${ANS[WAF_KEY_ID]}.pub, then tag a release vX.Y.Z (release.yml builds the images
     and uploads the release manifest).
  2. Configure the GitHub Actions production environment and its required reviewer(s).
  3. In GitHub Actions > Deploy, run action=deploy for that tag and approve the production environment.
     The workflow verifies the release manifest and deploys the immutable image digests over WireGuard.
EOF
}

deploy_d11() {
    inst_log "production deployment is restricted to the manually approved GitHub Actions Deploy workflow"
    d11_next_steps
    PHASE_STATUS="pending-d11"
}

# ════════════════════════════════════════════════════════════════════════════ seed
phase_seed() {
    local out c
    load_tags
    c=$(inst_cname waf-panel)
    if [[ $DRY_RUN == 1 ]]; then
        inst_plan "would import infra/gateway/apps.json into the WAF panel as a DRAFT: docker exec $c python -m panels.waf_panel.cli import-config --apps /tmp/install-apps.json"
        inst_plan "  publishing stays an owner step: https://waf.internal/ > Config (owner + step-up)"
        return 0
    fi
    [[ $(inst_cstate waf-panel) == running/* ]] || inst_die "$IE_PRECOND" "waf-panel is not running (phase deploy)"
    docker exec -i "$c" python -c "import sys,pathlib; pathlib.Path('/tmp/install-apps.json').write_bytes(sys.stdin.buffer.read())" < "$APPS_JSON" \
        || inst_die "$IE_PHASE" "could not hand the registry to waf-panel"
    out=$(docker exec "$c" python -m panels.waf_panel.cli import-config --apps /tmp/install-apps.json 2>&1) \
        || { printf '%s\n' "$out" | tail -n 20 >&2; inst_die "$IE_PHASE" "import-config failed"; }
    out=$(printf '%s\n' "$out" | tail -n 1)
    case $out in
        *"stored as a draft"*) inst_log "WAF registry imported: $out" ;;
        "no changes") inst_log "WAF registry already imported (no changes)" ;;
        *) inst_die "$IE_PHASE" "unexpected import-config output: $out" ;;
    esac
}

# ════════════════════════════════════════════════════════════════════════════ test
phase_test() {
    if [[ $DRY_RUN == 1 ]]; then
        inst_plan "would run isolated full-stack tests: bash infra/test/run.sh all (unique v2test project, scratch files and images removed afterward)"
        if inst_platform_running; then inst_plan "would run read-only post-install health and WAF gateway checks"; fi
        return 0
    fi
    run_installer_v2tests
    if inst_platform_running && ! chk_run; then
        inst_die "$IE_TEST" "post-install health checks FAILED (table above). Fix, then: ./install.sh --only test"
    fi
}

run_installer_v2tests() {
    local tmp tag project rc=0
    tmp=$(inst_tmpdir); INST_TMP+=("$tmp")
    tag="installer-${BASHPID}-${RANDOM}"
    project="v2test-installer-${BASHPID}-${RANDOM}"
    inst_log "running isolated infrastructure test suite (project $project)"
    V2TEST_DIR="$tmp/state" V2TEST_PROJECT="$project" V2TEST_TAG="$tag" \
        bash "$REPO/infra/test/run.sh" all || rc=$?
    # `all` normally brings its project down; this also cleans up after build/up failures. Both the
    # project name and image tags are generated per run, so cleanup cannot target an existing stack.
    if [[ -f $tmp/state/compose.env ]]; then
        V2TEST_DIR="$tmp/state" V2TEST_PROJECT="$project" V2TEST_TAG="$tag" \
            bash "$REPO/infra/test/run.sh" down >/dev/null 2>&1 || true
    fi
    docker image rm -f "operations-hub:$tag" "platform-panels:$tag" "waf-gateway:$tag" >/dev/null 2>&1 || true
    inst_cleanup
    INST_TMP=()
    (( rc == 0 )) || inst_die "$IE_TEST" "isolated infrastructure tests FAILED (exit $rc); production remains behind the D11 approval gate"
    inst_log "isolated infrastructure tests passed"
}

# ════════════════════════════════════════════════════════════════════════════ owners
phase_owners() {
    local out ok=n
    inst_dc_init
    local -a dc=("${INST_DC[@]}")
    if [[ $DRY_RUN == 1 ]]; then
        inst_plan "would print the one-time setup codes (terminal only, never logged):"
        inst_plan "  hub:       ${dc[*]} exec -T web flask setup code"
        inst_plan "  WAF panel: ${dc[*]} exec -T waf-panel python -m panels.waf_panel.cli setup-code"
        inst_plan "  infra-admin (no Redis, no browser wizard): ${dc[*]} exec infra-admin python -m panels.infra_admin.cli create-owner --email ${ANS[OWNER_EMAIL]} (interactive, password typed by the owner)"
        return 0
    fi
    printf '\nFirst-run codes (valid 30 minutes, single use; shown here only, not logged):\n'
    if out=$("${dc[@]}" exec -T web flask setup code 2>&1); then
        printf '  hub admin, https://hub-admin.internal/setup/\n'
        printf '%s\n' "$out" | tail -n 2 | sed 's/^/    /'
    else
        printf '  hub: no code (%s)\n' "$(printf '%s\n' "$out" | tail -n 1)"
    fi
    if out=$("${dc[@]}" exec -T waf-panel python -m panels.waf_panel.cli setup-code 2>&1); then
        printf '  WAF panel, https://waf.internal/setup/\n'
        printf '%s\n' "$out" | tail -n 2 | sed 's/^/    /'
    else
        printf '  WAF panel: no code (%s)\n' "$(printf '%s\n' "$out" | tail -n 1)"
    fi
    _inst_logfile "$(date -u +%Y-%m-%dT%H:%M:%SZ) install[owners]: setup codes requested (values not logged)"
    local cmd="${dc[*]} exec infra-admin python -m panels.infra_admin.cli create-owner --email ${ANS[OWNER_EMAIL]}"
    if can_prompt && [[ -t 1 ]]; then
        read -r -p "Create the infra-admin owner ${ANS[OWNER_EMAIL]} now (password typed here, TOTP at first login)? [y/N] " ok < /dev/tty || ok=n
    fi
    if [[ $ok == [Yy]* ]]; then
        "${dc[@]}" exec infra-admin python -m panels.infra_admin.cli create-owner --email "${ANS[OWNER_EMAIL]}" \
            || inst_warn "infra-admin owner not created (exists already?). Later: $cmd"
    else
        printf '  infra-admin owner (TTY, password via getpass): %s\n' "$cmd"
    fi
}

# ════════════════════════════════════════════════════════════════════════════ summary
phase_summary() {
    local h hosts_line
    if [[ ${ANS[MODE]} == tunnel || -f $TAGS_FILE ]]; then load_tags; fi
    hosts_line="${ANS[WG_ADDR]} waf.internal infra.internal hub-admin.internal grafana.internal"
    cat <<EOF

================================================================ platform installer summary
Mode: ${ANS[MODE]}   WAF mode: ${ANS[WAF_MODE]}   Compose project: $INST_PROJECT   Images: ${HUB_TAG:-none deployed yet}
EOF
    if [[ ${ANS[MODE]} == tunnel ]]; then
        if [[ $PENDING == 1 || ${STATE[deploy]:-} == pending-d11\ * ]] && [[ -z $(inst_current_release) ]]; then
            printf '\n'
            d11_next_steps
            printf '\n'
        else
            printf 'Production release: %s (D11; updates and rollbacks: infra/deploy/deploy.sh / rollback.sh)\n' "$(inst_current_release)"
        fi
    fi
    if [[ ${ANS[MODE]} == tunnel ]]; then
        printf 'Public site (Cloudflare tunnel -> waf-gateway; DNS and the tunnel route are set in the Cloudflare dashboard):\n'
    else
        printf 'Public site hosts (lab: no tunnel, waf-gateway is not published on the host; the test phase probes it from the edge network):\n'
    fi
    while IFS= read -r h; do printf '  https://%s/\n' "$h"; done < <(inst_expand_hosts)
    cat <<EOF
Management plane (mTLS client certificate required; WireGuard in tunnel mode):
  https://hub-admin.internal/   hub admin (first admin: /setup/ with the hub code)
  https://waf.internal/         WAF panel (publish the imported baseline: Config > draft > publish)
  https://infra.internal/       infra-admin
Hosts line for each admin device:   $hosts_line
Trust on each admin device: $TLS_DIR/server-ca.crt (server CA, .internal only)
Device certificate:         $PKI_DIR/clients/${ANS[DEVICE_NAME]}.p12 (import, then delete the copy)
Answers: $ANSWERS_FILE   Compose values: $PLATFORM_ENV_FILE   Log: $LOG_FILE
EOF
    if [[ ${ANS[MODE]} == lab ]]; then
        cat <<EOF

Lab mode: no tunnel; the management gateway listens on ${ANS[WG_ADDR]}:443 of this host only. From your device:
  ssh -N -L 8443:${ANS[WG_ADDR]}:443 ${ANS[ADMIN_USER]:-<admin>}@<this-host>
  hosts line on the device: 127.0.0.1 waf.internal infra.internal hub-admin.internal, then https://waf.internal:8443/
  NOTE: infra/mgmt/nginx.conf allows only 10.66.0.0/24; a forwarded loopback client arrives from the
  mgmt-ingress bridge gateway and is refused until the owner adds an allow line for it (see the install guide).
EOF
    fi
    cat <<EOF

Next steps (explicit owner steps; each reverting step must be confirmed from a NEW session):
  1. WireGuard: create /etc/wireguard/wg0.conf (infra/wireguard/wg0.conf.example), then
       sudo bash infra/host/bootstrap-debian13.sh --apply --only wireguard
     (tunnel: configure the CI deploy peer before GitHub Actions > Deploy; lab: if mgmt-gateway was skipped, sudo ./install.sh --only deploy,test)
  2. SSH keys only:  sudo bash infra/host/bootstrap-debian13.sh --apply --only ssh-harden --admin-user ${ANS[ADMIN_USER]:-<login>}
  3. SSH on WireGuard only:  sudo bash infra/host/bootstrap-debian13.sh --apply --only ssh-listen-wg --i-have-console-access
  4. Firewall (review infra/host/nftables.conf.example first):
       sudo bash infra/host/bootstrap-debian13.sh --apply --only nftables --nft-reviewed --i-have-console-access
  5. Cloudflare: tunnel healthy (docker compose -p platform ps cloudflared), dashboard checklist infra/CLOUDFLARE.md
  6. WAF: sign in at https://waf.internal/ and publish the imported baseline (monitor mode)
  7. Backups: .docs/operations/backup-and-restore.md, then sudo infra/backup/install.sh --enable
  8. Commit waf/keys/${ANS[WAF_KEY_ID]}.pub (public key) so later gateway builds keep trusting it
  Production deploys and updates: GitHub Actions > Deploy with the required environment approval
  (infra/deploy/deploy.sh is invoked by that workflow; .docs/operations/deploy-and-rollback.md).
EOF
}

# ════════════════════════════════════════════════════════════════════════════ main
parse_args() {
    local -A tmp=()
    while (( $# > 0 )); do
        case $1 in
            --dry-run) DRY_RUN=1; shift ;;
            --yes | -y) YES=1; shift ;;
            --answers) [[ $# -ge 2 ]] || { usage >&2; exit "$IE_USAGE"; }; ANSWERS_ARG=$2; shift 2 ;;
            --mode) [[ $# -ge 2 ]] || { usage >&2; exit "$IE_USAGE"; }
                    inst_validate MODE "$2" || exit "$IE_USAGE"; ANS_FLAGS[MODE]=$2; shift 2 ;;
            --from) [[ $# -ge 2 && $SEL_HOW == default ]] || { echo "install: --from/--only: give exactly one" >&2; exit "$IE_USAGE"; }
                    SEL_HOW=from; SEL_ARG=$2; shift 2 ;;
            --only) [[ $# -ge 2 && $SEL_HOW == default ]] || { echo "install: --from/--only: give exactly one" >&2; exit "$IE_USAGE"; }
                    SEL_HOW=only; SEL_ARG=$2; shift 2 ;;
            -h | --help) usage; exit 0 ;;
            *) echo "install: unknown argument: $1" >&2; usage >&2; exit "$IE_USAGE" ;;
        esac
    done
    if [[ -n $ANSWERS_ARG ]]; then
        if [[ -e $ANSWERS_ARG ]] && (( 8#$(stat -c %a -- "$ANSWERS_ARG") & 8#002 )); then
            echo "install: $ANSWERS_ARG is world-writable; refusing to use it" >&2
            exit "$IE_USAGE"
        fi
        inst_parse_kv "$ANSWERS_ARG" tmp "${INST_ANSWER_KEYS[@]}"
        local k
        for k in "${!tmp[@]}"; do
            # An empty value means "use the default" (EXTRA_HOSTS and ADMIN_USER keep an explicit empty).
            if [[ -z ${tmp[$k]} ]] && ! inst_in_list "$k" EXTRA_HOSTS ADMIN_USER; then continue; fi
            ANS_FILE[$k]=${tmp[$k]}
        done
    fi
}

main() {
    parse_args "$@"
    inst_init_paths
    inst_clean_env
    trap inst_cleanup EXIT
    trap 'inst_on_err $? $LINENO' ERR
    trap 'printf "\n" >&2; inst_log "interrupted"; exit 130' INT TERM
    if [[ $DRY_RUN == 0 ]]; then
        [[ $EUID -eq 0 ]] || inst_die "$IE_USAGE" "run as root (sudo ./install.sh), or use --dry-run to see the plan"
        install -d -m 0755 "$STATE_DIR"
        exec 9> "$LOCK_FILE"
        flock -n 9 || inst_die "$IE_LOCKED" "another installer run holds $LOCK_FILE"
        inst_open_log
        inst_log "installer started: $(printf '%q ' "$0" "$@")"
    else
        printf 'DRY RUN - nothing is changed. PLATFORM_ROOT=%s REPO=%s\n' "${PLATFORM_ROOT:-/}" "$REPO"
    fi
    inst_load_state
    local -a phases=()
    mapfile -t phases < <(inst_select_phases "$SEL_HOW" "$SEL_ARG") || true
    (( ${#phases[@]} > 0 )) || inst_die "$IE_USAGE" "no phase selected (unknown phase in --from/--only?). Phases: ${INST_PHASES[*]}"
    inst_merge_answers
    if ! inst_in_list answers "${phases[@]}"; then
        inst_apply_defaults
        local -a miss=()
        mapfile -t miss < <(inst_missing_answers)
        (( ${#miss[@]} == 0 )) || inst_die "$IE_USAGE" "missing answers: ${miss[*]} (run the answers phase: ./install.sh --only answers)"
        inst_validate_answers || inst_die "$IE_USAGE" "stored answers invalid; fix with ./install.sh --only answers"
    else
        inst_apply_defaults_partial
    fi
    if [[ $DRY_RUN == 0 ]]; then
        # Phase selection must never bypass the root-owned clean-checkout gate before privileged work.
        preflight_trusted_checkout
    fi
    printf 'phases: %s\n' "${phases[*]}"
    local p i=0
    for p in "${phases[@]}"; do
        i=$((i + 1))
        CURRENT_PHASE=$p
        printf '\n== phase %d/%d: %s ==\n' "$i" "${#phases[@]}" "$p"
        PHASE_STATUS="done"
        if inst_in_list "$p" "${INST_NEEDS_STACK[@]}" && ! inst_platform_running; then
            if [[ $DRY_RUN == 1 && ${ANS[MODE]} == lab ]] && inst_in_list deploy "${phases[@]}"; then
                :   # lab dry-run: the deploy phase above would have started the stack
            else
                local why=""
                if [[ $PENDING == 1 || ${STATE[deploy]:-} == pending-d11\ * ]]; then why=" (deploy is pending-d11)"; fi
                inst_log "SKIPPED: the platform project is not running$why. Not recorded; re-run --from $p once it is up"
                continue
            fi
        fi
        "phase_$p"
        [[ $PHASE_STATUS == pending-d11 ]] && PENDING=1
        inst_mark_done "$p" "$PHASE_STATUS"
    done
    CURRENT_PHASE=-
    if [[ $DRY_RUN == 1 ]]; then
        if (( ${#INST_BLOCKERS[@]} > 0 )); then
            printf '\nDRY RUN: a real run would stop at:\n'
            printf '  %s\n' "${INST_BLOCKERS[@]}"
        else
            printf '\nDRY RUN: no blockers found.\n'
        fi
        printf 'DRY RUN complete - nothing was changed.\n'
    else
        inst_log "installer finished: ${phases[*]}"
    fi
}

# Defaults that the preflight needs before the answers phase prompts (volume name only).
inst_apply_defaults_partial() {
    [[ -n ${ANS[HUB_PG_VOLUME]:-} ]] || ANS[HUB_PG_VOLUME]=$(inst_default_answer HUB_PG_VOLUME)
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    main "$@"
fi
