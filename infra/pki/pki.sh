#!/usr/bin/env bash
# PROPOSED — not deployed; see infra/pki/README.md, INFRA_V2.md section 3 (H5) and
# INFRA_V2_CONTRACTS.md section 7 (D3).
#
# Owner-run private PKI for the management plane (bash + openssl >= 3.0). Two offline CAs:
#   server CA  - signs the mgmt-gateway TLS certificate; nameConstraints critical, permitted .internal
#                (IP addresses excluded), EKU serverAuth; installed in the owner's device trust stores.
#   client CA  - signs one certificate per device for mTLS; EKU clientAuth; trusted ONLY by
#                mgmt-gateway (ssl_client_certificate), never installed in a device trust store.
#
# Usage (run on the offline/CA machine unless noted):
#   pki.sh init-server-ca                 create the server CA (key passphrase prompted)
#   pki.sh init-client-ca                 create the client CA and its first (empty) CRL
#   pki.sh server-cert                    key + certificate for waf/infra/hub-admin.internal
#   pki.sh server-csr DIR                 (on the host) key + CSR in DIR; the key never leaves the host
#   pki.sh server-sign CSR                sign a CSR from server-csr (SANs come from this script, not the CSR)
#   pki.sh client-cert NAME [--legacy]    device certificate, exported as NAME.p12 (passphrase prompted)
#   pki.sh revoke NAME                    revoke the device certificate(s) with CN=NAME, then new CRL
#   pki.sh crl                            regenerate the client CRL (before it expires)
#   pki.sh export-mgmt DIR                copy server.crt, server.key, client-ca.crt, client-ca.crl to DIR
#   pki.sh list                           issued client certificates (serial, status, CN, expiry)
#
# Output directory: $PKI_DIR (default ~/platform-pki). Refused inside any git work tree so keys can
# never land in the repository. umask 077: directories 0700, files 0600.
# Every passphrase is asked by openssl on the terminal; none is ever accepted as an argument or
# environment variable, and this script never prints key material.
set -Eeuo pipefail
umask 077

PKI_DIR=${PKI_DIR:-"$HOME/platform-pki"}
SERVER_NAMES=(waf.internal infra.internal hub-admin.internal grafana.internal)
CA_DAYS=${CA_DAYS:-3650}          # 10 years; the keys stay offline
LEAF_DAYS=${LEAF_DAYS:-397}       # stays under the 398/825-day limits browsers and Apple apply
CRL_DAYS=${CRL_DAYS:-180}         # nginx rejects ALL clients once the CRL expires: renew before

die() { echo "pki.sh: $*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || die "$1 not found"; }

guard_dir() {
    need openssl
    openssl version | grep -Eq '^OpenSSL 3\.' || die "OpenSSL 3.x required (found: $(openssl version))"
    in_git_tree "$PKI_DIR" && die "PKI_DIR=$PKI_DIR is inside a git work tree; choose a directory outside any repository"
    mkdir -p "$PKI_DIR"
    chmod 700 "$PKI_DIR"
}

# True when $1 (or, if it does not exist yet, its nearest existing parent) is inside a git work tree.
# Checked BEFORE anything is created, so a refused directory is never even made.
in_git_tree() {
    local p=$1
    while [[ ! -d $p ]]; do p=$(dirname -- "$p"); done
    command -v git >/dev/null 2>&1 && git -C "$p" rev-parse --is-inside-work-tree >/dev/null 2>&1
}

# Writes an `openssl ca` configuration for one CA directory.
write_ca_conf() {
    local dir=$1 md=$2
    cat > "$dir/ca.cnf" <<EOF
[ ca ]
default_ca = this_ca

[ this_ca ]
dir               = $dir
database          = \$dir/index.txt
new_certs_dir     = \$dir/newcerts
certificate       = \$dir/ca.crt
private_key       = \$dir/private/ca.key
crlnumber         = \$dir/crlnumber
rand_serial       = yes
default_md        = $md
default_days      = $LEAF_DAYS
default_crl_days  = $CRL_DAYS
policy            = policy_cn
unique_subject    = no
copy_extensions   = none
email_in_dn       = no
name_opt          = ca_default
cert_opt          = ca_default
preserve          = no

[ policy_cn ]
commonName        = supplied
organizationName  = optional

[ req ]
distinguished_name = req_dn
prompt             = no
[ req_dn ]
CN = unused

[ v3_server_ca ]
basicConstraints       = critical, CA:TRUE, pathlen:0
keyUsage               = critical, keyCertSign, cRLSign
extendedKeyUsage       = serverAuth
subjectKeyIdentifier   = hash
# Only *.internal names; no IP addresses at all (a leaked CA cannot intercept other traffic).
nameConstraints        = critical, permitted;DNS:.internal, excluded;IP:0.0.0.0/0.0.0.0, excluded;IP:0:0:0:0:0:0:0:0/0:0:0:0:0:0:0:0

[ v3_client_ca ]
basicConstraints       = critical, CA:TRUE, pathlen:0
keyUsage               = critical, keyCertSign, cRLSign
extendedKeyUsage       = clientAuth
subjectKeyIdentifier   = hash

[ v3_server_leaf ]
basicConstraints       = critical, CA:FALSE
keyUsage               = critical, digitalSignature
extendedKeyUsage       = serverAuth
subjectKeyIdentifier   = hash
authorityKeyIdentifier = keyid
subjectAltName         = @server_sans

[ v3_client_leaf ]
basicConstraints       = critical, CA:FALSE
keyUsage               = critical, digitalSignature
extendedKeyUsage       = clientAuth
subjectKeyIdentifier   = hash
authorityKeyIdentifier = keyid

[ crl_ext ]
authorityKeyIdentifier = keyid

[ server_sans ]
EOF
    local i=1 n
    for n in "${SERVER_NAMES[@]}"; do
        echo "DNS.$i = $n" >> "$dir/ca.cnf"
        i=$((i + 1))
    done
}

init_ca() {
    local kind=$1 cn=$2 ext=$3
    guard_dir
    local dir="$PKI_DIR/$kind-ca"
    [[ -e "$dir/ca.crt" ]] && die "$dir/ca.crt exists; refusing to overwrite a CA"
    mkdir -p "$dir/private" "$dir/newcerts" "$dir/issued"
    chmod 700 "$dir" "$dir/private" "$dir/newcerts" "$dir/issued"
    : > "$dir/index.txt"
    echo 1000 > "$dir/crlnumber"
    write_ca_conf "$dir" sha384
    echo "Creating the $kind CA key (P-384, AES-256 encrypted). Choose a strong passphrase and keep it offline."
    openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-384 -aes-256-cbc -out "$dir/private/ca.key"
    chmod 600 "$dir/private/ca.key"
    echo "Self-signing the $kind CA certificate (enter the CA passphrase)."
    openssl req -new -x509 -config "$dir/ca.cnf" -key "$dir/private/ca.key" -sha384 \
        -days "$CA_DAYS" -subj "/CN=$cn" -extensions "$ext" -out "$dir/ca.crt"
    chmod 600 "$dir/ca.crt"
    openssl x509 -in "$dir/ca.crt" -noout -subject -enddate
}

cmd_init_server_ca() { init_ca server "Platform Internal Server CA" v3_server_ca; }

cmd_init_client_ca() {
    init_ca client "Platform Management Client CA" v3_client_ca
    cmd_crl
}

server_ca_dir() {
    local d="$PKI_DIR/server-ca"
    [[ -f "$d/ca.crt" ]] || die "no server CA in $d (run init-server-ca)"
    printf '%s' "$d"
}

client_ca_dir() {
    local d="$PKI_DIR/client-ca"
    [[ -f "$d/ca.crt" ]] || die "no client CA in $d (run init-client-ca)"
    printf '%s' "$d"
}

# Signs CSR $1 with the server CA into $2 and verifies the chain and name constraints.
sign_server() {
    local csr=$1 out=$2 ca
    ca=$(server_ca_dir)
    echo "Signing the server certificate (enter the server CA passphrase)."
    openssl ca -batch -config "$ca/ca.cnf" -extensions v3_server_leaf -days "$LEAF_DAYS" \
        -subj "/CN=${SERVER_NAMES[0]}" -notext -in "$csr" -out "$out"
    chmod 600 "$out"
    openssl verify -x509_strict -purpose sslserver -CAfile "$ca/ca.crt" "$out"
    openssl x509 -in "$out" -noout -subject -enddate -ext subjectAltName
}

cmd_server_cert() {
    guard_dir
    server_ca_dir >/dev/null   # fail before creating a key when there is no CA
    local dir="$PKI_DIR/mgmt-server"
    mkdir -p "$dir"
    chmod 700 "$dir"
    [[ -e "$dir/server.key" ]] && die "$dir/server.key exists; move it away first to rotate"
    openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$dir/server.key"
    chmod 600 "$dir/server.key"
    openssl req -new -key "$dir/server.key" -subj "/CN=${SERVER_NAMES[0]}" -out "$dir/server.csr"
    sign_server "$dir/server.csr" "$dir/server.crt"
}

# Runs on the HOST: the server key is created there and never leaves it.
cmd_server_csr() {
    local dir=${1:?usage: server-csr DIR}
    need openssl
    if in_git_tree "$dir"; then
        case "$dir" in
            infra/mgmt/tls | */infra/mgmt/tls | infra/mgmt/tls/ | */infra/mgmt/tls/) ;;  # gitignored deployment dir
            *) die "$dir is inside a git work tree (only infra/mgmt/tls is allowed)" ;;
        esac
    fi
    mkdir -p "$dir"
    chmod 700 "$dir"
    [[ -e "$dir/server.key" ]] && die "$dir/server.key exists; move it away first to rotate"
    openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$dir/server.key"
    chmod 600 "$dir/server.key"
    openssl req -new -key "$dir/server.key" -subj "/CN=${SERVER_NAMES[0]}" -out "$dir/server.csr"
    echo "Copy $dir/server.csr (public) to the CA machine and run: pki.sh server-sign server.csr"
}

cmd_server_sign() {
    local csr=${1:?usage: server-sign CSR}
    guard_dir
    [[ -f "$csr" ]] || die "CSR $csr not found"
    openssl req -in "$csr" -noout -verify >/dev/null 2>&1 || die "CSR signature does not verify"
    mkdir -p "$PKI_DIR/mgmt-server"
    sign_server "$csr" "$PKI_DIR/mgmt-server/server.crt"
}

valid_name() {
    [[ $1 =~ ^[a-z0-9][a-z0-9-]{1,62}$ ]] || die "NAME must match ^[a-z0-9][a-z0-9-]{1,62}$ (it becomes the certificate CN)"
}

cmd_client_cert() {
    local name=${1:?usage: client-cert NAME [--legacy]} legacy=${2:-}
    valid_name "$name"
    guard_dir
    local ca work out
    ca=$(client_ca_dir)
    out="$PKI_DIR/clients"
    mkdir -p "$out"
    chmod 700 "$out"
    [[ -e "$out/$name.p12" ]] && die "$out/$name.p12 exists; revoke or move it first"
    work=$(mktemp -d "$PKI_DIR/.work.XXXXXX")
    # The unencrypted device key exists only in this 0700 directory until it is wrapped in the p12.
    trap 'rm -rf -- "$work"' EXIT
    openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$work/key.pem"
    openssl req -new -key "$work/key.pem" -subj "/CN=$name" -out "$work/req.csr"
    echo "Signing the device certificate for $name (enter the client CA passphrase)."
    openssl ca -batch -config "$ca/ca.cnf" -extensions v3_client_leaf -days "$LEAF_DAYS" \
        -subj "/CN=$name" -notext -in "$work/req.csr" -out "$work/cert.pem"
    openssl verify -x509_strict -purpose sslclient -CAfile "$ca/ca.crt" "$work/cert.pem"
    local serial
    serial=$(openssl x509 -in "$work/cert.pem" -noout -serial | cut -d= -f2)
    cp "$work/cert.pem" "$ca/issued/$name-$serial.crt"
    local -a pbe=()
    if [[ $legacy == --legacy ]]; then
        # Older macOS/iOS/Android key stores cannot read OpenSSL 3's default AES-256/PBKDF2 PKCS#12.
        pbe=(-certpbe PBE-SHA1-3DES -keypbe PBE-SHA1-3DES -macalg sha1)
    elif [[ -n $legacy ]]; then
        die "unknown option $legacy"
    fi
    echo "Choose the PKCS#12 export passphrase (asked twice; give it to the device user separately)."
    openssl pkcs12 -export "${pbe[@]}" -name "$name" -inkey "$work/key.pem" -in "$work/cert.pem" \
        -out "$out/$name.p12"
    chmod 600 "$out/$name.p12"
    rm -rf -- "$work"
    trap - EXIT
    echo "Wrote $out/$name.p12 (serial $serial). Import it on the device, then delete the file."
}

cmd_revoke() {
    local name=${1:?usage: revoke NAME}
    valid_name "$name"
    guard_dir
    local ca found=0 f
    ca=$(client_ca_dir)
    shopt -s nullglob
    for f in "$ca"/issued/"$name"-*.crt; do
        local serial
        serial=$(openssl x509 -in "$f" -noout -serial | cut -d= -f2)
        if awk -F'\t' -v s="$serial" '$1 == "V" && toupper($4) == toupper(s) { found = 1 } END { exit !found }' "$ca/index.txt"; then
            echo "Revoking $name serial $serial (enter the client CA passphrase)."
            openssl ca -config "$ca/ca.cnf" -revoke "$f" -crl_reason keyCompromise
            found=1
        fi
    done
    [[ $found == 1 ]] || die "no valid certificate with CN=$name"
    cmd_crl
    echo "Copy the new client-ca.crl to infra/mgmt/tls/ on the host and reload mgmt-gateway (owner step)."
}

cmd_crl() {
    guard_dir
    local ca
    ca=$(client_ca_dir)
    echo "Generating the client CRL, valid $CRL_DAYS days (enter the client CA passphrase)."
    openssl ca -gencrl -config "$ca/ca.cnf" -crlexts crl_ext -out "$ca/client-ca.crl"
    chmod 600 "$ca/client-ca.crl"
    openssl crl -in "$ca/client-ca.crl" -noout -lastupdate -nextupdate
}

cmd_export_mgmt() {
    local dest=${1:?usage: export-mgmt DIR}
    guard_dir
    local sca cca srv="$PKI_DIR/mgmt-server"
    sca=$(server_ca_dir)
    cca=$(client_ca_dir)
    [[ -f "$srv/server.crt" ]] || die "no server certificate (run server-cert or server-sign)"
    mkdir -p "$dest"
    chmod 755 "$dest"   # nginx (uid 65534) must traverse it; the key inside stays 0600/0400
    install -m 0644 "$srv/server.crt" "$dest/server.crt"
    install -m 0644 "$cca/ca.crt" "$dest/client-ca.crt"
    install -m 0644 "$cca/client-ca.crl" "$dest/client-ca.crl"
    install -m 0644 "$sca/ca.crt" "$dest/server-ca.crt"   # for device trust stores, not used by nginx
    if [[ -f "$srv/server.key" ]]; then
        install -m 0600 "$srv/server.key" "$dest/server.key"
    else
        echo "Note: no server.key here (CSR flow) - it already lives on the host."
    fi
    cat <<EOF
Exported to $dest. On the host (owner, root):
  chown 65534:65534 infra/mgmt/tls/server.key && chmod 0400 infra/mgmt/tls/server.key
  chmod 0755 infra/mgmt/tls        # nginx (uid 65534) must traverse the bind-mounted directory
Then validate inside the image before reloading: openresty -t (see infra/pki/README.md).
EOF
}

cmd_list() {
    guard_dir
    local ca
    ca=$(client_ca_dir)
    # index.txt: status, expiry, revocation, serial, file, DN - public metadata only.
    awk -F'\t' '{ printf "%s  %s  expires %s  %s\n", $1, $4, $2, $6 }' "$ca/index.txt"
}

main() {
    local cmd=${1:-}
    shift || true
    case "$cmd" in
        init-server-ca) cmd_init_server_ca "$@" ;;
        init-client-ca) cmd_init_client_ca "$@" ;;
        server-cert)    cmd_server_cert "$@" ;;
        server-csr)     cmd_server_csr "$@" ;;
        server-sign)    cmd_server_sign "$@" ;;
        client-cert)    cmd_client_cert "$@" ;;
        revoke)         cmd_revoke "$@" ;;
        crl)            cmd_crl "$@" ;;
        export-mgmt)    cmd_export_mgmt "$@" ;;
        list)           cmd_list "$@" ;;
        *) sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'; [[ -z $cmd ]] || exit 2 ;;
    esac
}

main "$@"
