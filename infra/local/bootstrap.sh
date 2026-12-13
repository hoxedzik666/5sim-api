#!/usr/bin/env bash
# infra/local/bootstrap.sh - one-time material for the LOCAL platform stack (root docker-compose.yml).
#
#   bash infra/local/bootstrap.sh              create whatever is missing, then print the next steps
#   bash infra/local/bootstrap.sh --refresh    also regenerate the files derived from the repository
#                                              (apps.json, mgmt-nginx.conf); secrets, PKI, keys are kept
#   bash infra/local/bootstrap.sh --renew-crl  new client CRL (valid 180 days) into tls/, then run
#                                              `docker compose restart mgmt-gateway` - nginx rejects
#                                              EVERY client certificate once the CRL has expired
#   bash infra/local/bootstrap.sh --help
#
# Idempotent: existing secrets, keys and PKI are never overwritten; a second run only fills gaps.
# Writes ONLY into $PLATFORM_LOCAL_DIR (default ~/.local/share/5sim-platform, mode 0700; refused inside
# any git work tree, so never inside this repository):
#   secrets/<name>       one random value per Compose file secret (0444 files in a 0700 directory),
#                        except the hub DB/Redis passwords: those stay in the root .env, which this
#                        script never reads
#   keys/<id>.pem|.pub   Ed25519 config signing key (copy in secrets/waf_config_signing_key, D4)
#   gw-keys/             public key, keys.list and min_serial for both gateways
#   pki/, pki-pass       local CAs made by infra/pki/pki.sh (server CA name-constrained to .internal,
#                        separate client CA), server certificate for the .internal names, client
#                        certificate owner-local.p12; pki-pass (0600) is the random passphrase of the CA
#                        keys and of the .p12 (you need it once, to import the .p12)
#   tls/                 what mgmt-gateway mounts: server.crt/.key, client-ca.crt/.crl, server-ca.crt
#   apps.json            waf/apps/apps.example.json with PUBLIC_HOST and shop.localhost for the shop
#   mgmt-nginx.conf      infra/mgmt/nginx.conf + one `allow 172.30.7.1;` per server (Docker userland proxy)
#   created-by-infra-local-bootstrap.sh.env
#                        non-secret Compose values (PLATFORM_LOCAL_DIR, WAF_KEY_ID), written LAST: the
#                        root docker-compose.yml refuses to load without it
# Needs bash, python3, openssl 3 and git. No Docker, no root, no network. Prints no secret values.
# This is the LOCAL install. Production (tunnel, WireGuard, offline PKI) is the owner runbook in
# infra/README.md.
set -Eeuo pipefail
umask 077

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd -P)
# shellcheck source=infra/lib/material.sh
. "$REPO/infra/lib/material.sh"

ENV_NAME=created-by-infra-local-bootstrap.sh.env
CLIENT_NAME=owner-local
KEY_ID_DEFAULT=local1
MGMT_NAMES=(waf.internal infra.internal hub-admin.internal)
HEX_SECRETS=(waf_db_password waf_panel_db_password waf_publisher_db_password event_sink_db_password
             infra_admin_db_password waf_redis_gateway_password waf_redis_mgmtgw_password
             waf_redis_publisher_password waf_redis_panel_password waf_redis_sink_password
             waf_panel_secret_key infra_admin_secret_key infra_status_token)
FERNET_SECRETS=(waf_panel_fernet_key infra_admin_fernet_key)

die() { printf 'bootstrap: %s\n' "$*" >&2; exit 1; }
say() { printf '%s\n' "$*"; }
trap 'die "failed at line $LINENO; nothing existing was overwritten - fix the cause and run again"' ERR

usage() { sed -n '2,/^set -Eeuo/p' "${BASH_SOURCE[0]}" | sed '$d; s/^# \{0,1\}//'; }

# ------------------------------------------------------------------ settings and the target directory
resolve_settings() {
    local need
    for need in python3 openssl git realpath; do
        command -v "$need" >/dev/null 2>&1 || die "$need not found"
    done
    openssl version | grep -Eq '^OpenSSL 3\.' || die "OpenSSL 3.x required"

    local raw=${PLATFORM_LOCAL_DIR:-$HOME/.local/share/5sim-platform}
    [[ $raw == /* ]] || die "PLATFORM_LOCAL_DIR must be an absolute path"
    DIR=$(realpath -m -- "$raw")
    # The path is interpolated into Compose files: keep it to a boring character set.
    [[ $DIR =~ ^/[A-Za-z0-9._/-]+$ ]] || die "PLATFORM_LOCAL_DIR may contain only [A-Za-z0-9._/-]"
    case $DIR in "$REPO" | "$REPO"/*) die "PLATFORM_LOCAL_DIR ($DIR) is inside the repository; choose a directory outside" ;; esac
    mat_in_git_tree "$DIR" && die "PLATFORM_LOCAL_DIR ($DIR) is inside a git work tree; choose a directory outside"
    if [[ -e $DIR ]]; then
        [[ -d $DIR && ! -L $raw ]] || die "$DIR exists and is not a plain directory"
        [[ $(stat -c %u -- "$DIR") == "$(id -u)" ]] || die "$DIR is not owned by $(id -un)"
    fi

    PUBLIC_HOST=${PUBLIC_HOST:-$(sed -n 's/^PUBLIC_HOST=//p' "$REPO/infra/local/compose.env" | tail -n 1)}
    PUBLIC_HOST=${PUBLIC_HOST:-shop.local}
    [[ $PUBLIC_HOST =~ ^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$ ]] || die "PUBLIC_HOST must be a lowercase DNS name"
    SHOP_PORT=$(sed -n 's/^SHOP_PORT=//p' "$REPO/infra/local/compose.env" | tail -n 1)
    SHOP_PORT=${SHOP_PORT:-8080}

    KEY_ID=$KEY_ID_DEFAULT
    if [[ -s $DIR/$ENV_NAME ]]; then
        local k; k=$(sed -n 's/^WAF_KEY_ID=//p' "$DIR/$ENV_NAME" | tail -n 1)
        [[ -n $k ]] && KEY_ID=$k
    fi
    [[ $KEY_ID =~ ^[A-Za-z0-9_-]{1,32}$ ]] || die "invalid WAF_KEY_ID in $DIR/$ENV_NAME"
}

make_dirs() {
    install -d -m 0700 "$DIR" "$DIR/secrets" "$DIR/keys" "$DIR/run"
    # Mounted as directories: the container users (nobody / uid 65534) must traverse and read them.
    # The 0700 parent keeps every other user on this machine out.
    install -d -m 0755 "$DIR/gw-keys"
}

# ------------------------------------------------------------------ secrets
ensure_secrets() {
    mat_ensure_hex_secrets "$DIR/secrets" "${HEX_SECRETS[@]}"
    mat_ensure_fernet_secrets "$DIR/secrets" "${FERNET_SECRETS[@]}"
    mat_ensure_fixed_secret "$DIR/secrets" tunnel_token "local-unused-cloudflared-disabled"
}

# ------------------------------------------------------------------ config signing key (D4)
ensure_signing_key() {
    local pem="$DIR/keys/$KEY_ID.pem" sec="$DIR/secrets/waf_config_signing_key"
    if [[ ! -s $pem ]]; then
        [[ -e $sec ]] && die "secrets/waf_config_signing_key exists without keys/$KEY_ID.pem; refusing to guess which key is current (move one away)"
        mat_gen_signing_key "$DIR/keys" "$KEY_ID"
    fi
    [[ -s $sec ]] || install -m 0444 "$pem" "$sec"
    cmp -s "$pem" "$sec" || die "secrets/waf_config_signing_key differs from keys/$KEY_ID.pem"
    [[ -s $DIR/gw-keys/$KEY_ID.pub ]] || install -m 0644 "$DIR/keys/$KEY_ID.pub" "$DIR/gw-keys/$KEY_ID.pub"
    if [[ ! -s $DIR/gw-keys/keys.list ]]; then
        printf '%s\n' "$KEY_ID" > "$DIR/gw-keys/keys.list"
        chmod 0644 "$DIR/gw-keys/keys.list"
    fi
    if [[ ! -s $DIR/gw-keys/min_serial ]]; then
        printf '0\n' > "$DIR/gw-keys/min_serial"
        chmod 0644 "$DIR/gw-keys/min_serial"
    fi
}

# ------------------------------------------------------------------ PKI (infra/pki/pki.sh, D3)
# pki.sh accepts passphrases only on a terminal; infra/test/pki_feed.py answers its prompts on a pty
# with the passphrase from pki-pass and redacts it from the log.
pki() {
    local log="$DIR/run/pki-$1.log"
    if ! PKI_DIR="$DIR/pki" V2TEST_PKI_PASS_FILE="$DIR/pki-pass" \
            python3 "$REPO/infra/test/pki_feed.py" bash "$REPO/infra/pki/pki.sh" "$@" > "$log" 2>&1; then
        tail -n 15 -- "$log" >&2
        die "pki.sh $* failed (log: $log)"
    fi
}

ensure_pki() {
    if [[ ! -s $DIR/pki-pass ]]; then
        local v; v=$(mat_rand_hex 24)
        [[ ${#v} == 48 ]] || die "random generator failed"
        printf '%s' "$v" > "$DIR/pki-pass"
        chmod 0600 "$DIR/pki-pass"
    fi
    [[ -f $DIR/pki/server-ca/ca.crt ]] || pki init-server-ca
    [[ -f $DIR/pki/client-ca/ca.crt ]] || pki init-client-ca
    [[ -f $DIR/pki/client-ca/client-ca.crl ]] || pki crl
    [[ -f $DIR/pki/mgmt-server/server.crt ]] || pki server-cert
    [[ -f $DIR/pki/clients/$CLIENT_NAME.p12 ]] || pki client-cert "$CLIENT_NAME"
    if [[ ! -s $DIR/tls/server.crt || ! -s $DIR/tls/server.key || ! -s $DIR/tls/client-ca.crl ]]; then
        pki export-mgmt "$DIR/tls"
    fi
    # nginx runs as nobody (65534) and must read server.key. Locally the key is world-readable INSIDE
    # tls/, whose parent ($DIR, 0700) keeps other host users out; no root needed for a chown.
    chmod 0755 "$DIR/tls"
    chmod 0644 "$DIR/tls/server.crt" "$DIR/tls/client-ca.crt" "$DIR/tls/client-ca.crl" "$DIR/tls/server-ca.crt"
    chmod 0444 "$DIR/tls/server.key"
}

cmd_renew_crl() {
    [[ -f $DIR/pki/client-ca/ca.crt && -s $DIR/pki-pass ]] || die "no local client CA in $DIR/pki (run bootstrap.sh first)"
    pki crl
    install -m 0644 "$DIR/pki/client-ca/client-ca.crl" "$DIR/tls/client-ca.crl"
    say "New CRL in $DIR/tls/client-ca.crl, valid until: $(openssl crl -in "$DIR/tls/client-ca.crl" -noout -nextupdate | cut -d= -f2)"
    say "Apply it: docker compose restart mgmt-gateway   (repository root)"
}

# ------------------------------------------------------------------ files derived from the repository
gen_apps() { mat_gen_apps_json "$REPO/waf/apps/apps.example.json" "$1" "$PUBLIC_HOST" shop.local shop.localhost; }
gen_mgmt() {
    mat_gen_mgmt_conf "$REPO/infra/mgmt/nginx.conf" "$1" 172.30.7.1 \
        "local install only: browser via Docker's userland proxy (infra/local/bootstrap.sh)"
}

ensure_derived() {
    local refresh=$1 f stale=""
    for f in apps.json mgmt-nginx.conf; do
        local gen=gen_apps; [[ $f == mgmt-nginx.conf ]] && gen=gen_mgmt
        if [[ $refresh == 1 || ! -s $DIR/$f ]]; then
            "$gen" "$DIR/$f"
        else
            "$gen" "$DIR/run/$f.check"
            cmp -s "$DIR/run/$f.check" "$DIR/$f" || stale+=" $f"
            rm -f -- "$DIR/run/$f.check"
        fi
    done
    [[ -z $stale ]] || say "NOTE:$stale differ from what the repository would generate now; run with --refresh to update, then docker compose up -d"
}

write_env() {
    local f="$DIR/$ENV_NAME"
    {
        printf '# Written by infra/local/bootstrap.sh - non-secret values for the root docker-compose.yml.\n'
        printf '# Do not edit; delete it and run bootstrap.sh again to rewrite it.\n'
        printf 'PLATFORM_LOCAL_DIR=%s\n' "$DIR"
        printf 'WAF_KEY_ID=%s\n' "$KEY_ID"
    } > "$f.tmp"
    chmod 0600 "$f.tmp"
    mv -f -- "$f.tmp" "$f"
}

summary() {
    local crl_until; crl_until=$(openssl crl -in "$DIR/tls/client-ca.crl" -noout -nextupdate | cut -d= -f2)
    cat <<EOF

Bootstrap complete: $DIR

1. Host names (once, as root - this script does not run sudo). Add this line to /etc/hosts:
     127.0.0.1 ${MGMT_NAMES[*]}
     192.168.2.207 5sim.home.arpa admin.5sim.home.arpa

2. Build and start (repository root):
     docker compose build --no-cache && docker compose up -d
     docker compose ps            # migrate and panels-migrate: exited (0); everything else healthy

3. Shop through the WAF (monitor mode):
     https://$PUBLIC_HOST/   (LAN gateway on 192.168.2.207:443; normal entry point)
     http://shop.localhost:$SHOP_PORT/      (loopback-only direct WAF diagnostic endpoint)

4. Panels (https on 127.0.0.1:443 for *.internal; admin.5sim.home.arpa on LAN):
     https://waf.internal/   https://infra.internal/   https://hub-admin.internal/   https://admin.5sim.home.arpa/
     The management panels and admin.5sim.home.arpa require a client certificate; 5sim.home.arpa does not.
   Import into the browser first:
     a) trust the local server CA (name-constrained to .internal):  $DIR/tls/server-ca.crt
        Firefox: Settings > Privacy & Security > Certificates > View Certificates > Authorities > Import
                 (tick "trust this CA to identify websites")
        Chromium/Chrome: Settings > Privacy and security > Security > Manage certificates >
                 Authorities (Trusted certificates) > Import
     b) your client certificate (PKCS#12):  $DIR/pki/clients/$CLIENT_NAME.p12
        Firefox: same dialog > Your Certificates > Import;  Chromium: Manage certificates > Your certificates > Import
        The import passphrase is in $DIR/pki-pass  (show it only when importing: cat "$DIR/pki-pass")
   The client CRL is valid until $crl_until; renew before then: bash infra/local/bootstrap.sh --renew-crl

5. First owner of each new panel (one-time code for the /setup wizard in the browser):
     docker compose exec waf-panel python -m panels.waf_panel.cli setup-code
     docker compose exec infra-admin python -m panels.infra_admin.cli setup-code
   The hub admin keeps its existing users (real database volume).
EOF
}

main() {
    local mode=${1:-}
    case $mode in
        "" | --refresh | --renew-crl) ;;
        -h | --help) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
    resolve_settings
    if [[ $mode == --renew-crl ]]; then
        cmd_renew_crl
        return
    fi
    make_dirs
    ensure_secrets
    ensure_signing_key
    ensure_pki
    ensure_derived "$([[ $mode == --refresh ]] && echo 1 || echo 0)"
    write_env
    summary
}

main "$@"
