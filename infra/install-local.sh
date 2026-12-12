#!/usr/bin/env bash
# install-local.sh — bring up the WHOLE infrastructure v2 locally, fully connected, in one command.
#
# LOCAL / DEVELOPMENT ONLY. This is NOT a production installer. It wraps the test driver
# infra/test/run.sh (Compose project "v2test", throwaway secrets/PKI/keys in a scratch directory
# outside the repository) and adds the convenience an owner wants when trying the platform on their
# own machine: the full stack connected exactly like the test deployment, the shop reachable through
# the WAF in a browser, the three management panels reachable at their .internal host names over the
# mTLS management gateway, the Delivery Hub seeded with fake products, and the first-run setup
# information (one-time codes / owner creation) printed at the end.
#
# The production path is deliberately NOT a single script: it is the owner runbook in
# infra/README.md ("Bootstrap runbook") plus infra/deploy/*. A real deployment needs WireGuard,
# nftables, an offline PKI, real secrets and a Cloudflare tunnel on a hardened host — steps that are
# the owner's to run, by policy (ai-engineering/canonical/policies/agent-security-policy.md) and by
# design (INFRA_V2 section 9). This script only ever touches localhost and the v2test project.
#
# Naming note: the design uses the management host names waf.internal, infra.internal and
# hub-admin.internal (not "waf.infra"). The .internal zone is name-constrained in the private CA.
#
# Usage:
#   infra/install-local.sh up            build (if needed) + start the connected stack + seed + print access
#   infra/install-local.sh status        show the running v2test services and the access summary
#   infra/install-local.sh down [--purge]  stop the stack (only the v2test project); --purge also deletes scratch
#   infra/install-local.sh access         just reprint the access summary (URLs, hosts, certificates)
#
# Options for `up`:
#   --rebuild            rebuild the three images even if they already exist
#   --no-seed            do not seed the Delivery Hub with fake test products
#   --create-owners      additionally create the two PANEL owner accounts head-less (CLI, one random
#                        password saved under the scratch directory) instead of using the browser
#                        first-run wizard. Convenient for a demo; the browser wizard is the default.
#                        The Delivery Hub owner is still created through its own /setup wizard (code).
#   --hosts              add "127.0.0.1 <names>" to /etc/hosts (needs sudo; idempotent; a matching
#                        `down --hosts` removes them). Without this the script only PRINTS the lines.
#
# Environment: honours every variable infra/test/run.sh reads (V2TEST_DIR, V2TEST_TAG, PUBLIC_HOST,
# V2TEST_BROWSE_PORT, V2TEST_CA_BUNDLE, V2TEST_HUB_VARIANT, ...). V2TEST_BROWSE is forced on so the
# public gateway is reachable from a local browser.
set -Eeuo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/.." && pwd)
RUN="$HERE/test/run.sh"

# Scratch dir and browse port: resolve exactly as run.sh does, so we point at the same material.
V2TEST_DIR=${V2TEST_DIR:-${TMPDIR:-/tmp}/v2test-infra}
BROWSE_PORT=${V2TEST_BROWSE_PORT:-8088}
PUBLIC_HOST=${PUBLIC_HOST:-shop.example.com}
MGMT_NAMES=(waf.internal infra.internal hub-admin.internal)
export V2TEST_DIR V2TEST_BROWSE=1 V2TEST_BROWSE_PORT="$BROWSE_PORT"

REBUILD=0 NO_SEED=0 CREATE_OWNERS=0 APPLY_HOSTS=0
BOLD=$'\033[1m'; DIM=$'\033[2m'; RST=$'\033[0m'; GRN=$'\033[32m'; YLW=$'\033[33m'

die()  { printf '%s\n' "install-local: $*" >&2; exit 2; }
say()  { printf '%s\n' "$*"; }
section() { printf '\n%s== %s%s\n' "$BOLD" "$*" "$RST"; }
need() { command -v "$1" >/dev/null 2>&1 || die "required command not found: $1"; }

preflight() {
    [[ -x $RUN || -f $RUN ]] || die "cannot find the test driver at $RUN"
    need docker
    docker info >/dev/null 2>&1 || die "docker daemon not reachable (start Docker, or on this host: sg docker -c '…')"
    # Canonicalize before the containment check so a symlink or a `..` path cannot slip the scratch
    # material into the work tree (realpath -m does not require the path to exist yet).
    local vdir repo
    vdir=$(realpath -m -- "$V2TEST_DIR") || die "cannot resolve V2TEST_DIR ($V2TEST_DIR)"
    repo=$(realpath -m -- "$REPO")
    case $vdir in "$repo"|"$repo"/*) die "V2TEST_DIR ($V2TEST_DIR -> $vdir) must be OUTSIDE the repository" ;; esac
}

# A host name safe to write into /etc/hosts: letters, digits, dots and hyphens only, bounded length.
valid_hostname() { [[ $1 =~ ^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$ ]]; }

cname() { printf 'v2test-%s-1' "$1"; }
running() { docker ps --filter "label=com.docker.compose.project=v2test" --format '{{.Names}}' | grep -q .; }

images_present() {
    local tag=${V2TEST_TAG:-v2test} i
    for i in "operations-hub:$tag" "waf-gateway:$tag" "platform-panels:$tag"; do
        docker image inspect "$i" >/dev/null 2>&1 || return 1
    done
}

# ── setup codes / owners (first-run wizards) ─────────────────────────────────
# Print a one-time setup code for a panel if its CLI offers `setup-code`; otherwise say how the owner
# is created. Never fails the install: first-run auth is interactive by design.
panel_setup_code() {
    local svc=$1 module=$2 label=$3 out
    running || return 0
    if out=$(docker exec "$(cname "$svc")" python -m "$module" setup-code 2>/dev/null); then
        printf '  %-18s %s\n' "$label:" "${GRN}${out}${RST}  ${DIM}(python -m $module setup-code)${RST}"
    else
        printf '  %-18s %s\n' "$label:" "${DIM}browser wizard not yet available in this image — create the owner with:${RST}"
        printf '  %-18s   docker exec -it %s python -m %s create-owner --email <you@example.com>\n' "" "$(cname "$svc")" "$module"
    fi
}

hub_setup_code() {
    local out
    running || return 0
    if out=$(docker exec -e FLASK_APP=wsgi "$(cname web)" flask setup code 2>/dev/null | tail -1); then
        printf '  %-18s %s\n' "Hub admin:" "${GRN}${out}${RST}  ${DIM}(flask setup code)${RST}"
    else
        printf '  %-18s %s\n' "Hub admin:" "${DIM}run:${RST} docker exec -e FLASK_APP=wsgi $(cname web) flask setup code"
    fi
}

create_owners_cli() {
    running || die "stack is not running"
    local pwf="$V2TEST_DIR/install-owner-password"
    [[ -s $pwf ]] || { (umask 077; python3 -c "import secrets;print(secrets.token_hex(24),end='')" > "$pwf"); }
    local pw; pw=$(cat "$pwf")
    local spec
    for spec in "waf-panel:panels.waf_panel.cli" "infra-admin:panels.infra_admin.cli"; do
        local svc=${spec%%:*} mod=${spec#*:}
        if docker exec "$(cname "$svc")" python -c "import sys" >/dev/null 2>&1; then
            printf '%s\n%s\n' "$pw" "$pw" | docker exec -i "$(cname "$svc")" \
                python -m "$mod" create-owner --email "owner@example.com" >/dev/null 2>&1 \
                && say "  created owner owner@example.com on $svc" \
                || say "  ${YLW}owner on $svc already exists or creation skipped${RST}"
        fi
    done
    say "  panel owner password saved (local, throwaway): $pwf"
    say "  ${DIM}TOTP is still enrolled in the browser at the first sign-in.${RST}"
}

# ── /etc/hosts helpers (privileged, explicit) ────────────────────────────────
HOSTS_MARK="# v2test install-local (local dev)"
hosts_line() { printf '127.0.0.1 %s %s  %s\n' "$PUBLIC_HOST" "${MGMT_NAMES[*]}" "$HOSTS_MARK"; }

apply_hosts() {
    need sudo
    # Never interpolate an unvalidated name into a privileged, persistent /etc/hosts write.
    local h
    for h in "$PUBLIC_HOST" "${MGMT_NAMES[@]}"; do
        valid_hostname "$h" || die "refusing --hosts: '$h' is not a valid host name ([A-Za-z0-9.-] only)"
    done
    if grep -qF "$HOSTS_MARK" /etc/hosts 2>/dev/null; then
        say "  /etc/hosts already has the v2test entry"; return 0
    fi
    say "  This appends ONE line to /etc/hosts (sudo). It maps the local names to 127.0.0.1:"
    say "    $(hosts_line)"
    hosts_line | sudo tee -a /etc/hosts >/dev/null && say "  ${GRN}added${RST}"
}
remove_hosts() {
    grep -qF "$HOSTS_MARK" /etc/hosts 2>/dev/null || { say "  no v2test entry in /etc/hosts"; return 0; }
    need sudo
    sudo sed -i.bak "/$(printf '%s' "$HOSTS_MARK" | sed 's/[.[\*^$/]/\\&/g')/d" /etc/hosts \
        && say "  ${GRN}removed the v2test entry from /etc/hosts${RST} (backup: /etc/hosts.bak)"
}

# ── access summary ───────────────────────────────────────────────────────────
access_summary() {
    local caps=0; grep -qF "$HOSTS_MARK" /etc/hosts 2>/dev/null && caps=1
    section "Access"
    say "Delivery Hub shop — through the WAF, no setup needed (browsers resolve *.localhost):"
    say "    ${BOLD}http://shop.localhost:${BROWSE_PORT}/${RST}"
    [[ $caps == 1 ]] && say "    http://${PUBLIC_HOST}:${BROWSE_PORT}/   (via /etc/hosts)"
    say ""
    say "Management panels — over the mTLS management gateway on https://127.0.0.1:443, routed by host name:"
    say "    ${BOLD}https://waf.internal/${RST}         WAF panel"
    say "    ${BOLD}https://infra.internal/${RST}       Infrastructure admin"
    say "    ${BOLD}https://hub-admin.internal/${RST}   Delivery Hub admin"
    say ""
    say "To reach the panels in a browser you need three things (local, throwaway test material):"
    if [[ $caps == 1 ]]; then
        say "  1. host names  ${GRN}already in /etc/hosts${RST}"
    else
        say "  1. host names — add this line to /etc/hosts (or re-run with --hosts):"
        say "       $(hosts_line)"
    fi
    say "  2. trust the private CA for the .internal names (name-constrained, cannot MITM anything else):"
    say "       $V2TEST_DIR/tls/server-ca.crt"
    say "  3. import your client certificate (mTLS) into the browser — PKCS#12:"
    say "       $V2TEST_DIR/pki/clients/owner-laptop.p12   (passphrase in: $V2TEST_DIR/pki-pass)"
    say "       ${DIM}or the PEM pair: $V2TEST_DIR/clients/owner-laptop.{crt,key}${RST}"
    say ""
    section "First-run setup wizards (create each panel's first owner, then enrol TOTP)"
    panel_setup_code waf-panel panels.waf_panel.cli "WAF panel"
    panel_setup_code infra-admin panels.infra_admin.cli "Infra admin"
    hub_setup_code
    say ""
    say "${DIM}The real VPS deployment is the owner runbook in infra/README.md + infra/deploy/ — not this script.${RST}"
}

# ── commands ─────────────────────────────────────────────────────────────────
cmd_up() {
    preflight
    if [[ $REBUILD == 1 ]] || ! images_present; then
        section "Building images (waf-gateway, platform-panels, operations-hub)"
        bash "$RUN" build
    else
        say "images present (use --rebuild to force a rebuild)"
    fi
    section "Starting the connected stack (Compose project v2test, public gateway on 127.0.0.1:${BROWSE_PORT})"
    bash "$RUN" up
    if [[ $NO_SEED == 0 ]]; then
        section "Seeding the Delivery Hub with fake test products"
        bash "$RUN" seed || say "${YLW}seed skipped/failed (non-fatal)${RST}"
    fi
    [[ $APPLY_HOSTS == 1 ]] && { section "/etc/hosts"; apply_hosts; }
    [[ $CREATE_OWNERS == 1 ]] && { section "Creating owner accounts (head-less, CLI)"; create_owners_cli; }
    access_summary
    section "Done"
    say "Stop with: infra/install-local.sh down        (add --purge to also delete $V2TEST_DIR)"
}

cmd_status() {
    preflight
    section "v2test services"
    if running; then
        docker ps --filter "label=com.docker.compose.project=v2test" \
            --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
        access_summary
    else
        say "the v2test stack is not running — start it with: infra/install-local.sh up"
    fi
}

cmd_down() {
    preflight
    [[ $APPLY_HOSTS == 1 ]] && { section "/etc/hosts"; remove_hosts; }
    section "Stopping the v2test stack"
    local purge=""; [[ ${1:-} == --purge ]] && purge=--purge
    bash "$RUN" down $purge
}

usage() { sed -n '2,38p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

main() {
    local cmd=${1:-up}; shift || true
    local -a rest=()
    while [[ $# -gt 0 ]]; do
        case $1 in
            --rebuild) REBUILD=1 ;;
            --no-seed) NO_SEED=1 ;;
            --create-owners) CREATE_OWNERS=1 ;;
            --hosts) APPLY_HOSTS=1 ;;
            *) rest+=("$1") ;;
        esac
        shift
    done
    case $cmd in
        up)     cmd_up ;;
        status) cmd_status ;;
        access) preflight; access_summary ;;
        down)   cmd_down "${rest[@]:-}" ;;
        -h|--help|help) usage ;;
        *) die "unknown command: $cmd (try --help)" ;;
    esac
}
main "$@"
