# shellcheck shell=bash
# infra/lib/material.sh - generators for the material of infrastructure v2 that never lives in the
# repository: file secrets, the Ed25519 config signing key, the gateway app registry and the local copy
# of the management nginx.conf. Sourced (never executed) by:
#   infra/local/bootstrap.sh   permanent local install (root docker-compose.yml)
#   infra/test/run.sh          v2test runtime tests
#
# Contract for every function here:
#  - never prints a secret value (values go from python3/openssl straight into files);
#  - never overwrites an existing non-empty secret or key (the ensure_* helpers skip them);
#  - writes through a temporary file + mv, with explicit modes, so a failed run leaves no half file;
#  - returns non-zero on failure (callers run with or without `set -e`).
# The caller chooses the directories and is responsible for keeping them outside any git work tree.

# mat_rand_hex [BYTES] - BYTES random bytes as lowercase hex on stdout (default 32 -> 64 characters).
mat_rand_hex() { python3 -c "import secrets,sys; print(secrets.token_hex(int(sys.argv[1])), end='')" "${1:-32}"; }

# mat_fernet - a Fernet key (urlsafe base64 of 32 random bytes, 44 characters) on stdout.
mat_fernet() { python3 -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode(), end='')"; }

# mat_write_secret DIR NAME VALUE - writes one secret file, mode 0444 (every container uid that mounts
# it must read it; keep DIR itself 0700). Replaces an existing file: use the ensure_* helpers to keep
# existing values.
mat_write_secret() {
    local dir=$1 name=$2 value=$3 tmp
    [[ $name =~ ^[a-z0-9_]{1,64}$ ]] || { echo "material: invalid secret name" >&2; return 2; }
    [[ -n $value ]] || { echo "material: empty value for secret $name" >&2; return 2; }
    tmp="$dir/.$name.tmp.$$"
    ( umask 077 && printf '%s' "$value" > "$tmp" ) || { rm -f -- "$tmp"; return 1; }
    if ! { chmod 0444 "$tmp" && mv -f -- "$tmp" "$dir/$name"; }; then
        rm -f -- "$tmp"
        return 1
    fi
}

# mat_ensure_hex_secrets DIR NAME... - 32 random bytes as hex for every NAME without a non-empty file.
mat_ensure_hex_secrets() {
    local dir=$1 n v; shift
    for n in "$@"; do
        [[ -s $dir/$n ]] && continue
        v=$(mat_rand_hex 32) || return 1
        [[ ${#v} == 64 ]] || { echo "material: random generator failed" >&2; return 1; }
        mat_write_secret "$dir" "$n" "$v" || return 1
    done
}

# mat_ensure_fernet_secrets DIR NAME... - a Fernet key for every NAME without a non-empty file.
mat_ensure_fernet_secrets() {
    local dir=$1 n v; shift
    for n in "$@"; do
        [[ -s $dir/$n ]] && continue
        v=$(mat_fernet) || return 1
        [[ ${#v} == 44 ]] || { echo "material: Fernet key generation failed" >&2; return 1; }
        mat_write_secret "$dir" "$n" "$v" || return 1
    done
}

# mat_ensure_fixed_secret DIR NAME VALUE - a fixed placeholder (e.g. an unused tunnel token) if missing.
mat_ensure_fixed_secret() {
    [[ -s $1/$2 ]] || mat_write_secret "$1" "$2" "$3"
}

# mat_gen_signing_key DIR KEY_ID - new Ed25519 config signing key (contract section 5, D4) with openssl:
# DIR/KEY_ID.pem (PKCS#8 PEM, 0600; what panels.waf_panel.keys writes) and DIR/KEY_ID.pub (one line:
# base64 of the raw 32-byte public key, the waf/keys/<id>.pub format). Refuses to overwrite either file.
mat_gen_signing_key() {
    local dir=$1 id=$2 hdr pub
    [[ $id =~ ^[A-Za-z0-9_-]{1,32}$ ]] || { echo "material: key id must match [A-Za-z0-9_-]{1,32}" >&2; return 2; }
    if [[ -e $dir/$id.pem || -e $dir/$id.pub ]]; then
        echo "material: $dir/$id.pem or .pub exists; refusing to overwrite" >&2
        return 1
    fi
    ( umask 077 && openssl genpkey -algorithm ed25519 -out "$dir/.$id.pem.tmp" 2>/dev/null ) \
        || { rm -f -- "$dir/.$id.pem.tmp"; echo "material: openssl genpkey ed25519 failed" >&2; return 1; }
    # SubjectPublicKeyInfo DER of an Ed25519 key = fixed 12-byte header + the 32 raw key bytes.
    hdr=$(openssl pkey -in "$dir/.$id.pem.tmp" -pubout -outform DER 2>/dev/null | head -c 12 | od -An -tx1 | tr -d ' \n')
    pub=$(openssl pkey -in "$dir/.$id.pem.tmp" -pubout -outform DER 2>/dev/null | tail -c 32 | base64 -w0)
    if [[ $hdr != 302a300506032b6570032100 || ${#pub} != 44 ]]; then
        rm -f -- "$dir/.$id.pem.tmp"
        echo "material: unexpected Ed25519 public key encoding" >&2
        return 1
    fi
    chmod 0600 "$dir/.$id.pem.tmp" && mv -f -- "$dir/.$id.pem.tmp" "$dir/$id.pem" || return 1
    printf '%s\n' "$pub" > "$dir/.$id.pub.tmp" && chmod 0644 "$dir/.$id.pub.tmp" \
        && mv -f -- "$dir/.$id.pub.tmp" "$dir/$id.pub"
}

# mat_gen_apps_json SRC OUT HOST... - the app registry SRC (waf/apps/apps.example.json) with the hosts
# of the app `hub` replaced by HOST... (lowercase DNS names); every other app unchanged. Mode 0644.
mat_gen_apps_json() {
    local src=$1 out=$2; shift 2
    python3 - "$src" "$out.tmp" "$@" <<'PY' || { rm -f -- "$out.tmp"; return 1; }
import json, re, sys
src, out, hosts = sys.argv[1], sys.argv[2], sys.argv[3:]
name = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")
if not hosts or not all(name.match(h) for h in hosts):
    sys.exit("apps.json: hub hosts must be lowercase DNS names ([a-z0-9.-])")
doc = json.load(open(src))
hub = [a for a in doc["apps"] if a["id"] == "hub"]
if len(hub) != 1:
    sys.exit("apps.json: expected exactly one app with id 'hub' in " + src)
hub[0]["hosts"] = list(dict.fromkeys(hosts))
json.dump(doc, open(out, "w"), indent=1)
PY
    chmod 0644 "$out.tmp" && mv -f -- "$out.tmp" "$out"
}

# mat_gen_mgmt_conf SRC OUT ADDR NOTE - copy of infra/mgmt/nginx.conf whose ONLY change is one
# `allow ADDR;   # NOTE` line after every `allow 10.66.0.0/24;` (one per server). Locally the browser
# reaches mgmt-gateway through Docker's userland proxy, which presents it as the mgmt-ingress bridge
# gateway (172.30.7.1), not as a WireGuard peer. The diff is checked: exactly one added line per server.
mat_gen_mgmt_conf() {
    local src=$1 out=$2 addr=$3 note=$4 n added
    [[ $addr =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || { echo "material: ADDR must be an IPv4 address" >&2; return 2; }
    [[ $note != *$'\n'* ]] || { echo "material: NOTE must be one line" >&2; return 2; }
    n=$(grep -c -E '^[[:space:]]*allow 10\.66\.0\.0/24;$' "$src") || n=0
    [[ $n -ge 1 ]] || { echo "material: $src has no WireGuard allow line" >&2; return 1; }
    python3 - "$src" "$out.tmp" "$addr" "$note" <<'PY' || { rm -f -- "$out.tmp"; return 1; }
import re, sys
src = open(sys.argv[1]).read()
out = re.sub(r"^([ \t]*)allow 10\.66\.0\.0/24;$",
             lambda m: m.group(0) + "\n" + m.group(1) + "allow " + sys.argv[3] + ";   # " + sys.argv[4],
             src, flags=re.M)
open(sys.argv[2], "w").write(out)
PY
    # diff exits 1 when the files differ (always, here): `|| true` keeps the count under pipefail.
    added=$(diff -- "$src" "$out.tmp" | grep -c '^>' || true)
    if [[ $added != "$n" ]]; then
        rm -f -- "$out.tmp"
        echo "material: mgmt nginx.conf copy: expected exactly $n added allow lines (one per server), got $added" >&2
        return 1
    fi
    chmod 0644 "$out.tmp" && mv -f -- "$out.tmp" "$out"
}

# mat_in_git_tree PATH - true when PATH (or its nearest existing parent) is inside a git work tree.
mat_in_git_tree() {
    local p=$1
    while [[ ! -d $p ]]; do p=$(dirname -- "$p"); done
    command -v git >/dev/null 2>&1 && git -C "$p" rev-parse --is-inside-work-tree >/dev/null 2>&1
}
