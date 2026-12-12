#!/usr/bin/env bash
# PROPOSED — not deployed; see .docs/operations/deploy-and-rollback.md ("Host bootstrap") and
# INFRA_V2 section 8. Owner-run, as root, on the Debian 13 (trixie) VPS, from the repository checkout
# (default /opt/5sim-api). Idempotent: every step compares before it changes anything.
#
#   bootstrap-debian13.sh [--apply] [--only step,step] [options]   # default: DRY RUN (prints actions)
#   bootstrap-debian13.sh --apply --confirm <ssh-harden|ssh-listen-wg|nftables>
#
# Default steps (safe on a running host):
#   packages      apt: ca-certificates curl gnupg jq openssl python3 git openssh-client sudo
#                 wireguard-tools nftables restic unattended-upgrades apt-listchanges chrony needrestart
#                 (+ fail2ban with --with-fail2ban)
#   docker        Docker CE + buildx + compose plugin from download.docker.com (signed-by keyring,
#                 fingerprint checked)
#   docker-daemon /etc/docker/daemon.json (docker-daemon.json) + docker-after-wg.conf drop-in; reload;
#                 a restart only with --allow-docker-restart
#   journald      persistent journal with size/retention caps (journald-platform.conf)
#   sysctl        /etc/sysctl.d/90-platform.conf (sysctl-platform.conf)
#   unattended    /etc/apt/apt.conf.d/52platform-unattended-upgrades
#   dirs          /etc/platform 0700, /var/lib/platform 0755, /var/lib/platform/releases 0700
#   deploy-user   system user `deploy` (no password, no docker group), key from --deploy-pubkey into
#                 root-owned /etc/ssh/authorized_keys.d/deploy with restrict,command=,from=
#   deploy-tools  infra/deploy scripts -> /usr/local/lib/platform-deploy, gate -> /usr/local/sbin,
#                 /etc/platform/deploy.conf from the example if missing
#   sudoers       /etc/sudoers.d/platform-deploy (visudo -cf first)
#   status-timer  platform-status.sh + units (existing files in infra/host)
#
# Explicit-only steps (never in the default set; each arms an automatic REVERT after
# --revert-minutes (default 10) unless confirmed from a NEW session with --confirm <step>):
#   wireguard     enable wg-quick@wg0 (needs /etc/wireguard/wg0.conf 0600 made by the owner)
#   ssh-harden    sshd drop-in: keys only, no root login, AllowUsers <admin> deploy, deploy Match block
#                 (needs --admin-user with a non-empty authorized_keys and sudo membership)
#   ssh-listen-wg ListenAddress <wg addr> only (needs wg0 up, --i-have-console-access)
#   nftables      install the REVIEWED infra/host/nftables.conf.example (needs --nft-reviewed,
#                 --i-have-console-access, SSH already working over WireGuard)
#
# Options: --repo DIR (default: this checkout) --admin-user NAME --deploy-pubkey FILE
#          --ci-peer-ip IP (default 10.66.0.20) --wg-addr IP (default 10.66.0.1) --pub-if IFACE
#          --revert-minutes N --allow-docker-restart --with-fail2ban --i-have-console-access
#          --nft-reviewed
# Exit: 0 ok, 2 usage, 3 a precondition failed (nothing changed by that step).
set -Eeuo pipefail
umask 022

SELF_DIR=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
REPO=$(cd "$SELF_DIR/../.." && pwd)
APPLY=0
ONLY=""
CONFIRM=""
ADMIN_USER=""
DEPLOY_PUBKEY=""
CI_PEER_IP=10.66.0.20
WG_ADDR=10.66.0.1
PUB_IF=""
REVERT_MIN=10
ALLOW_DOCKER_RESTART=0
WITH_FAIL2BAN=0
CONSOLE=0
NFT_REVIEWED=0
TS=$(date -u +%Y%m%dT%H%M%SZ)
DOCKER_GPG_FPR=9DC858229FC7DD38854AE2D88D81803C0EBFCD88   # Docker Release (CE deb), docs.docker.com
DEFAULT_STEPS="packages docker docker-daemon journald sysctl unattended dirs deploy-user deploy-tools sudoers status-timer"
EXPLICIT_STEPS="wireguard ssh-harden ssh-listen-wg nftables"

usage() { sed -n '6,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2; exit 2; }
log() { printf '%s\n' "bootstrap: $*"; [[ $APPLY == 1 ]] && logger -t platform-bootstrap -- "$*" 2>/dev/null || true; }
die() { local c=$1; shift; printf 'bootstrap: ERROR: %s\n' "$*" >&2; exit "$c"; }
run() {
    if [[ $APPLY != 1 ]]; then printf '[dry-run] +'; printf ' %q' "$@"; printf '\n'; return 0; fi
    "$@"
}

while (( $# > 0 )); do
    case $1 in
        --apply) APPLY=1; shift ;;
        --only) ONLY=${2:?}; shift 2 ;;
        --confirm) CONFIRM=${2:?}; shift 2 ;;
        --repo) REPO=${2:?}; shift 2 ;;
        --admin-user) ADMIN_USER=${2:?}; shift 2 ;;
        --deploy-pubkey) DEPLOY_PUBKEY=${2:?}; shift 2 ;;
        --ci-peer-ip) CI_PEER_IP=${2:?}; shift 2 ;;
        --wg-addr) WG_ADDR=${2:?}; shift 2 ;;
        --pub-if) PUB_IF=${2:?}; shift 2 ;;
        --revert-minutes) REVERT_MIN=${2:?}; shift 2 ;;
        --allow-docker-restart) ALLOW_DOCKER_RESTART=1; shift ;;
        --with-fail2ban) WITH_FAIL2BAN=1; shift ;;
        --i-have-console-access) CONSOLE=1; shift ;;
        --nft-reviewed) NFT_REVIEWED=1; shift ;;
        -h | --help) usage ;;
        *) usage ;;
    esac
done

ip4_re='^([0-9]{1,3}\.){3}[0-9]{1,3}$'
[[ $CI_PEER_IP =~ $ip4_re && $WG_ADDR =~ $ip4_re ]] || die 2 "--ci-peer-ip/--wg-addr must be IPv4 addresses"
if ! [[ $REVERT_MIN =~ ^[0-9]{1,3}$ ]] || (( REVERT_MIN < 3 )); then die 2 "--revert-minutes must be >= 3"; fi
[[ -z $ADMIN_USER || $ADMIN_USER =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die 2 "--admin-user invalid"
[[ -z $PUB_IF || $PUB_IF =~ ^[A-Za-z0-9._-]{1,15}$ ]] || die 2 "--pub-if invalid"
[[ -f $REPO/infra/deploy/lib.sh && -f $REPO/infra/host/nftables.conf.example ]] || die 2 "--repo $REPO is not the repository checkout"
H=$REPO/infra/host

if [[ $APPLY == 1 ]]; then
    [[ $EUID -eq 0 ]] || die 2 "--apply must run as root"
    # shellcheck disable=SC1091
    . /etc/os-release
    [[ ${ID:-} == debian && ${VERSION_CODENAME:-} == trixie ]] || die 3 "this script targets Debian 13 (trixie); found ${PRETTY_NAME:-unknown}"
else
    log "DRY RUN - nothing is changed (add --apply). Repository: $REPO"
fi

# ---------------------------------------------------------------- helpers
# install_file SRC DEST MODE [OWNER:GROUP] -> returns 0 if changed, 1 if unchanged
install_file() {
    local src=$1 dest=$2 mode=$3 owner=${4:-root:root}
    if [[ -f $dest ]] && cmp -s -- "$src" "$dest"; then
        log "  unchanged: $dest"
        return 1
    fi
    if [[ -f $dest ]]; then run cp -a -- "$dest" "$dest.platform-bak.$TS"; fi
    run install -D -m "$mode" -o "${owner%%:*}" -g "${owner##*:}" -- "$src" "$dest"
    if [[ $APPLY == 1 ]]; then log "  installed: $dest ($mode)"; else log "  would install: $dest ($mode)"; fi
    return 0
}
# install_rendered DEST MODE  (content on stdin; rendered into a temp file first)
install_rendered() {
    local dest=$1 mode=$2 tmp rc=0
    tmp=$(mktemp)
    cat > "$tmp"
    install_file "$tmp" "$dest" "$mode" || rc=$?
    rm -f -- "$tmp"
    return "$rc"
}

# Arm an automatic revert: a root-only script run by a transient systemd timer.
arm_revert() { # step script-content
    local step=$1 script=/usr/local/sbin/platform-revert-$1
    printf '%s\n' "#!/bin/sh" "# generated by bootstrap-debian13.sh at $TS: revert of step $step" "$2" \
        | install_rendered "$script" 0700 || true
    run systemctl stop "platform-revert-$step.timer" 2>/dev/null || true
    run systemd-run --unit="platform-revert-$step" --on-active="${REVERT_MIN}min" --timer-property=AccuracySec=10s "$script"
    log "  REVERT ARMED: $step reverts in $REVERT_MIN min unless you run, from a NEW session:"
    log "      $0 --apply --confirm $step"
}

step_selected() { local s; for s in $STEPS; do [[ $s == "$1" ]] && return 0; done; return 1; }

# ---------------------------------------------------------------- confirm mode
if [[ -n $CONFIRM ]]; then
    case $CONFIRM in ssh-harden | ssh-listen-wg | nftables) ;; *) die 2 "--confirm takes ssh-harden, ssh-listen-wg or nftables" ;; esac
    run systemctl stop "platform-revert-$CONFIRM.timer"
    log "confirmed $CONFIRM: automatic revert cancelled"
    exit 0
fi

if [[ -n $ONLY ]]; then
    STEPS=${ONLY//,/ }
    for s in $STEPS; do
        [[ " $DEFAULT_STEPS $EXPLICIT_STEPS " == *" $s "* ]] || die 2 "unknown step $s"
    done
else
    STEPS=$DEFAULT_STEPS
fi
log "steps: $STEPS"

# ---------------------------------------------------------------- packages
if step_selected packages; then
    log "[packages]"
    # These are used directly by this bootstrap, the deploy/test tooling, or owner PKI/key setup.
    # Install them explicitly because minimal Debian images do not guarantee sudo, ssh-keygen,
    # Python 3, OpenSSL, or git are present.
    pkgs=(ca-certificates curl gnupg jq openssl python3 git openssh-client sudo
          wireguard-tools nftables restic unattended-upgrades apt-listchanges chrony needrestart)
    (( WITH_FAIL2BAN == 1 )) && pkgs+=(fail2ban python3-systemd)
    missing=()
    for p in "${pkgs[@]}"; do dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q 'install ok installed' || missing+=("$p"); done
    if (( ${#missing[@]} > 0 )); then
        run env DEBIAN_FRONTEND=noninteractive apt-get update -q
        run env DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends "${missing[@]}"
    else
        log "  all packages installed"
    fi
    run systemctl enable --now chrony.service
    (( WITH_FAIL2BAN == 1 )) && run systemctl enable --now fail2ban.service
fi

# ---------------------------------------------------------------- docker
if step_selected docker; then
    log "[docker]"
    if [[ ! -f /etc/apt/keyrings/docker.asc ]]; then
        tmpk=$(mktemp)
        run curl -fsSL --proto '=https' --tlsv1.2 https://download.docker.com/linux/debian/gpg -o "$tmpk"
        if [[ $APPLY == 1 ]]; then
            fpr=$(gpg --show-keys --with-colons "$tmpk" 2>/dev/null | awk -F: '/^fpr:/ {print $10; exit}')
            [[ $fpr == "$DOCKER_GPG_FPR" ]] || { rm -f "$tmpk"; die 3 "Docker apt key fingerprint mismatch ($fpr)"; }
            install -D -m 0644 "$tmpk" /etc/apt/keyrings/docker.asc
        fi
        rm -f -- "$tmpk"
        log "  keyring /etc/apt/keyrings/docker.asc (fingerprint $DOCKER_GPG_FPR)"
    else
        log "  keyring present"
    fi
    arch=$(dpkg --print-architecture 2>/dev/null || echo amd64)
    install_rendered /etc/apt/sources.list.d/docker.sources 0644 <<EOF || true
Types: deb
URIs: https://download.docker.com/linux/debian
Suites: trixie
Components: stable
Architectures: $arch
Signed-By: /etc/apt/keyrings/docker.asc
EOF
    if ! dpkg-query -W -f='${Status}' docker-ce 2>/dev/null | grep -q 'install ok installed'; then
        run env DEBIAN_FRONTEND=noninteractive apt-get update -q
        run env DEBIAN_FRONTEND=noninteractive apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    else
        log "  docker-ce installed ($(docker --version 2>/dev/null || echo '?'))"
    fi
    # Docker is upgraded deliberately, not by unattended-upgrades (its origin is not in the patterns).
fi

# ---------------------------------------------------------------- docker daemon
if step_selected docker-daemon; then
    log "[docker-daemon]"
    changed=0
    if command -v dockerd >/dev/null 2>&1; then
        dockerd --validate --config-file "$H/docker-daemon.json" >/dev/null || die 3 "docker-daemon.json does not validate"
    fi
    install_file "$H/docker-daemon.json" /etc/docker/daemon.json 0644 && changed=1
    install_file "$H/docker-after-wg.conf" /etc/systemd/system/docker.service.d/after-wg.conf 0644 && changed=1
    if (( changed == 1 )); then
        run systemctl daemon-reload
        if systemctl is-active -q docker 2>/dev/null; then
            # reload applies live-restore (and other reloadable options) without stopping containers
            run systemctl reload docker
            running=$(docker ps -q 2>/dev/null | wc -l)
            if (( ALLOW_DOCKER_RESTART == 1 )); then
                log "  restarting dockerd (live-restore keeps $running container(s) running)"
                run systemctl restart docker
            else
                log "  dockerd reloaded; userland-proxy/ip/log-driver/address pools apply after a restart:"
                log "  re-run with --allow-docker-restart in a maintenance window ($running container(s) running)"
            fi
        else
            run systemctl enable --now docker
        fi
    fi
fi

# ---------------------------------------------------------------- journald
if step_selected journald; then
    log "[journald]"
    run install -d -m 2755 -o root -g systemd-journal /var/log/journal
    if install_file "$H/journald-platform.conf" /etc/systemd/journald.conf.d/50-platform.conf 0644; then
        run systemctl restart systemd-journald
    fi
fi

# ---------------------------------------------------------------- sysctl
if step_selected sysctl; then
    log "[sysctl]"
    if install_file "$H/sysctl-platform.conf" /etc/sysctl.d/90-platform.conf 0644; then
        run sysctl -q -p /etc/sysctl.d/90-platform.conf
    fi
fi

# ---------------------------------------------------------------- unattended upgrades
if step_selected unattended; then
    log "[unattended]"
    install_file "$H/apt-unattended-upgrades-platform.conf" /etc/apt/apt.conf.d/52platform-unattended-upgrades 0644 || true
    run systemctl enable --now apt-daily.timer apt-daily-upgrade.timer
fi

# ---------------------------------------------------------------- directories
if step_selected dirs; then
    log "[dirs]"
    run install -d -m 0700 -o root -g root /etc/platform
    run install -d -m 0755 -o root -g root /var/lib/platform
    run install -d -m 0700 -o root -g root /var/lib/platform/releases
    [[ -f /etc/platform/platform.env ]] || log "  NOTE: create /etc/platform/platform.env (root 0600, non-secret compose values incl. PUBLIC_HOST)"
fi

# ---------------------------------------------------------------- deploy user
if step_selected deploy-user; then
    log "[deploy-user]"
    if ! id deploy >/dev/null 2>&1; then
        run useradd --system --user-group --create-home --home-dir /var/lib/platform-deploy --shell /bin/sh deploy
    else
        log "  user deploy exists"
    fi
    # '*' = no valid password, but not a "locked" account (sshd key login keeps working); not in docker.
    run usermod -p '*' deploy
    if id -nG deploy 2>/dev/null | tr ' ' '\n' | grep -qx docker; then run gpasswd -d deploy docker; fi
    if [[ -n $DEPLOY_PUBKEY ]]; then
        [[ -f $DEPLOY_PUBKEY ]] || die 2 "--deploy-pubkey file not found"
        if grep -q 'PRIVATE KEY' "$DEPLOY_PUBKEY"; then die 3 "--deploy-pubkey looks like a PRIVATE key - never copy that to the host"; fi
        command -v ssh-keygen >/dev/null 2>&1 || die 3 "ssh-keygen (openssh-client) is required to check --deploy-pubkey"
        ssh-keygen -l -f "$DEPLOY_PUBKEY" >/dev/null 2>&1 || die 3 "--deploy-pubkey is not a public key"
        [[ $(grep -cv '^\s*$' "$DEPLOY_PUBKEY") == 1 ]] || die 3 "--deploy-pubkey must hold exactly one key"
        key=$(grep -v '^\s*$' "$DEPLOY_PUBKEY" | awk '{print $1" "$2}')
        [[ $key =~ ^(ssh-ed25519|ecdsa-sha2-nistp256|sk-ssh-ed25519@openssh.com)\ [A-Za-z0-9+/=]+$ ]] || die 3 "unsupported key type (use ed25519)"
        printf 'restrict,command="/usr/local/sbin/platform-deploy-gate",from="%s/32" %s github-actions-deploy\n' "$CI_PEER_IP" "$key" \
            | install_rendered /etc/ssh/authorized_keys.d/deploy 0644 || true
        run chown root:root /etc/ssh/authorized_keys.d /etc/ssh/authorized_keys.d/deploy
        run chmod 0755 /etc/ssh/authorized_keys.d
    else
        log "  no --deploy-pubkey given: /etc/ssh/authorized_keys.d/deploy not written"
    fi
fi

# ---------------------------------------------------------------- deploy tools
if step_selected deploy-tools; then
    log "[deploy-tools]"
    run install -d -m 0755 -o root -g root /usr/local/lib/platform-deploy
    for f in lib.sh deploy.sh rollback.sh preflight.sh smoke.sh status.sh manifest.sh; do
        m=0755; [[ $f == lib.sh ]] && m=0644
        install_file "$REPO/infra/deploy/$f" "/usr/local/lib/platform-deploy/$f" "$m" || true
    done
    install_file "$REPO/infra/deploy/ssh-gate.sh" /usr/local/sbin/platform-deploy-gate 0755 || true
    if [[ ! -f /etc/platform/deploy.conf ]]; then
        install_file "$REPO/infra/deploy/deploy.conf.example" /etc/platform/deploy.conf 0600 || true
        log "  NOTE: edit /etc/platform/deploy.conf (IMAGE_PREFIX, REGISTRY_USER) and create the GHCR"
        log "        read-only token file /etc/platform/ghcr-read-token (root 0600) - never on the command line"
    else
        log "  /etc/platform/deploy.conf exists (not overwritten)"
    fi
fi

# ---------------------------------------------------------------- sudoers
if step_selected sudoers; then
    log "[sudoers]"
    visudo -cf "$H/sudoers-platform-deploy" >/dev/null || die 3 "sudoers-platform-deploy does not parse"
    install_file "$H/sudoers-platform-deploy" /etc/sudoers.d/platform-deploy 0440 || true
    [[ $APPLY != 1 ]] || visudo -c >/dev/null || die 3 "visudo -c failed after install - fix /etc/sudoers.d/platform-deploy"
fi

# ---------------------------------------------------------------- host status timer
if step_selected status-timer; then
    log "[status-timer]"
    c=0
    install_file "$H/platform-status.sh" /usr/local/sbin/platform-status 0755 && c=1
    install_file "$H/platform-status.service" /etc/systemd/system/platform-status.service 0644 && c=1
    install_file "$H/platform-status.timer" /etc/systemd/system/platform-status.timer 0644 && c=1
    [[ -f /etc/platform/platform-status.env ]] || { install_file "$H/platform-status.env.example" /etc/platform/platform-status.env 0600 || true; }
    [[ -f /etc/platform/wg-peers.map ]] || { install_file "$H/wg-peers.map.example" /etc/platform/wg-peers.map 0600 || true; }
    (( c == 0 )) || run systemctl daemon-reload
    run systemctl enable --now platform-status.timer
fi

# ---------------------------------------------------------------- wireguard (explicit)
if step_selected wireguard; then
    log "[wireguard]"
    [[ -f /etc/wireguard/wg0.conf ]] || die 3 "/etc/wireguard/wg0.conf missing (owner: infra/wireguard/wg0.conf.example, server key made on the host with wg genkey, never printed)"
    [[ $(stat -c '%u %a' /etc/wireguard/wg0.conf) == "0 600" ]] || die 3 "/etc/wireguard/wg0.conf must be root 0600"
    run systemctl enable --now wg-quick@wg0.service
    log "  add the CI peer ($CI_PEER_IP/32, own key + PresharedKey) - see the runbook"
fi

# ---------------------------------------------------------------- sshd hardening (explicit, reverting)
if step_selected ssh-harden; then
    log "[ssh-harden]"
    [[ -n $ADMIN_USER ]] || die 2 "ssh-harden needs --admin-user <your login>"
    id "$ADMIN_USER" >/dev/null 2>&1 || die 3 "user $ADMIN_USER does not exist"
    home=$(getent passwd "$ADMIN_USER" | cut -d: -f6)
    [[ -s $home/.ssh/authorized_keys ]] || die 3 "$ADMIN_USER has no ~/.ssh/authorized_keys - password login would be the only way in"
    id -nG "$ADMIN_USER" | tr ' ' '\n' | grep -qx sudo || die 3 "$ADMIN_USER is not in group sudo - root login is about to be disabled"
    tmp=$(mktemp)
    sed "s/__ADMIN_USER__/$ADMIN_USER/" "$H/sshd-platform.conf" > "$tmp"
    if install_file "$tmp" /etc/ssh/sshd_config.d/10-platform.conf 0644; then
        if [[ $APPLY == 1 ]] && ! sshd -t; then
            mv -f "/etc/ssh/sshd_config.d/10-platform.conf.platform-bak.$TS" /etc/ssh/sshd_config.d/10-platform.conf 2>/dev/null \
                || rm -f /etc/ssh/sshd_config.d/10-platform.conf
            die 3 "sshd -t failed; drop-in removed"
        fi
        arm_revert ssh-harden "if [ -f /etc/ssh/sshd_config.d/10-platform.conf.platform-bak.$TS ]; then mv -f /etc/ssh/sshd_config.d/10-platform.conf.platform-bak.$TS /etc/ssh/sshd_config.d/10-platform.conf; else rm -f /etc/ssh/sshd_config.d/10-platform.conf; fi
systemctl restart ssh"
        run systemctl restart ssh
        log "  test NOW from a second terminal: ssh $ADMIN_USER@<host> (keep this session open)"
    fi
    rm -f -- "$tmp"
fi

# ---------------------------------------------------------------- sshd on WireGuard only (explicit, reverting)
if step_selected ssh-listen-wg; then
    log "[ssh-listen-wg]"
    (( CONSOLE == 1 )) || die 2 "ssh-listen-wg needs --i-have-console-access (provider console tested)"
    ip -4 addr show dev wg0 2>/dev/null | grep -q "inet $WG_ADDR/" || die 3 "wg0 does not carry $WG_ADDR - bring WireGuard up first"
    if systemctl is-active -q ssh.socket 2>/dev/null; then die 3 "ssh.socket is active (socket activation ignores ListenAddress); switch to ssh.service first"; fi
    tmp=$(mktemp)
    sed "s/__WG_ADDR__/$WG_ADDR/" "$H/sshd-platform-listen-wg.conf" > "$tmp"
    c=0
    install_file "$H/ssh-after-wg.conf" /etc/systemd/system/ssh.service.d/after-wg.conf 0644 && c=1
    install_file "$tmp" /etc/ssh/sshd_config.d/05-platform-listen.conf 0644 && c=1
    rm -f -- "$tmp"
    if (( c == 1 )); then
        if [[ $APPLY == 1 ]] && ! sshd -t; then rm -f /etc/ssh/sshd_config.d/05-platform-listen.conf; die 3 "sshd -t failed; listen drop-in removed"; fi
        arm_revert ssh-listen-wg "rm -f /etc/ssh/sshd_config.d/05-platform-listen.conf
systemctl restart ssh"
        run systemctl daemon-reload
        run systemctl restart ssh
        log "  test NOW over WireGuard: ssh $ADMIN_USER@$WG_ADDR, then --confirm ssh-listen-wg from that session"
    fi
fi

# ---------------------------------------------------------------- nftables (explicit, reverting)
if step_selected nftables; then
    log "[nftables]"
    (( NFT_REVIEWED == 1 && CONSOLE == 1 )) || die 2 "nftables needs --nft-reviewed and --i-have-console-access"
    [[ -n $PUB_IF ]] || PUB_IF=$(ip -o route show default 2>/dev/null | awk '{for (i=1;i<=NF;i++) if ($i=="dev") {print $(i+1); exit}}')
    [[ -n $PUB_IF ]] || die 3 "could not detect the public interface; pass --pub-if"
    tmp=$(mktemp)
    sed -e "s/^define PUB_IF *= *\"eth0\"/define PUB_IF     = \"$PUB_IF\"/" -e "s/^define WG_ADDR *= *10\.66\.0\.1/define WG_ADDR    = $WG_ADDR/" \
        "$H/nftables.conf.example" > "$tmp"
    grep -q "define PUB_IF     = \"$PUB_IF\"" "$tmp" || die 3 "could not set PUB_IF in the nftables file (format changed?)"
    nft -c -f "$tmp" || die 3 "nft -c rejected the rendered file"
    c=0
    install_file "$tmp" /etc/nftables.d/platform.nft 0600 && c=1
    rm -f -- "$tmp"
    # Debian's stock /etc/nftables.conf starts with `flush ruleset`, which also wipes Docker's rules on
    # every reload. Replace it with an include-only file (the original is kept as .platform-bak).
    printf '%s\n' '#!/usr/sbin/nft -f' '# managed by infra/host/bootstrap-debian13.sh - no flush ruleset (Docker rules live here too)' \
        'include "/etc/nftables.d/*.nft"' | install_rendered /etc/nftables.conf 0755 && c=1
    if (( c == 1 )); then
        arm_revert nftables "nft delete table inet platform 2>/dev/null
if [ -f /etc/nftables.conf.platform-bak.$TS ]; then mv -f /etc/nftables.conf.platform-bak.$TS /etc/nftables.conf; fi
mv -f /etc/nftables.d/platform.nft /etc/nftables.d/platform.nft.reverted 2>/dev/null
true"
        run nft -f /etc/nftables.d/platform.nft
        run systemctl enable nftables.service
        log "  input is now default-drop: test SSH over WireGuard and the public site, then --confirm nftables"
    fi
fi

log "done ($([[ $APPLY == 1 ]] && echo applied || echo dry run))"
