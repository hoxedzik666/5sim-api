#!/usr/bin/env bash
# shellcheck disable=SC2319 # `ok "$([[ cond ]]; echo $?)" ...` passes the condition result on purpose
# v2test driver: runs infrastructure v2 (infra/compose.yml) locally with the stand-ins of
# infra/test/compose.test.yml and proves its runtime behaviour. TEST ONLY - see infra/test/README.md.
#
#   infra/test/run.sh build      build waf-gateway, platform-panels, operations-hub (tag $V2TEST_TAG)
#   infra/test/run.sh prepare    throwaway secrets, PKI, signing key, env files in $V2TEST_DIR
#   infra/test/run.sh up         prepare (if needed) + start the stack, wait for health
#   infra/test/run.sh test       run every check; prints PASS/FAIL with evidence, exit 1 on any FAIL
#   infra/test/run.sh reset-config  publish the unmodified apps.json again (section 5 also does this
#                                at its end, so `test` can run again on the same volumes)
#   infra/test/run.sh down       stop the stack, remove ONLY v2test containers/networks/volumes
#                                (images stay); `down --purge` also deletes $V2TEST_DIR
#   infra/test/run.sh all        build + up + test + down
#
# Environment:
#   V2TEST_DIR          scratch directory OUTSIDE any git work tree (default ${TMPDIR:-/tmp}/v2test-infra)
#   V2TEST_TAG          image tag for all three images (default v2test)
#   PUBLIC_HOST         public host name of the shop (default shop.example.com, D12)
#   V2TEST_CA_BUNDLE    (sandbox only) extra CA bundle for pip behind a TLS-intercepting proxy: builds
#                       a derived python base image `v2test-pybase` used for the panels/hub builds
#   V2TEST_WORKAROUNDS  1 = also apply infra/test/compose.workarounds.yml (W1) and the test-database
#                       grant W2, stand-ins for open bugs so the checks behind them can run (default 0)
#   V2TEST_HUB_VARIANT  `sandbox` = build the hub from a generated copy of the root Dockerfile without
#                       the apt layer (postgresql-client-16) when apt mirrors are unreachable;
#                       default `real` builds the root Dockerfile unchanged
#
# Safety: compose project name is fixed to "v2test"; nothing outside it is created or removed. The
# real ../.env, infra/secrets/, infra/mgmt/tls/ and waf/keys/ are never read or written.
set -uo pipefail
umask 077

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
PROJECT=v2test
V2TEST_DIR=${V2TEST_DIR:-${TMPDIR:-/tmp}/v2test-infra}
TAG=${V2TEST_TAG:-v2test}
PUBLIC_HOST=${PUBLIC_HOST:-shop.example.com}
KEY_ID=v2test
OWNER_EMAIL=owner@example.com
export V2TEST_DIR

die() { echo "run.sh: $*" >&2; exit 2; }
log() { printf '\n== %s\n' "$*"; }

in_git_tree() {
    local p=$1
    while [[ ! -d $p ]]; do p=$(dirname -- "$p"); done
    git -C "$p" rev-parse --is-inside-work-tree >/dev/null 2>&1
}
guard() {
    [[ $PROJECT == v2test* ]] || die "project name must start with v2test"
    in_git_tree "$V2TEST_DIR" && die "V2TEST_DIR=$V2TEST_DIR is inside a git work tree; choose a scratch directory outside"
    command -v docker >/dev/null || die "docker not found"
    docker info >/dev/null 2>&1 || die "docker daemon not reachable"
}

WORKAROUNDS=${V2TEST_WORKAROUNDS:-0}
# infra/compose.yml logs to journald (D9); this sandbox has no journald, so every service of the test
# stack gets json-file logging from a generated overlay (one entry per service in the merged config).
logging_overlay() {
    local f="$V2TEST_DIR/logging.override.yml" s
    [[ -s $f ]] && { printf '%s' "$f"; return; }
    {
        echo "services:"
        docker compose -p "$PROJECT" --env-file "$V2TEST_DIR/compose.env" \
            -f "$REPO/infra/compose.yml" -f "$REPO/infra/test/compose.test.yml" config --services \
            | while read -r s; do
                printf '  %s:\n    logging: !override {driver: json-file, options: {max-size: "5m", max-file: "2"}}\n' "$s"
            done
    } > "$f.tmp" && mv "$f.tmp" "$f"
    printf '%s' "$f"
}

dc() {
    local -a extra=()
    [[ $WORKAROUNDS == 1 ]] && extra=(-f "$REPO/infra/test/compose.workarounds.yml")
    if [[ -s $V2TEST_DIR/compose.env ]]; then extra+=(-f "$(logging_overlay)"); fi
    docker compose -p "$PROJECT" --env-file "$V2TEST_DIR/compose.env" \
        -f "$REPO/infra/compose.yml" -f "$REPO/infra/test/compose.test.yml" "${extra[@]}" "$@"
}
cname() { printf '%s-%s-1' "$PROJECT" "$1"; }
rand_hex() { python3 -c "import secrets,sys; print(secrets.token_hex(int(sys.argv[1])), end='')" "${1:-32}"; }

# ═══════════════════════════════════════════════════════════════════════════════════ build
cmd_build() {
    guard
    local pybase=python:3.13-slim-bookworm
    if [[ -n ${V2TEST_CA_BUNDLE:-} ]]; then
        log "derived build base v2test-pybase (sandbox CA for pip) - TEST ONLY, never push"
        local b; b=$(mktemp -d)
        cp "$V2TEST_CA_BUNDLE" "$b/v2test-proxy-ca.crt"
        cat > "$b/Dockerfile" <<'EOF'
FROM python:3.13-slim-bookworm
COPY v2test-proxy-ca.crt /usr/local/share/ca-certificates/v2test-proxy-ca.crt
ENV PIP_CERT=/usr/local/share/ca-certificates/v2test-proxy-ca.crt
LABEL v2test.variant=sandbox-ca
EOF
        docker build -q -t v2test-pybase:3.13-slim-bookworm "$b" || die "base build failed"
        rm -rf -- "$b"
        pybase=v2test-pybase:3.13-slim-bookworm
    fi
    log "waf-gateway:$TAG"
    docker build -f "$REPO/waf/docker/Dockerfile" -t "waf-gateway:$TAG" "$REPO" || die "waf-gateway build failed"
    log "platform-panels:$TAG"
    docker build -f "$REPO/panels/Dockerfile" --build-arg "PYTHON_IMAGE=$pybase" -t "platform-panels:$TAG" "$REPO" \
        || die "platform-panels build failed"
    log "operations-hub:$TAG (${V2TEST_HUB_VARIANT:-real})"
    if [[ ${V2TEST_HUB_VARIANT:-real} == sandbox ]]; then
        local f; f=$(mktemp)
        # Same Dockerfile minus the apt layer (pg_dump for in-app backups) - not needed by these tests.
        awk '/^RUN apt-get update/{skip=1} skip&&/rm -rf \/var\/lib\/apt\/lists/{skip=0; print "# v2test: apt layer removed (sandbox)"; next} !skip' \
            "$REPO/Dockerfile" | sed "s#^FROM python:3.13-slim-bookworm#FROM $pybase#" > "$f"
        docker build -f "$f" --label v2test.variant=sandbox-no-pg-client -t "operations-hub:$TAG" "$REPO" \
            || die "operations-hub build failed"
        rm -f -- "$f"
    else
        docker build -f "$REPO/Dockerfile" -t "operations-hub:$TAG" "$REPO" || die "operations-hub build failed"
    fi
}

# ═══════════════════════════════════════════════════════════════════════════════════ prepare
write_secret() { # name value  (mode 0444: every container uid that mounts it must read it)
    printf '%s' "$2" > "$V2TEST_DIR/secrets/$1"
    chmod 0444 "$V2TEST_DIR/secrets/$1"
}
fernet() { python3 -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode(), end='')"; }

cmd_prepare() {
    guard
    [[ -f $V2TEST_DIR/.prepared ]] && { echo "already prepared: $V2TEST_DIR"; return 0; }
    docker image inspect "platform-panels:$TAG" >/dev/null 2>&1 || die "build first (platform-panels:$TAG missing)"
    log "scratch material in $V2TEST_DIR (throwaway; outside the repository)"
    if [[ -d $V2TEST_DIR ]]; then   # half-prepared earlier: start over, but only in a v2test directory
        local extra; extra=$(find "$V2TEST_DIR" -mindepth 1 -maxdepth 1 -printf '%f\n' | grep -v -x -E 'secrets|keys|gw-keys|clients|host-status|run|pki|pki-pass|tls|rogue|apps.json|hub.env|compose.env|mgmt-nginx.conf|panel-owner-password' || true)
        [[ -z $extra ]] || die "$V2TEST_DIR contains unexpected entries ($extra); refusing to clean it"
        rm -rf -- "$V2TEST_DIR"
    fi
    mkdir -p "$V2TEST_DIR"/{secrets,keys,gw-keys,clients,host-status,run}
    chmod 0755 "$V2TEST_DIR" "$V2TEST_DIR/secrets" "$V2TEST_DIR/gw-keys" "$V2TEST_DIR/host-status"

    local n
    for n in hub_db_password hub_redis_password waf_db_password waf_panel_db_password \
             waf_publisher_db_password event_sink_db_password infra_admin_db_password \
             waf_redis_gateway_password waf_redis_publisher_password waf_redis_panel_password \
             waf_redis_sink_password waf_panel_secret_key infra_admin_secret_key infra_status_token; do
        write_secret "$n" "$(rand_hex 32)"
    done
    write_secret waf_panel_fernet_key "$(fernet)"
    write_secret infra_admin_fernet_key "$(fernet)"
    write_secret tunnel_token "v2test-unused"

    # Ed25519 signing key (D4) from the panels' own tool; .pub goes ONLY to the scratch gw-keys dir.
    docker run --rm --network none --user 0:0 -v "$V2TEST_DIR/keys:/out" "platform-panels:$TAG" \
        python -m panels.waf_panel.keys generate --out-dir /out --key-id "$KEY_ID" >/dev/null || die "key generation failed"
    cp "$V2TEST_DIR/keys/$KEY_ID.pem" "$V2TEST_DIR/secrets/waf_config_signing_key"
    chmod 0444 "$V2TEST_DIR/secrets/waf_config_signing_key"
    cp "$V2TEST_DIR/keys/$KEY_ID.pub" "$V2TEST_DIR/gw-keys/$KEY_ID.pub"
    echo "$KEY_ID" > "$V2TEST_DIR/gw-keys/keys.list"
    echo 0 > "$V2TEST_DIR/gw-keys/min_serial"
    chmod 0644 "$V2TEST_DIR/gw-keys/"*

    # Hub app env (stand-in for ../.env): passwords equal the db/redis secret files.
    cat > "$V2TEST_DIR/hub.env" <<EOF
POSTGRES_DB=hub
POSTGRES_USER=hub
POSTGRES_PASSWORD=$(cat "$V2TEST_DIR/secrets/hub_db_password")
REDIS_PASSWORD=$(cat "$V2TEST_DIR/secrets/hub_redis_password")
FLASK_SECRET_KEY=$(rand_hex 32)
APP_ENCRYPTION_KEY=$(fernet)
TRUSTED_PROXIES=1
PUBLIC_BASE_URL=https://$PUBLIC_HOST
ADMIN_EMAIL=$OWNER_EMAIL
LOG_FORMAT=json
EOF
    cat > "$V2TEST_DIR/compose.env" <<EOF
V2TEST_DIR=$V2TEST_DIR
HUB_TAG=$TAG
WAF_TAG=$TAG
PANEL_TAG=$TAG
POSTGRES_DB=hub
POSTGRES_USER=hub
WAF_KEY_ID=$KEY_ID
WAF_MODE=monitor
WG_ADDR=127.0.0.1
INFRA_ALLOW_RESTARTS=1
EOF

    # Test app registry: the example registry with PUBLIC_HOST.
    python3 - "$REPO/waf/apps/apps.example.json" "$V2TEST_DIR/apps.json" "$PUBLIC_HOST" <<'PY'
import json, sys
doc = json.load(open(sys.argv[1]))
for app in doc["apps"]:
    if app["id"] == "hub":
        app["hosts"] = [sys.argv[3]]
json.dump(doc, open(sys.argv[2], "w"), indent=1)
PY
    chmod 0644 "$V2TEST_DIR/apps.json"

    # mgmt nginx.conf: the real file plus ONE allow line per server for the mgmt-ingress bridge
    # gateway (userland proxy source address). Everything else byte-identical (checked below).
    python3 - "$REPO/infra/mgmt/nginx.conf" "$V2TEST_DIR/mgmt-nginx.conf" <<'PY2'
import re, sys
src = open(sys.argv[1]).read()
out = re.sub(r"^([ \t]*)allow 10\.66\.0\.0/24;$",
             lambda m: m.group(0) + "\n" + m.group(1) + "allow 172.30.7.1;   # v2test only: loopback client via the userland proxy",
             src, flags=re.M)
open(sys.argv[2], "w").write(out)
PY2
    chmod 0644 "$V2TEST_DIR/mgmt-nginx.conf"
    local wg_allows; wg_allows=$(grep -c -E '^[[:space:]]*allow 10\.66\.0\.0/24;$' "$REPO/infra/mgmt/nginx.conf" || true)
    [[ $wg_allows -ge 1 ]] || die "mgmt nginx.conf: no WireGuard allow line found"
    [[ $(diff "$REPO/infra/mgmt/nginx.conf" "$V2TEST_DIR/mgmt-nginx.conf" | grep -c '^>') == "$wg_allows" ]] \
        || die "mgmt nginx.conf test copy: expected exactly $wg_allows added allow lines (one per server)"

    # Host status files (contract 6), sample content.
    local now; now=$(date +%s)
    printf '{"generated_at": %s, "peers": [{"name": "owner-laptop", "public_key": "%s", "latest_handshake": %s, "rx": 1, "tx": 2}]}' \
        "$now" "$(head -c32 /dev/urandom | base64)" "$now" > "$V2TEST_DIR/host-status/wireguard.json"
    printf '{"generated_at": %s, "backups": [], "last_restore_test": null}' "$now" > "$V2TEST_DIR/host-status/backups.json"
    printf '{"generated_at": %s, "certs": []}' "$now" > "$V2TEST_DIR/host-status/certs.json"
    chmod 0644 "$V2TEST_DIR/host-status/"*

    prepare_pki
    rand_hex 24 > "$V2TEST_DIR/panel-owner-password"
    touch "$V2TEST_DIR/.prepared"
    echo "prepared."
}

prepare_pki() {
    log "throwaway PKI with infra/pki/pki.sh (passphrases fed on a pty by pki_feed.py)"
    local pki="$V2TEST_DIR/pki" pass="$V2TEST_DIR/pki-pass" feed="python3 $REPO/infra/test/pki_feed.py"
    rand_hex 24 > "$pass"
    export PKI_DIR=$pki V2TEST_PKI_PASS_FILE=$pass
    local step
    for step in "init-server-ca" "init-client-ca" "server-cert" "client-cert owner-laptop" \
                "client-cert lost-phone" "revoke lost-phone" "export-mgmt $V2TEST_DIR/tls"; do
        # shellcheck disable=SC2086
        $feed bash "$REPO/infra/pki/pki.sh" $step > "$V2TEST_DIR/run/pki-${step%% *}.log" 2>&1 \
            || { tail -20 "$V2TEST_DIR/run/pki-${step%% *}.log"; die "pki.sh $step failed"; }
    done
    chown 65534:65534 "$V2TEST_DIR/tls/server.key" && chmod 0400 "$V2TEST_DIR/tls/server.key"
    chmod 0755 "$V2TEST_DIR/tls"
    local c
    for c in owner-laptop lost-phone; do
        openssl pkcs12 -in "$pki/clients/$c.p12" -passin "file:$pass" -nokeys -clcerts -out "$V2TEST_DIR/clients/$c.crt" 2>/dev/null \
            || die "p12 export $c"
        openssl pkcs12 -in "$pki/clients/$c.p12" -passin "file:$pass" -nocerts -nodes -out "$V2TEST_DIR/clients/$c.key" 2>/dev/null \
            || die "p12 key export $c"
    done
    # A certificate with the SAME CN from a DIFFERENT (rogue) CA must be rejected as well.
    local r="$V2TEST_DIR/rogue"; mkdir -p "$r"
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -keyout "$r/ca.key" -out "$r/ca.crt" \
        -subj "/CN=Rogue CA" -days 2 -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign" 2>/dev/null
    openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -keyout "$V2TEST_DIR/clients/rogue.key" \
        -out "$r/rogue.csr" -subj "/CN=owner-laptop" 2>/dev/null
    printf 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=clientAuth\n' > "$r/ext"
    openssl x509 -req -in "$r/rogue.csr" -CA "$r/ca.crt" -CAkey "$r/ca.key" -CAcreateserial -days 2 \
        -extfile "$r/ext" -out "$V2TEST_DIR/clients/rogue.crt" 2>/dev/null || die "rogue cert"
    chmod 0644 "$V2TEST_DIR/clients/"*.crt
    chmod 0600 "$V2TEST_DIR/clients/"*.key
}

# ═══════════════════════════════════════════════════════════════════════════════════ up/down
ONESHOT="migrate panels-migrate"
services() { dc config --services 2>/dev/null; }

wait_healthy() {
    local deadline=$(( $(date +%s) + ${1:-420} )) s st pending
    while :; do
        pending=""
        for s in $(services); do
            st=$(docker inspect -f '{{.State.Status}}/{{.State.ExitCode}}/{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$(cname "$s")" 2>/dev/null || echo missing)
            case " $ONESHOT " in
                *" $s "*) [[ $st == exited/0/* ]] || pending+=" $s($st)" ;;
                *) [[ $st == running/*/healthy || $st == running/*/none ]] || pending+=" $s($st)" ;;
            esac
        done
        [[ -z $pending ]] && { echo "all services healthy/completed"; return 0; }
        (( $(date +%s) > deadline )) && { echo "timeout; not ready:$pending"; return 1; }
        sleep 5
    done
}

cmd_up() {
    guard
    [[ -f $V2TEST_DIR/.prepared ]] || cmd_prepare
    local i
    for i in "operations-hub:$TAG" "waf-gateway:$TAG" "platform-panels:$TAG"; do
        docker image inspect "$i" >/dev/null 2>&1 || die "image $i missing (run.sh build)"
    done
    log "compose up (project $PROJECT)"
    dc up -d --no-build --remove-orphans 2>&1 | tail -40
    wait_healthy 420
}

cmd_down() {
    guard
    log "compose down (project $PROJECT; containers, networks and volumes of this project only)"
    [[ -f $V2TEST_DIR/compose.env ]] || die "no $V2TEST_DIR/compose.env (nothing to take down?)"
    docker rm -f v2test-spoof v2test-mgmt-strict v2test-mgmt-probe >/dev/null 2>&1 || true
    dc --profile v2test-disabled down -v --remove-orphans 2>&1 | tail -40
    if [[ ${1:-} == --purge ]]; then
        rm -rf -- "$V2TEST_DIR" && echo "removed $V2TEST_DIR"
    fi
}

# ═══════════════════════════════════════════════════════════════════════════════════ test helpers
declare -a RESULTS=()
record() { # PASS|FAIL id description evidence
    RESULTS+=("$1|$2|$3|$4")
    printf '%-4s  %-5s %s\n      evidence: %s\n' "$1" "$2" "$3" "$4"
}
ok() { if [[ $1 == 0 ]]; then record PASS "$2" "$3" "$4"; else record FAIL "$2" "$3" "$4"; fi; }
tc() { docker exec "$(cname test-client)" python /v2test/probe.py "$@"; }
pyprobe() { local c=$1; shift; docker exec -i "$(cname "$c")" python - "$@" < "$REPO/infra/test/probe.py"; }
jf() { python3 -c 'import json,sys; d=json.loads(sys.argv[1]); v=d.get(sys.argv[2]); print("" if v is None else v)' "$1" "$2"; }
ray() { printf '%s-FRA' "$(rand_hex 8)"; }
cf_headers() { printf '%s\n' -H "Host: ${2:-$PUBLIC_HOST}" -H "CF-Connecting-IP: ${3:-198.51.100.23}" -H "CF-Ray: $1" -H "CF-IPCountry: DE"; }
gw_get() { # path ray [host] [client-ip]
    local -a h; mapfile -t h < <(cf_headers "$2" "${3:-}" "${4:-}")
    tc http GET "http://waf-gateway:8080$1" "${h[@]}"
}
logs_of() { docker logs "$(cname "$1")" 2>&1; }
psql_waf() { docker exec "$(cname waf-db)" psql -U waf -d waf -tAX -c "$1" 2>&1; }
psql_hub() { docker exec "$(cname db)" psql -U hub -d hub -tAX -c "$1" 2>&1; }
ip_of() { docker inspect -f "{{with index .NetworkSettings.Networks \"${PROJECT}_$2\"}}{{.IPAddress}}{{end}}" "$(cname "$1")" 2>/dev/null; }
redis_as() { # user, then commands on stdin (inline protocol); runs inside waf-redis with its own secret files
    local user=$1 cmds; cmds=$(cat)
    docker exec -i "$(cname waf-redis)" sh -c '{ printf "AUTH %s " "$1"; tr -d "\r\n" < "/run/secrets/waf_redis_$1_password"; printf "\n"; cat; } | redis-cli --no-auth-warning' sh "$user" <<< "$cmds"
}
redis_raw() { # inline commands (resp.py) from stdin -> redis-cli in waf-redis
    docker exec -i "$(cname waf-redis)" redis-cli --no-auth-warning 2>&1
}
wait_for() { # seconds, then a command; retries until it succeeds
    local deadline=$(( $(date +%s) + $1 )); shift
    until "$@"; do (( $(date +%s) > deadline )) && return 1; sleep 2; done
}

# ═══════════════════════════════════════════════════════════════════════════════════ tests
t1_health() {
    log "1. health and migrations"
    local s st bad="" summary=""
    for s in $(services); do
        st=$(docker inspect -f '{{.State.Status}}/{{.State.ExitCode}}/{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}/r{{.RestartCount}}' "$(cname "$s")" 2>/dev/null || echo missing)
        summary+="$s=$st "
        case " $ONESHOT " in
            *" $s "*) [[ $st == exited/0/* ]] || bad+=" $s" ;;
            *) [[ $st == running/*/healthy/r0 || $st == running/*/none/r0 ]] || bad+=" $s" ;;
        esac
    done
    ok "$([[ -z $bad ]]; echo $?)" 1.1 "every service healthy (or running without probe) / one-shots exited 0, no restarts" "${bad:+NOT OK:$bad; }$summary"

    local cur; cur=$(docker exec "$(cname shop)" flask db current 2>/dev/null | tail -1)
    ok "$([[ $cur == *"(head)"* ]]; echo $?)" 1.2 "hub migrations at head (flask db upgrade by migrate)" "flask db current: ${cur:-<none>}; migrate exit=$(docker inspect -f '{{.State.ExitCode}}' "$(cname migrate)")"

    local heads db
    heads=$(docker exec "$(cname waf-panel)" python -c "
from alembic.config import Config; from alembic.script import ScriptDirectory
out=[]
for t in ('waf_panel','infra_admin'):
    c=Config(); c.set_main_option('script_location', f'/app/panels/{t}/migrations')
    try: out += ScriptDirectory.from_config(c).get_heads()
    except Exception as e: out.append(f'{t}:missing')
print(' '.join(sorted(out)))" 2>&1 | tail -1)
    db=$(psql_waf "select string_agg(v, ' ' order by v) from (select version_num v from waf.alembic_version union all select version_num from infra.alembic_version) x" | tail -1)
    ok "$([[ -n $db && $db == "$heads" ]]; echo $?)" 1.3 "panels.migrate ran: waf + infra schemas at their Alembic heads" "db=[$db] heads=[$heads]; panels-migrate exit=$(docker inspect -f '{{.State.ExitCode}}' "$(cname panels-migrate)")"

    local roles; roles=$(psql_waf "select string_agg(rolname||':'||rolsuper::text, ',' order by rolname) from pg_roles where rolname in ('waf_panel','waf_publisher','event_sink','infra_admin')")
    ok "$([[ $roles == "event_sink:false,infra_admin:false,waf_panel:false,waf_publisher:false" ]]; echo $?)" 1.4 "waf-db init created the four LOGIN roles, none superuser" "$roles"
}

t2_public() {
    log "2. public path: test client (172.30.0.10) -> waf-gateway -> shop"
    local r out m
    r=$(ray); out=$(gw_get /healthz "$r")
    ok "$([[ $(jf "$out" status) == 200 ]]; echo $?)" 2.1 "GET /healthz Host $PUBLIC_HOST -> 200" "$out"
    m=$(rand_hex 6); r=$(ray); out=$(gw_get "/contact?v2m=$m" "$r")
    local seen; seen=$(logs_of shop | grep -c "v2m=$m")
    ok "$([[ $(jf "$out" status) == 200 && $seen -ge 1 ]]; echo $?)" 2.2 "shop page /contact -> 200, proxied (request in shop log)" "status=$(jf "$out" status) shop_log_hits=$seen head=$(jf "$out" head | head -c 60)"

    m=$(rand_hex 6); r=$(ray); out=$(gw_get "/v2test-unknown-$m" "$r" evil.example.net)
    seen=$(logs_of shop | grep -c "v2test-unknown-$m")
    local gwl; gwl=$(logs_of waf-gateway | grep "v2test-unknown-$m" | tail -1)
    ok "$([[ $(jf "$out" status) == 404 && $seen == 0 ]]; echo $?)" 2.3 "unknown Host -> decoy 404, not proxied" "status=$(jf "$out" status) shop_log_hits=$seen gateway_log=$gwl"

    local p
    for p in /admin /api/v1; do
        m=$(rand_hex 6); r=$(ray); out=$(gw_get "$p/v2test-$m" "$r")
        seen=$(logs_of shop | grep -c "v2test-$m")
        gwl=$(logs_of waf-gateway | grep "v2test-$m" | tail -1)
        ok "$([[ $(jf "$out" status) == 404 && $seen == 0 ]]; echo $?)" "2.4$p" "deny path $p -> 404, never reaches shop" "status=$(jf "$out" status) shop_log_hits=$seen gateway_log=$gwl"
    done

    # Attacks in monitor mode: proxied, event schema 2 in Redis and in waf-db.
    local kind
    declare -A ATT=(
        [sqli]="/contact?q=1%27%20UNION%20SELECT%20password%20FROM%20users--"
        [xss]="/contact?q=%3Cscript%3Ealert(1)%3C%2Fscript%3E"
        [traversal]="/contact?file=..%2F..%2F..%2F..%2Fetc%2Fpasswd"
    )
    declare -gA ATT_RAY=()
    for kind in sqli xss traversal; do
        m=$(rand_hex 6); r=$(ray); ATT_RAY[$kind]=$r
        out=$(gw_get "${ATT[$kind]}&v2m=$m" "$r")
        seen=$(logs_of shop | grep -c "v2m=$m")
        ok "$([[ $(jf "$out" status) =~ ^(200|404)$ && $seen -ge 1 ]]; echo $?)" "2.5.$kind" "$kind payload in monitor mode -> proxied to shop" "status=$(jf "$out" status) shop_log_hits=$seen cf_ray=$r"
    done
    sleep 6
    # XINFO ... FULL lists entries oldest first, and the panel ACL has no XRANGE: size COUNT to the stream so
    # the newest entries are included even on a stack that kept earlier events (run.sh up keeps volumes).
    local xlen; xlen=$(printf 'XLEN waf:events\n' | redis_as panel 2>&1 | grep -E '^[0-9]+$' | tail -1)
    # Capped at 20000: past that the stream is far beyond this run's entries (MAXLEN ~ 120000) and the 2.6
    # fallback (stored row from the stream id) covers what XINFO no longer reaches.
    local count=$(( ${xlen:-0} + 100 )); (( count > 20000 )) && count=20000
    local stream; stream=$(printf 'XINFO STREAM waf:events FULL COUNT %d\n' "$count" | redis_as panel 2>&1)
    for kind in sqli xss traversal; do
        r=${ATT_RAY[$kind]}
        local line; line=$(grep -F "\"$r\"" <<< "$stream" | head -1)
        local via="" ev=""
        if [[ -n $line && $line == *'"schema":2'* ]]; then
            via=stream
        elif [[ -z $line ]]; then
            # The sink trims entries it has stored (every 30 s): then the waf-db row carries the Redis stream id
            # of the XADD entry it was read from - the sink reads nothing but the stream.
            wait_for 40 bash -c "[[ -n \$(docker exec $(cname waf-db) psql -U waf -d waf -tAX -c \"select 1 from waf.events where cf_ray='$r'\") ]]"
            ev=$(psql_waf "select schema || ' ' || stream_id from waf.events where cf_ray='$r'")
            [[ $ev =~ ^2\ [0-9]+-[0-9]+$ ]] && via=trimmed
        fi
        ok "$([[ -n $via ]]; echo $?)" "2.6.$kind" "schema 2 event in Redis waf:events (XINFO as user panel; or stored from its stream id once trimmed)" "$(python3 - "$line" "$via" "$ev" <<'PY'
import json,sys
if sys.argv[2] == "trimmed":
    print("trimmed from the stream after the sink stored it: schema/stream_id =", sys.argv[3])
else:
    try:
        e=json.loads(sys.argv[1]); print({k:e.get(k) for k in ("schema","app","action","would","mode","client_ip","country","cf_ray","rule_ids","path")})
    except Exception: print("no matching entry", sys.argv[3])
PY
)"
        local row=""
        wait_for 40 bash -c "[[ -n \$(docker exec $(cname waf-db) psql -U waf -d waf -tAX -c \"select 1 from waf.events where cf_ray='$r'\") ]]" \
            && row=$(psql_waf "select schema, app, action, coalesce(would,'-'), mode, host(client_ip), country, array_to_string(rule_ids, ','), path from waf.events where cf_ray='$r'")
        ok "$([[ $row == 2\|hub\|* ]]; echo $?)" "2.7.$kind" "event stored in waf-db by event-sink (schema/app/action/would/mode/ip/country/rules/path)" "${row:-not in waf.events after 40 s}"
    done

    # /d/<token> must never appear unmasked in any container log (gateway, shop, panels, ...).
    local tok; tok=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
    r=$(ray); gw_get "/d/$tok" "$r" >/dev/null; gw_get "/d/$tok/claim" "$(ray)" >/dev/null
    sleep 8
    local c hits=0 where=""
    for c in $(docker ps -a --filter "label=com.docker.compose.project=$PROJECT" --format '{{.Names}}'); do
        local n; n=$(docker logs "$c" 2>&1 | grep -cF "$tok")
        (( n > 0 )) && { hits=$((hits + n)); where+=" $c:$n"; }
    done
    local dbhits; dbhits=$(psql_waf "select count(*) from waf.events where path like '%$tok%'")
    local masked; masked=$(logs_of waf-gateway | grep -c '/d/\[REDACTED\]')
    ok "$([[ $hits == 0 && $dbhits == 0 ]]; echo $?)" 2.8 "/d/<token> never unmasked in any container log or in waf.events" "log_hits=$hits${where} db_hits=$dbhits gateway_masked_lines=$masked"
}

t3_bypass() {
    log "3. bypass prevention"
    local pub; pub=$(docker ps --filter "label=com.docker.compose.project=$PROJECT" --format '{{.Names}} {{.Ports}}' \
        | python3 -c 'import sys
for l in sys.stdin:
    n, _, ports = l.strip().partition(" ")
    m = [p.strip() for p in ports.split(",") if "->" in p]
    if m: print(n, " ".join(m))')
    ok "$([[ $(wc -l <<< "$pub") == 1 && $pub == "$(cname mgmt-gateway) 127.0.0.1:443->8443/tcp" ]]; echo $?)" 3.1 "only mgmt-gateway publishes a port, on 127.0.0.1:443" "${pub//$'\n'/; }; ss: $(ss -ltnH 'sport = :443' | awk '{print $4}' | tr '\n' ' ')"

    local -a T=()
    local s
    for s in "shop app-hub-public 5000" "web admin-hub 5000" "db data-hub 5432" "redis data-hub 6379" \
             "waf-redis waf-gw 6379" "waf-db waf-control 5432" "waf-panel mgmt 8000" "infra-status status 8000" \
             "socket-proxy socket 2375" "mgmt-gateway mgmt 8443"; do
        set -- $s; T+=("$1" "$3"); local ip; ip=$(ip_of "$1" "$2"); [[ -n $ip ]] && T+=("$ip" "$3")
    done
    local out; out=$(tc tcp "${T[@]}")
    local ctl; ctl=$(tc tcp waf-gateway 8080)
    ok "$([[ $(grep -c ' open$' <<< "$out") == 0 && $ctl == *" open" ]]; echo $?)" 3.2 "edge (test client) cannot reach shop/web/db/redis/waf-redis/waf-db/panels/status/socket (by name and IP)" "control: $ctl | ${out//$'\n'/; }"

    T=()
    for s in "waf-db waf-control 5432" "waf-redis waf-gw 6379" "web admin-hub 5000" "socket-proxy socket 2375" \
             "infra-status status 8000" "waf-panel mgmt 8000" "mgmt-gateway mgmt 8443"; do
        set -- $s; T+=("$1" "$3"); local ip; ip=$(ip_of "$1" "$2"); [[ -n $ip ]] && T+=("$ip" "$3")
    done
    out=$(pyprobe shop tcp "${T[@]}"); ctl=$(pyprobe shop tcp db 5432)
    ok "$([[ $(grep -c ' open$' <<< "$out") == 0 && $ctl == *" open" ]]; echo $?)" 3.3 "shop cannot reach waf-db, waf-redis, web, socket-proxy, infra-status, panels" "control: $ctl | ${out//$'\n'/; }"

    out=""
    for s in "web admin-hub 5000" "waf-db waf-control 5432" "waf-panel mgmt 8000" "infra-admin mgmt 8000" \
             "db data-hub 5432" "infra-status status 8000" "socket-proxy socket 2375"; do
        set -- $s
        local tgt; for tgt in "$1" "$(ip_of "$1" "$2")"; do
            [[ -z $tgt ]] && continue
            if docker exec "$(cname waf-gateway)" nc -z -w 2 "$tgt" "$3" >/dev/null 2>&1; then out+="$tgt:$3 open; "; else out+="$tgt:$3 closed; "; fi
        done
    done
    ctl=$(docker exec "$(cname waf-gateway)" sh -c 'nc -z -w 2 shop 5000 && echo "shop:5000 open"; nc -z -w 2 waf-redis 6379 && echo "waf-redis:6379 open"' 2>&1 | tr '\n' ' ')
    ok "$([[ $out != *" open;"* && $ctl == *"shop:5000 open"* ]]; echo $?)" 3.4 "waf-gateway cannot reach web, waf-db, panels, db, infra-status, socket-proxy" "control: $ctl| $out"

    # Real-IP trust: only 172.30.0.10 may name the client.
    local m; m=$(rand_hex 6)
    tc http GET "http://waf-gateway:8080/contact/v2test-trusted-$m" -H "Host: $PUBLIC_HOST" -H "CF-Connecting-IP: 198.51.100.23" -H "CF-Ray: $(ray)" >/dev/null
    local line; line=$(logs_of waf-gateway | grep "v2test-trusted-$m" | tail -1)
    ok "$([[ $line == *'"client_ip":"198.51.100.23"'* ]]; echo $?)" 3.5 "CF-Connecting-IP from 172.30.0.10 is the logged client IP (positive control)" "$line"

    m=$(rand_hex 6)
    docker run --rm --name v2test-spoof --network "${PROJECT}_edge" --ip 172.30.0.31 --read-only --cap-drop ALL \
        --security-opt no-new-privileges:true --user 65534:65534 -v "$REPO/infra/test/probe.py:/p.py:ro" \
        python:3.13-slim-bookworm python /p.py http GET "http://172.30.0.20:8080/contact/v2test-spoof-$m" \
        -H "Host: $PUBLIC_HOST" -H "CF-Connecting-IP: 203.0.113.66" -H "CF-Ray: $(ray)" >/dev/null 2>&1
    line=$(logs_of waf-gateway | grep "v2test-spoof-$m" | tail -1)
    ok "$([[ $line == *'"client_ip":"172.30.0.31"'* && $line != *203.0.113.66* ]]; echo $?)" 3.6 "spoofed CF-Connecting-IP from another edge container (172.30.0.31) is ignored" "$line"

    m=$(rand_hex 6)
    pyprobe shop http GET "http://waf-gateway:8080/contact/v2test-spoof2-$m" -H "Host: $PUBLIC_HOST" -H "CF-Connecting-IP: 203.0.113.67" >/dev/null
    line=$(logs_of waf-gateway | grep "v2test-spoof2-$m" | tail -1)
    local shopip; shopip=$(ip_of shop app-hub-public)
    ok "$([[ $line == *"\"client_ip\":\"$shopip\""* && $line != *203.0.113.67* ]]; echo $?)" 3.7 "spoofed CF-Connecting-IP from shop (app-hub-public) is ignored" "shop=$shopip $line"
}

mc() { python3 "$REPO/infra/test/mgmt_client.py" "$@"; }
cert() { printf -- '--cert\n%s\n--key\n%s\n' "$V2TEST_DIR/clients/$1.crt" "$V2TEST_DIR/clients/$1.key"; }

t4_mgmt() {
    log "4. management plane (127.0.0.1:443, mTLS)"
    local out m; local -a C
    m=$(rand_hex 6)
    out=$(mc tls --sni waf.internal --path "/v2test-nocert-$m")
    local seen; seen=$(logs_of waf-panel | grep -c "v2test-nocert-$m")
    ok "$([[ $(jf "$out" status) == "" && $seen == 0 ]]; echo $?)" 4.1 "waf.internal without client certificate -> closed, no upstream sees it" "$out panel_log_hits=$seen"

    mapfile -t C < <(cert owner-laptop)
    out=$(mc tls --sni waf.internal --path /login "${C[@]}")
    ok "$([[ $(jf "$out" status) == 200 && $(jf "$out" head | tr 'A-Z' 'a-z') == *"<!doctype html"* ]]; echo $?)" 4.2 "valid device certificate -> WAF panel login page 200" "status=$(jf "$out" status) head=$(jf "$out" head | tr -d '\n' | head -c 80)"

    mapfile -t C < <(cert lost-phone)
    out=$(mc tls --sni waf.internal --path /login "${C[@]}")
    ok "$([[ $(jf "$out" status) == "" ]]; echo $?)" 4.3 "revoked certificate (CRL) -> rejected" "$out"

    mapfile -t C < <(cert rogue)
    out=$(mc tls --sni waf.internal --path /login "${C[@]}")
    ok "$([[ $(jf "$out" status) == "" ]]; echo $?)" 4.4 "certificate with same CN from a foreign CA -> rejected" "$out"

    mapfile -t C < <(cert owner-laptop)
    out=$(mc tls --sni evil.internal --host waf.internal --path /login "${C[@]}")
    ok "$([[ $(jf "$out" handshake) == failed ]]; echo $?)" 4.5 "unknown SNI -> TLS handshake rejected" "$out"

    out=$(mc tls --sni waf.internal --host infra.internal --path /login "${C[@]}")
    ok "$([[ $(jf "$out" status) == "" || $(jf "$out" status) == 421 ]]; echo $?)" 4.6 "SNI waf.internal with Host infra.internal -> not routed to infra-admin" "$out"

    m=$(rand_hex 6)
    out=$(mc tls --sni waf.internal --path "/v2test-forged-$m" -H "X-Client-Verify: SUCCESS" -H "X-Client-Cert-CN: owner-laptop")
    seen=$(logs_of waf-panel | grep -c "v2test-forged-$m")
    ok "$([[ $(jf "$out" status) == "" && $seen == 0 ]]; echo $?)" 4.7 "forged X-Client-Verify header without a certificate -> closed" "$out panel_log_hits=$seen"

    out=$(mc tls --sni hub-admin.internal --path /login "${C[@]}")
    ok "$([[ $(jf "$out" status) =~ ^(200|302)$ ]]; echo $?)" 4.8 "hub-admin.internal -> hub admin (web) login" "status=$(jf "$out" status) location=$(jf "$out" location) head=$(jf "$out" head | tr -d '\n' | head -c 80)"
    # The hub runs Flask-WTF with WTF_CSRF_SSL_STRICT: without a same-origin Referer every HTTPS form POST
    # fails with 400 "form expired". A gateway-wide no-referrer once broke all hub-admin forms.
    ok "$([[ $(jf "$out" referrer_policy) == "same-origin" ]]; echo $?)" 4.8b "hub-admin.internal -> Referrer-Policy same-origin (hub CSRF needs the Referer)" "referrer_policy=$(jf "$out" referrer_policy)"

    out=$(mc tls --sni infra.internal --path /login "${C[@]}")
    ok "$([[ $(jf "$out" status) == 200 ]]; echo $?)" 4.9 "infra.internal -> infra-admin login" "status=$(jf "$out" status) head=$(jf "$out" head | tr -d '\n' | head -c 80)"

    # The UNMODIFIED infra/mgmt/nginx.conf: a client that is not in 10.66.0.0/24 gets 403 even
    # with a valid certificate (address layer, fail closed). One-off container on mgmt-ingress.
    docker rm -f v2test-mgmt-strict v2test-mgmt-probe >/dev/null 2>&1
    docker run -d --name v2test-mgmt-strict --network "${PROJECT}_mgmt-ingress" --read-only --cap-drop ALL \
        --security-opt no-new-privileges:true --tmpfs /tmp:size=16m --user 65534:65534 \
        -v "$REPO/infra/mgmt/nginx.conf:/usr/local/openresty/nginx/conf/nginx.conf:ro" \
        -v "$V2TEST_DIR/tls:/etc/openresty/mgmt-tls:ro" "waf-gateway:$TAG" >/dev/null
    sleep 3
    local sip; sip=$(docker inspect -f "{{(index .NetworkSettings.Networks \"${PROJECT}_mgmt-ingress\").IPAddress}}" v2test-mgmt-strict)
    out=$(docker run --rm --name v2test-mgmt-probe --network "${PROJECT}_mgmt-ingress" --read-only --cap-drop ALL \
        --security-opt no-new-privileges:true --user 0:0 -e V2TEST_MGMT_ADDR="$sip" -e V2TEST_MGMT_PORT=8443 \
        -v "$REPO/infra/test/mgmt_client.py:/m.py:ro" -v "$V2TEST_DIR/clients:/c:ro" -v "$V2TEST_DIR/tls:/t:ro" \
        python:3.13-slim-bookworm python /m.py tls --sni waf.internal --path /login --ca /t/server-ca.crt \
        --cert /c/owner-laptop.crt --key /c/owner-laptop.key 2>&1 | tail -1)
    local strict_log; strict_log=$(docker logs v2test-mgmt-strict 2>&1 | grep -E 'emerg|forbidden|"status"' | tail -2 | tr '\n' ' ')
    docker rm -f v2test-mgmt-strict >/dev/null 2>&1
    ok "$([[ $(jf "$out" status) == 403 ]]; echo $?)" 4.10 "unmodified mgmt nginx.conf: valid cert from outside 10.66.0.0/24 -> 403 (address layer)" "$out | $strict_log"
}

envelope_get() { printf 'GET waf:config:current\n' | redis_as panel | tail -1; }
envelope_serial() { python3 -c 'import base64,json,sys; e=json.loads(sys.stdin.read()); print(json.loads(base64.b64decode(e["snapshot_b64"]))["serial"])' 2>/dev/null; }
since_now() { date -u +%Y-%m-%dT%H:%M:%SZ; }

t5_config() {
    log "5. signed config end to end (D4)"
    local pwf="$V2TEST_DIR/panel-owner-password" out
    if ! psql_waf "select 1 from waf.users where email='$OWNER_EMAIL'" | grep -q 1; then
        out=$( { cat "$pwf"; printf '\n'; cat "$pwf"; printf '\n'; } | docker exec -i "$(cname waf-panel)" \
            python -m panels.waf_panel.cli create-owner --email "$OWNER_EMAIL" 2>&1 | grep -v -i warning | tail -1)
    else out="exists"; fi
    ok "$([[ $out == *created* || $out == exists ]]; echo $?)" 5.1 "create-owner via the panel CLI (password fed on stdin, test only)" "$out"

    # Version A: add a second host -> www host becomes proxied (observable acceptance).
    local va="$V2TEST_DIR/run/apps-a.json" vb="$V2TEST_DIR/run/apps-b.json"
    python3 - "$V2TEST_DIR/apps.json" "$va" "$vb" "$PUBLIC_HOST" <<'PY'
import json, sys
doc = json.load(open(sys.argv[1]))
hub = next(a for a in doc["apps"] if a["id"] == "hub")
hub["hosts"] = [sys.argv[4], "www." + sys.argv[4]]
json.dump(doc, open(sys.argv[2], "w"))
hub["deny_paths"] = hub["deny_paths"] + ["/contact"]
json.dump(doc, open(sys.argv[3], "w"))
PY
    if [[ $WORKAROUNDS == 1 ]]; then   # W2: narrowest grant that lets INSERT ... RETURNING id succeed
        echo "W2 (workaround): $(psql_waf 'GRANT SELECT (id) ON waf.audit_events TO waf_publisher')"
    fi
    local before; before=$(gw_get /healthz "$(ray)" "www.$PUBLIC_HOST")
    # Wait for a serial above the one before each publish (a count would pass at once on a re-run).
    local s0; s0=$(psql_waf "select coalesce(max(serial), 0) from waf.published_snapshots")
    import_cfg "$va"
    out=$(mc panel-publish --state "$V2TEST_DIR/run/totp-state.json" --email "$OWNER_EMAIL" --password-file "$pwf" \
        --cert "$V2TEST_DIR/clients/owner-laptop.crt" --key "$V2TEST_DIR/clients/owner-laptop.key" 2>&1 | tail -1)
    ok "$([[ $(jf "$out" login) == ok ]]; echo $?)" 5.2 "owner signs in through mgmt-gateway (password + TOTP enrolment) and requests a publish" "$out"

    local s1=""
    wait_for 70 bash -c "[[ \$(docker exec $(cname waf-db) psql -U waf -d waf -tAX -c 'select coalesce(max(serial), 0) from waf.published_snapshots') -gt ${s0:-0} ]]" \
        && s1=$(psql_waf "select max(serial) from waf.published_snapshots")
    local e1; e1=$(envelope_get); local rs1; rs1=$(envelope_serial <<< "$e1")
    printf '%s' "$e1" > "$V2TEST_DIR/run/env1.json"
    ok "$([[ -n $s1 && $rs1 == "$s1" ]]; echo $?)" 5.3 "waf-publisher signed the snapshot and wrote waf:config:current" "db serial=$s1 redis serial=$rs1 publisher_log=$(logs_of waf-publisher | grep -E 'publish|failed' | tail -1)"

    local after="" i
    for i in $(seq 15); do
        [[ $(jf "$(gw_get /healthz "$(ray)" "www.$PUBLIC_HOST")" status) == 200 ]] && { after=200; break; }
        sleep 2
    done
    ok "$([[ $(jf "$before" status) == 404 && $after == 200 ]]; echo $?)" 5.4 "gateway accepted the signed snapshot (www.$PUBLIC_HOST: 404 decoy before, 200 after)" "before=$(jf "$before" status) after=${after:-unchanged} rejected_lines=$(logs_of waf-gateway | grep -c config_rejected)"

    # Version B: deny /contact (tightening) -> second publish, behaviour change again.
    s0=${s1:-$(psql_waf "select coalesce(max(serial), 0) from waf.published_snapshots")}
    import_cfg "$vb"
    out=$(mc panel-publish --state "$V2TEST_DIR/run/totp-state.json" --email "$OWNER_EMAIL" --password-file "$pwf" \
        --cert "$V2TEST_DIR/clients/owner-laptop.crt" --key "$V2TEST_DIR/clients/owner-laptop.key" 2>&1 | tail -1)
    local s2=""
    wait_for 40 bash -c "[[ \$(docker exec $(cname waf-db) psql -U waf -d waf -tAX -c 'select coalesce(max(serial), 0) from waf.published_snapshots') -gt ${s0:-0} ]]" \
        && s2=$(psql_waf "select max(serial) from waf.published_snapshots")
    local blocked=""
    for i in $(seq 15); do
        [[ $(jf "$(gw_get /contact "$(ray)")" status) == 404 ]] && { blocked=404; break; }
        sleep 2
    done
    ok "$([[ -n $s2 && $blocked == 404 ]]; echo $?)" 5.5 "second publish (deny /contact) accepted: /contact now 404 decoy" "serial=$s2 contact=${blocked:-still 200} publish=$out"
    printf '%s' "$(envelope_get)" > "$V2TEST_DIR/run/env2.json"

    # Attacker with Redis write access (the publisher's ACL user - the panel user cannot SET, see 6.x).
    docker stop "$(cname waf-publisher)" >/dev/null   # it would otherwise restore the key within 5 s
    local kind ts lines
    python3 - "$V2TEST_DIR/run" <<'PY'
import base64, json, sys, os
d = sys.argv[1]
e2 = json.load(open(os.path.join(d, "env2.json")))
snap = json.loads(base64.b64decode(e2["snapshot_b64"]))
# tampered: same signature, snapshot changed (deny path removed, serial raised)
t = dict(snap); t["serial"] = snap["serial"] + 1000
for app in t["apps"]["apps"]:
    app["deny_paths"] = [p for p in app["deny_paths"] if p != "/contact"]
raw = json.dumps(t, sort_keys=True, separators=(",", ":")).encode()
json.dump({**e2, "snapshot_b64": base64.b64encode(raw).decode()}, open(os.path.join(d, "env-tampered.json"), "w"), separators=(",", ":"))
json.dump({**e2, "key_id": "evil"}, open(os.path.join(d, "env-unknownkey.json"), "w"), separators=(",", ":"))
PY
    cp "$V2TEST_DIR/run/env1.json" "$V2TEST_DIR/run/env-replayed.json"
    for kind in tampered replayed unknownkey; do
        ts=$(since_now); sleep 1
        out=$(python3 "$REPO/infra/test/resp.py" AUTH publisher "@file:$V2TEST_DIR/secrets/waf_redis_publisher_password" -- \
              SET waf:config:current "@file:$V2TEST_DIR/run/env-$kind.json" | redis_raw | tr '\n' ' ')
        lines=""
        wait_for 20 bash -c "docker logs --since $ts $(cname waf-gateway) 2>&1 | grep -q config_rejected" \
            && lines=$(docker logs --since "$ts" "$(cname waf-gateway)" 2>&1 | grep -o 'config_rejected [a-z_]*' | sort | uniq -c | tr '\n' ' ')
        local still; still=$(jf "$(gw_get /contact "$(ray)")" status); local hz; hz=$(jf "$(gw_get /healthz "$(ray)")" status)
        ok "$([[ -n $lines && $still == 404 && $hz == 200 ]]; echo $?)" "5.6.$kind" "$kind envelope rejected by the gateway; previous config kept and serving" "redis write: $out | gateway: ${lines:-no config_rejected in 20 s} | /contact=$still /healthz=$hz"
    done
    docker start "$(cname waf-publisher)" >/dev/null
    local restored=""
    wait_for 40 bash -c "docker logs $(cname waf-publisher) 2>&1 | grep -q 'restore: serial'" && restored=$(logs_of waf-publisher | grep 'restore: serial' | tail -1)
    ok "$([[ -n $restored ]]; echo $?)" 5.7 "waf-publisher restores the signed key after tampering (new serial)" "${restored:-no restore within 40 s}"

    # Leave the stack as section 2 expects it, so the suite can run again on the same volumes.
    local base; base=$(publish_baseline)
    ok "$([[ $base == restored* ]]; echo $?)" 5.8 "baseline apps.json published again (/contact 200, www host 404 decoy): suite re-runnable" "$base"
}

# Publish the unmodified apps.json through the panel and wait until the gateway serves it.
publish_baseline() {
    local pwf="$V2TEST_DIR/panel-owner-password" out i contact="" www=""
    import_cfg "$V2TEST_DIR/apps.json" >/dev/null
    out=$(mc panel-publish --state "$V2TEST_DIR/run/totp-state.json" --email "$OWNER_EMAIL" --password-file "$pwf" \
        --cert "$V2TEST_DIR/clients/owner-laptop.crt" --key "$V2TEST_DIR/clients/owner-laptop.key" 2>&1 | tail -1)
    for i in $(seq 30); do
        contact=$(jf "$(gw_get /contact "$(ray)")" status); www=$(jf "$(gw_get /healthz "$(ray)" "www.$PUBLIC_HOST")" status)
        [[ $contact == 200 && $www == 404 ]] && { echo "restored: /contact=$contact www=$www"; return 0; }
        sleep 2
    done
    echo "not restored: /contact=$contact www=$www publish=$out"
    return 1
}

cmd_reset_config() {
    guard
    [[ -f $V2TEST_DIR/compose.env ]] || die "not prepared/up"
    [[ -f $V2TEST_DIR/run/totp-state.json ]] || die "no panel session state yet (run.sh test 5 enrols the owner first)"
    publish_baseline
}

import_cfg() {
    docker exec -i "$(cname waf-panel)" python -c "import sys,pathlib; pathlib.Path('/tmp/v2test-apps.json').write_bytes(sys.stdin.buffer.read())" < "$1"
    docker exec "$(cname waf-panel)" python -m panels.waf_panel.cli import-config --apps /tmp/v2test-apps.json 2>&1 | tail -1
}

t6_acl() {
    log "6. waf-redis ACLs at runtime"
    local out
    out=$(printf 'SET waf:config:current x\nGET waf:config:current\n' | redis_as gateway 2>&1 | tr '\n' ' ')
    ok "$([[ $out == OK\ NOPERM*set* && $(grep -o NOPERM <<< "$out" | wc -l) == 1 ]]; echo $?)" 6.1 "gateway user: SET waf:config:current refused, GET allowed (no NOPERM; value or nil)" "$(sed -E 's/"snapshot_b64":"[^"]{0,}"/"snapshot_b64":"..."/; s/"sig_b64":"[^"]*"/"sig_b64":"..."/' <<< "${out:0:300}")"
    out=$(printf 'XADD waf:config:current * e x\nGET waf:events\nKEYS *\n' | redis_as gateway 2>&1 | tr '\n' ' ')
    ok "$([[ $(grep -o NOPERM <<< "$out" | wc -l) == 3 ]]; echo $?)" 6.2 "gateway user: XADD outside the streams, GET on a stream, KEYS refused" "$out"
    out=$(printf 'SET waf:config:current x\n' | redis_as panel 2>&1 | tr '\n' ' ')
    ok "$([[ $out == *NOPERM* ]]; echo $?)" 6.3 "panel user cannot SET waf:config:current" "$out"
    out=$(printf 'XADD waf:events * e x\nGET waf:events\n' | redis_as publisher 2>&1 | tr '\n' ' ')
    ok "$([[ $(grep -o NOPERM <<< "$out" | wc -l) == 2 ]]; echo $?)" 6.4 "publisher user cannot touch the event streams" "$out"
    out=$(docker exec "$(cname waf-redis)" sh -c 'printf "PING\nGET waf:config:current\nAUTH default x\n" | redis-cli --no-auth-warning' 2>&1 | tr '\n' ' ')
    ok "$([[ $out == *NOAUTH* && $out != *PONG* ]]; echo $?)" 6.5 "default user refused (no unauthenticated access)" "$out"
}

t7_status() {
    log "7. infra-status API (from infra-admin, the only client on the status network)"
    local out svc
    out=$(pyprobe infra-admin infra-status GET /v1/containers)
    local check; check=$(python3 - "$out" "$(services | tr '\n' ' ')" <<'PY'
import json, sys
r = json.loads(sys.argv[1]); want = set(sys.argv[2].split())
def keys(o):
    if isinstance(o, dict):
        for k, v in o.items():
            yield k; yield from keys(v)
    elif isinstance(o, list):
        for v in o: yield from keys(v)
body = r["body"]
got = {c.get("service") for c in body} if isinstance(body, list) else set()
bad = {k for k in keys(body) if k.lower() in {"env", "cmd", "mounts", "args", "config", "labels"}}
print(f"status={r['status']} services={len(got)} missing={sorted(want - got)} forbidden_keys={sorted(bad)} fields={sorted(body[0]) if body else []}")
PY
)
    ok "$([[ $check == status=200*"missing=[]"*"forbidden_keys=[]"* ]]; echo $?)" 7.1 "GET /v1/containers with token lists the v2test services, no Env/Cmd/Mounts" "$check"
    out=$(pyprobe infra-admin infra-status --no-token GET /v1/containers)
    ok "$([[ $(jf "$out" status) == 401 ]]; echo $?)" 7.2 "no token -> 401" "$out"
    local p
    for p in /v1/stats /v1/networks /v1/host; do
        out=$(pyprobe infra-admin infra-status GET "$p")
        ok "$([[ $(jf "$out" status) == 200 ]]; echo $?)" "7.3$p" "GET $p with token -> 200" "$(head -c 200 <<< "$out")"
    done
    local before after
    before=$(docker inspect -f '{{.State.StartedAt}}' "$(cname scheduler)")
    out=$(pyprobe infra-admin infra-status POST /v1/restart/scheduler '{"actor":"v2test","request_id":"v2t-restart-1"}')
    sleep 2; after=$(docker inspect -f '{{.State.StartedAt}}' "$(cname scheduler)")
    ok "$([[ $(jf "$out" status) == 202 && $before != "$after" ]]; echo $?)" 7.4 "restart of an allow-listed service (scheduler) works" "$out started_at $before -> $after | socket-proxy: $(logs_of socket-proxy | grep -i restart | tail -1 | head -c 200)"
    for svc in db socket-proxy infra-status; do
        out=$(pyprobe infra-admin infra-status POST "/v1/restart/$svc" '{"actor":"v2test","request_id":"v2t-restart-2"}')
        ok "$([[ $(jf "$out" status) == 403 ]]; echo $?)" "7.5.$svc" "restart of $svc refused" "$out"
    done
}

t8_hardening() {
    log "8. container hardening at runtime (docker inspect + id -u)"
    local c line bad="" rows=""
    for c in $(docker ps --filter "label=com.docker.compose.project=$PROJECT" --format '{{.Names}}' | sort); do
        line=$(docker inspect -f '{{.Config.User}}|{{.HostConfig.ReadonlyRootfs}}|{{json .HostConfig.SecurityOpt}}|{{json .HostConfig.CapDrop}}|{{json .HostConfig.CapAdd}}|{{.HostConfig.Memory}}|{{.HostConfig.PidsLimit}}|{{.HostConfig.NanoCpus}}|{{.HostConfig.Privileged}}' "$c")
        local uid; uid=$(docker exec "$c" id -u 2>/dev/null || echo "?")
        IFS='|' read -r user ro sec drop add mem pids cpus priv <<< "$line"
        local why=""
        [[ $ro == true ]] || why+=" rw-rootfs"
        [[ $sec == *no-new-privileges* ]] || why+=" no-nnp"
        [[ $drop == *ALL* ]] || why+=" caps-not-dropped"
        [[ $add == null || $add == '[]' ]] || why+=" capadd=$add"
        [[ $mem -gt 0 ]] || why+=" no-mem-limit"
        [[ ${pids:-0} -gt 0 ]] || why+=" no-pids-limit"
        [[ $cpus -gt 0 ]] || why+=" no-cpu-limit"
        [[ $priv == false ]] || why+=" privileged"
        if [[ $uid == 0 ]]; then
            [[ $c == "$(cname socket-proxy)" ]] && why+="" || why+=" runs-as-root"
        fi
        local sock; sock=$(docker inspect -f '{{range .Mounts}}{{.Source}} {{end}}' "$c" | grep -c docker.sock)
        [[ $sock == 0 || $c == "$(cname socket-proxy)" ]] || why+=" docker-socket"
        rows+="${c#"$PROJECT"-}:uid=$uid,mem=$((mem/1048576))m,pids=$pids${why:+,BAD:$why}; "
        [[ -n $why ]] && bad+=" ${c#"$PROJECT"-}($why)"
    done
    ok "$([[ -z $bad ]]; echo $?)" 8.1 "every container: read-only rootfs, no-new-privileges, cap_drop ALL, no cap_add, mem/pids/cpu limits, non-root (socket-proxy root by design, D1), docker.sock only in socket-proxy" "${bad:+FAILED:$bad | }$rows"
}

cmd_test() {
    guard
    [[ -f $V2TEST_DIR/compose.env ]] || die "not prepared/up"
    local only=${1:-all}
    case $only in all|1) t1_health ;; esac
    case $only in all|2) t2_public ;; esac
    case $only in all|3) t3_bypass ;; esac
    case $only in all|4) t4_mgmt ;; esac
    case $only in all|6) t6_acl ;; esac
    case $only in all|5) t5_config ;; esac
    case $only in all|7) t7_status ;; esac
    case $only in all|8) t8_hardening ;; esac
    log "summary (mode: $([[ $WORKAROUNDS == 1 ]] && echo 'WORKAROUNDS W1+W2' || echo strict))"
    local r p=0 f=0
    for r in "${RESULTS[@]}"; do
        IFS='|' read -r st id desc _ <<< "$r"
        printf '%-4s %-12s %s\n' "$st" "$id" "$desc"
        [[ $st == PASS ]] && p=$((p + 1)) || f=$((f + 1))
    done
    echo "PASS=$p FAIL=$f"
    [[ $f == 0 ]]
}

case ${1:-} in
    build) cmd_build ;;
    prepare) cmd_prepare ;;
    up) cmd_up ;;
    reset-config) cmd_reset_config ;;
    test) shift; cmd_test "${1:-all}" ;;
    down) shift; cmd_down "${1:-}" ;;
    all) cmd_build && cmd_up && { cmd_test; rc=$?; cmd_down; exit $rc; } ;;
    *) sed -n '3,29p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
