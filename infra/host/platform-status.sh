#!/usr/bin/env bash
# PROPOSED — not deployed; see .docs/architecture/INFRA_V2_CONTRACTS.md section 6.
# Host status for infra-status (mounted read-only at /host-status). Run every minute by
# platform-status.timer as root (`wg show` needs CAP_NET_ADMIN) with Group=10001, so the files are
# root:10001 0640 inside a root:10001 0750 directory: readable by the panels uid, nobody else.
#
# Writes three JSON files atomically (temp file in the same directory + rename):
#   wireguard.json  {"generated_at", "peers": [{"name", "public_key", "latest_handshake", "rx", "tx"}]}
#                   from `wg show <if> latest-handshakes` and `wg show <if> transfer` ONLY - never
#                   `wg show <if> dump`, `wg show <if>` or `wg showconf`, which print key material.
#   backups.json    {"generated_at", "backups": [{"database", "file", "size", "mtime"}], "last_restore_test",
#                    "offsite": {...} | null}
#                   names, sizes and times only (stat); backup contents are never opened. "offsite" is an
#                   allow-listed subset of infra/backup status.json (times, ok flags, snapshot id, a short
#                   error code), rebuilt with jq so no other field of that file is ever forwarded.
#   certs.json      {"generated_at", "certs": [{"name", "subject", "not_after"}]}
#                   public certificates (and the client CRL's nextUpdate) only; *.key/*.p12 refused.
#
# Configuration (environment, e.g. EnvironmentFile=/etc/platform/platform-status.env; see
# platform-status.env.example). Every value is validated; nothing is eval'ed or sourced.
set -Eeuo pipefail
umask 0027

STATUS_DIR=${STATUS_DIR:-/var/lib/platform/status}
WG_IF=${WG_IF:-wg0}
PEERS_MAP=${PEERS_MAP:-/etc/platform/wg-peers.map}
# Space-separated database:directory:glob triples.
BACKUP_SOURCES=${BACKUP_SOURCES:-"hub:/var/backups/platform/local:hub_*.dump waf:/var/backups/platform/local:waf_*.dump"}
# Status file written by infra/backup/backup.sh and restore-verify.sh (D10); empty = no off-site section.
BACKUP_STATUS_FILE=${BACKUP_STATUS_FILE:-/var/lib/platform/backup/status.json}
BACKUP_STATUS_MAX_BYTES=${BACKUP_STATUS_MAX_BYTES:-262144}
# mtime of this file = last successful restore test (touch it after scripts/restore_test.sh passes).
RESTORE_TEST_STAMP=${RESTORE_TEST_STAMP:-/var/lib/platform/last_restore_test}
# Space-separated name:path pairs of PUBLIC certificates.
CERT_FILES=${CERT_FILES:-"mgmt-server:/opt/5sim-api/infra/mgmt/tls/server.crt mgmt-client-ca:/opt/5sim-api/infra/mgmt/tls/client-ca.crt"}
# Space-separated name:path pairs of CRLs; reported with not_after = nextUpdate.
CRL_FILES=${CRL_FILES:-"mgmt-client-crl:/opt/5sim-api/infra/mgmt/tls/client-ca.crl"}
MAX_BACKUPS=${MAX_BACKUPS:-200}

NAME_RE='^[A-Za-z0-9._-]{1,64}$'
WG_KEY_RE='^[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=$'
FILE_RE='^[A-Za-z0-9._-]{1,128}$'

log() { echo "platform-status: $*" >&2; }

now=$(date +%s)

# JSON string from arbitrary text: control characters dropped, backslash and quote escaped.
json_str() {
    local s
    s=$(printf '%s' "$1" | LC_ALL=C tr -d '\000-\037\177')
    s=${s//\\/\\\\}
    s=${s//\"/\\\"}
    printf '"%s"' "$s"
}

is_uint() { [[ $1 =~ ^[0-9]{1,19}$ ]]; }

# Atomic write: $1 = target file name in STATUS_DIR, content on stdin.
write_atomic() {
    local target="$STATUS_DIR/$1" tmp
    tmp=$(mktemp "$STATUS_DIR/.$1.XXXXXX")
    if ! cat > "$tmp"; then
        rm -f -- "$tmp"
        return 1
    fi
    chmod 0640 "$tmp"
    mv -f -- "$tmp" "$target"
}

# ------------------------------------------------------------------ wireguard.json
wireguard_json() {
    command -v wg >/dev/null 2>&1 || { log "wg not installed; wireguard.json not updated"; return 1; }
    local hs tr
    # The ONLY two wg invocations in this script.
    hs=$(wg show "$WG_IF" latest-handshakes 2>/dev/null) || { log "wg show $WG_IF failed; wireguard.json not updated"; return 1; }
    tr=$(wg show "$WG_IF" transfer 2>/dev/null) || { log "wg show $WG_IF failed; wireguard.json not updated"; return 1; }

    local -A names=() handshake=() rx=() tx=()
    local key name rest
    if [[ -r $PEERS_MAP ]]; then
        # Lines: "<public key> <name>"; '#' comments and blank lines ignored; invalid lines skipped.
        while read -r key name rest; do
            [[ -z ${key:-} || $key == \#* ]] && continue
            if [[ $key =~ $WG_KEY_RE && ${name:-} =~ $NAME_RE && -z ${rest:-} ]]; then
                names[$key]=$name
            else
                log "ignoring an invalid line in $PEERS_MAP"
            fi
        done < "$PEERS_MAP"
    fi

    local k v1 v2 order=()
    while IFS=$'\t' read -r k v1; do
        [[ $k =~ $WG_KEY_RE ]] && is_uint "${v1:-}" || continue
        handshake[$k]=$v1
        order+=("$k")
    done <<< "$hs"
    while IFS=$'\t' read -r k v1 v2; do
        [[ $k =~ $WG_KEY_RE ]] && is_uint "${v1:-}" && is_uint "${v2:-}" || continue
        rx[$k]=$v1
        tx[$k]=$v2
    done <<< "$tr"

    local first=1 n
    printf '{"generated_at":%s,"peers":[' "$now"
    for k in "${order[@]}"; do
        [[ $first == 1 ]] || printf ','
        first=0
        n=null
        [[ -n ${names[$k]:-} ]] && n="\"${names[$k]}\""
        printf '{"name":%s,"public_key":"%s","latest_handshake":%s,"rx":%s,"tx":%s}' \
            "$n" "$k" "${handshake[$k]}" "${rx[$k]:-0}" "${tx[$k]:-0}"
    done
    printf ']}\n'
}

# ------------------------------------------------------------------ backups.json
backups_json() {
    local first=1 count=0 src db dir glob f base size mtime
    local -a sources=()
    read -r -a sources <<< "$BACKUP_SOURCES"   # word split without pathname expansion
    printf '{"generated_at":%s,"backups":[' "$now"
    for src in "${sources[@]}"; do
        IFS=: read -r db dir glob <<< "$src"
        if [[ ! ${db:-} =~ $NAME_RE || -z ${dir:-} || ${dir:0:1} != / || ! ${glob:-} =~ ^[A-Za-z0-9._*?-]{1,64}$ ]]; then
            log "ignoring an invalid BACKUP_SOURCES entry"
            continue
        fi
        [[ -d $dir ]] || { log "backup directory for $db not found"; continue; }
        shopt -s nullglob
        # Newest first; stat only - the files are never opened.
        while IFS=' ' read -r mtime size base; do
            [[ -n ${base:-} ]] || continue
            [[ $base =~ $FILE_RE ]] && is_uint "$mtime" && is_uint "$size" || continue
            ((count < MAX_BACKUPS)) || break
            [[ $first == 1 ]] || printf ','
            first=0
            count=$((count + 1))
            printf '{"database":"%s","file":"%s","size":%s,"mtime":%s}' "$db" "$base" "$size" "$mtime"
        done < <(for f in "$dir"/$glob; do
                     [[ -f $f && ! -L $f ]] && stat -c '%Y %s %n' -- "$f"
                 done | sed 's#^\([0-9]* [0-9]* \).*/#\1#' | sort -rn)
        shopt -u nullglob
    done
    local restore=null
    if [[ -f $RESTORE_TEST_STAMP ]]; then
        restore=$(stat -c '%Y' -- "$RESTORE_TEST_STAMP")
        is_uint "$restore" || restore=null
    fi
    printf '],"last_restore_test":%s,"offsite":%s}\n' "$restore" "$(offsite_json)"
}

# Allow-listed off-site backup state from infra/backup status.json; "null" when absent or invalid.
offsite_json() {
    local f=$BACKUP_STATUS_FILE size out
    if [[ -z $f ]]; then echo null; return; fi
    if [[ ${f:0:1} != / || ! -f $f || -L $f ]]; then echo null; return; fi
    command -v jq >/dev/null 2>&1 || { log "jq missing: off-site backup status not reported"; echo null; return; }
    size=$(stat -c '%s' -- "$f") || { echo null; return; }
    if ! is_uint "$size" || ((size > BACKUP_STATUS_MAX_BYTES)); then log "backup status file too large"; echo null; return; fi
    # Types are enforced here and again by infra-status; strings are length-capped, error is a short code.
    if ! out=$(jq -c '
        def t: if type == "number" and . >= 0 then floor else null end;
        def d: if type == "number" and . >= 0 then . else null end;
        def b: if type == "boolean" then . else null end;
        def snap: if type == "string" and test("^[0-9a-f]{8,64}$") then . else null end;
        def code: if type == "string" then (gsub("[^A-Za-z0-9 _.:/=-]"; "") | .[0:120]) else null end;
        if type != "object" then null else {
          last_backup_ok: (.last_backup_ok | t),
          last_offsite_ok: (.last_offsite_ok | t),
          last_offsite_snapshot: (.last_offsite_snapshot | snap),
          last_check_ok: (.last_check_ok | t),
          last_restore_ok: (.last_restore.ok | b),
          last_restore_test: (.last_restore_test | t),
          last_restore_duration_s: (.last_restore_duration_s | d),
          last_run_ok: (.last_run.ok | b),
          last_run_finished_at: (.last_run.finished_at | t),
          last_run_error: (.last_run.error | code)
        } end' -- "$f" 2>/dev/null); then
        log "backup status file is not valid JSON"
        echo null
        return
    fi
    printf '%s' "${out:-null}"
}

# ------------------------------------------------------------------ certs.json
to_epoch() { date -u -d "$1" +%s 2>/dev/null; }

certs_json() {
    local first=1 entry name path subject end epoch
    local -a entries=()
    read -r -a entries <<< "$CERT_FILES $CRL_FILES"   # no pathname expansion
    printf '{"generated_at":%s,"certs":[' "$now"
    for entry in "${entries[@]}"; do
        name=${entry%%:*}
        path=${entry#*:}
        [[ $name =~ $NAME_RE && ${path:0:1} == / ]] || { log "ignoring an invalid certificate entry"; continue; }
        case "$path" in
            *.key | *.p12 | *.pfx | *private*) log "refusing $name: looks like private key material"; continue ;;
        esac
        [[ -f $path && ! -L $path ]] || { log "certificate file for $name not found"; continue; }
        if [[ " $CRL_FILES " == *" $entry "* ]]; then
            subject=$(openssl crl -in "$path" -noout -issuer -nameopt RFC2253 2>/dev/null | sed 's/^issuer=//') || continue
            end=$(openssl crl -in "$path" -noout -nextupdate 2>/dev/null | sed 's/^nextUpdate=//') || continue
        else
            subject=$(openssl x509 -in "$path" -noout -subject -nameopt RFC2253 2>/dev/null | sed 's/^subject=//') || continue
            end=$(openssl x509 -in "$path" -noout -enddate 2>/dev/null | sed 's/^notAfter=//') || continue
        fi
        epoch=$(to_epoch "$end") || { log "unreadable expiry for $name"; continue; }
        is_uint "$epoch" || continue
        [[ $first == 1 ]] || printf ','
        first=0
        printf '{"name":"%s","subject":%s,"not_after":%s}' "$name" "$(json_str "$subject")" "$epoch"
    done
    printf ']}\n'
}

main() {
    [[ -d $STATUS_DIR ]] || { log "$STATUS_DIR missing (systemd StateDirectory creates it)"; exit 1; }
    local rc=0 out
    # Each file independently: a failing source leaves its previous file (and generated_at) in place,
    # so the panel shows the data as stale instead of empty.
    if out=$(wireguard_json); then write_atomic wireguard.json <<< "$out" || rc=1; else rc=1; fi
    if out=$(backups_json); then write_atomic backups.json <<< "$out" || rc=1; else rc=1; fi
    if out=$(certs_json); then write_atomic certs.json <<< "$out" || rc=1; else rc=1; fi
    exit "$rc"
}

main "$@"
