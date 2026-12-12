# shellcheck shell=bash
# Post-install checks for the platform installer (phase `test`; ADR-019 contract section 1).
# Sourced by infra/installer/install.sh (needs lib.sh and the resolved answers). Read-only: it inspects
# containers, runs probes inside them, and starts one throw-away probe container on the edge network
# (removed on exit, no capabilities, read-only, the same address plan as infra/deploy SMOKE_*).
#
# Output: one line per check (PASS / FAIL / SKIP with evidence), then a table. chk_run returns 1 when
# any check FAILed. Evidence never contains secrets: status codes, container states, exception names.

declare -a CHK_RESULTS=()

chk_record() { # PASS|FAIL|SKIP id description evidence
    CHK_RESULTS+=("$1|$2|$3|$4")
    printf '%-4s  %-6s %s\n      %s\n' "$1" "$2" "$3" "$4"
    _inst_logfile "$(date -u +%Y-%m-%dT%H:%M:%SZ) install[test]: $1 $2 $3 ($4)"
}

chk_table() {
    local r st id desc fails=0 passes=0 skips=0
    printf '\n%-4s  %-6s %s\n' RES ID CHECK
    printf '%s\n' '----  ------ -----------------------------------------------------------------'
    for r in "${CHK_RESULTS[@]}"; do
        IFS='|' read -r st id desc _ <<< "$r"
        printf '%-4s  %-6s %s\n' "$st" "$id" "$desc"
        case $st in PASS) passes=$((passes + 1)) ;; FAIL) fails=$((fails + 1)) ;; *) skips=$((skips + 1)) ;; esac
    done
    printf '\n%s PASS, %s FAIL, %s SKIP\n' "$passes" "$fails" "$skips"
    (( fails == 0 ))
}

# 1. Every service of the project: one-shots exited 0, the rest running and healthy (or no healthcheck).
chk_services() {
    local s st n=0 skip_reason
    while IFS= read -r s; do
        [[ -n $s ]] || continue
        n=$((n + 1))
        st=$(inst_cstate "$s")
        skip_reason=""
        if [[ $s == cloudflared && ${ANS[MODE]} == lab ]]; then
            skip_reason="lab mode: the tunnel is not started"
        elif [[ $s == mgmt-gateway && $st == missing ]] && ! inst_wg_addr_present "${ANS[WG_ADDR]}"; then
            skip_reason="${ANS[WG_ADDR]} not on this host yet (WireGuard); re-run --only deploy,test after it"
        fi
        if [[ -n $skip_reason ]]; then
            if [[ $st == missing ]]; then chk_record SKIP "1.$n" "service $s" "$skip_reason"; continue; fi
        fi
        if inst_in_list "$s" "${INST_ONESHOT[@]}"; then
            if [[ $st == exited/0/* ]]; then chk_record PASS "1.$n" "one-shot $s completed" "$st"
            else chk_record FAIL "1.$n" "one-shot $s completed" "$st"; fi
        else
            case $st in
                running/*/healthy) chk_record PASS "1.$n" "service $s healthy" "$st" ;;
                running/*/none) chk_record PASS "1.$n" "service $s running (no healthcheck by design)" "$st" ;;
                *) chk_record FAIL "1.$n" "service $s healthy" "$st" ;;
            esac
        fi
    done < <(inst_services)
    (( n > 0 )) || chk_record FAIL 1.0 "compose services listed" "docker compose config --services returned nothing"
}

# 2. HTTP on the container's loopback with the image's own python (same probe as the deploy smoke).
chk_exec_http() { # id service port path
    local id=$1 svc=$2 port=$3 path=$4 out
    if [[ $(inst_cstate "$svc") != running/* ]]; then chk_record FAIL "$id" "$svc $path -> 200" "container not running"; return; fi
    out=$(inst_compose exec -T "$svc" python -c \
        "import sys,urllib.request,urllib.error
try:
    print(urllib.request.urlopen('http://127.0.0.1:${port}${path}', timeout=5).status)
except urllib.error.HTTPError as e:
    print(e.code)
except Exception as e:
    print('ERR', type(e).__name__)" 2>/dev/null | tail -n1 || true)
    if [[ $out == 200 ]]; then chk_record PASS "$id" "$svc $path -> 200" "status=$out"
    else chk_record FAIL "$id" "$svc $path -> 200" "status=${out:-no output}"; fi
}

chk_gateway_health() {
    if [[ $(inst_cstate waf-gateway) != running/* ]]; then chk_record FAIL 3.1 "waf-gateway /waf-health" "container not running"; return; fi
    if inst_compose exec -T waf-gateway wget -q -T 5 -O /dev/null http://127.0.0.1:8080/waf-health >/dev/null 2>&1; then
        chk_record PASS 3.1 "waf-gateway /waf-health (loopback 8080)" "wget exit 0"
    else
        chk_record FAIL 3.1 "waf-gateway /waf-health (loopback 8080)" "wget failed"
    fi
}

# Probe client: python from the platform-panels image in a throw-away container on the edge network.
# Prints the HTTP status (redirects are NOT followed) or "ERR <exception>".
read -r -d '' CHK_HTTP_PROBE <<'PY' || true
import sys, urllib.request, urllib.error
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None
opener = urllib.request.build_opener(NoRedirect)
req = urllib.request.Request(sys.argv[1], headers={"Host": sys.argv[2], "User-Agent": "platform-installer-check"})
try:
    print(opener.open(req, timeout=8).status)
except urllib.error.HTTPError as e:
    print(e.code)
except Exception as e:
    print("ERR", type(e).__name__)
PY

chk_edge_probe() { # path host -> status on stdout
    docker run --rm --log-driver none --network "$INST_EDGE_NETWORK" --ip "$INST_EDGE_PROBE_IP" \
        --read-only --cap-drop ALL --security-opt no-new-privileges --user 65534:65534 \
        --pids-limit 32 --memory 64m --label platform.role=install-check --pull never \
        --entrypoint python "platform-panels:$PANEL_TAG" -I -c "$CHK_HTTP_PROBE" \
        "${INST_GATEWAY_URL}$1" "$2" 2>/dev/null | tail -n1 || true
}

# 4. Through the public gateway, the way cloudflared reaches it: public page 200, /admin denied.
chk_through_gateway() {
    local host=${ANS[PUBLIC_HOST]} out
    if [[ $(inst_cstate waf-gateway) != running/* ]]; then
        chk_record FAIL 4.1 "edge -> waf-gateway Host: $host /healthz -> 200" "waf-gateway not running"
        chk_record FAIL 4.2 "edge -> waf-gateway Host: $host /admin -> not 200" "waf-gateway not running"
        return
    fi
    out=$(chk_edge_probe /healthz "$host")
    if [[ $out == 200 ]]; then chk_record PASS 4.1 "edge -> waf-gateway Host: $host /healthz -> 200 (proxied to shop)" "status=$out"
    else chk_record FAIL 4.1 "edge -> waf-gateway Host: $host /healthz -> 200 (proxied to shop)" "status=${out:-no output}"; fi
    out=$(chk_edge_probe /admin "$host")
    # A real HTTP status other than 200 is required: a dead gateway (ERR) must not count as "denied".
    if [[ $out =~ ^[0-9]{3}$ && $out != 200 ]]; then chk_record PASS 4.2 "edge -> waf-gateway Host: $host /admin -> denied" "status=$out"
    else chk_record FAIL 4.2 "edge -> waf-gateway Host: $host /admin -> denied" "status=${out:-no output}"; fi
}

# 5. mgmt-gateway must refuse a TLS client without a certificate before any panel answers.
read -r -d '' CHK_NOCERT_PROBE <<'PY' || true
import socket, ssl, sys
addr, sni = sys.argv[1], sys.argv[2]
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE   # the server certificate is not under test here; the client certificate is
try:
    sock = socket.create_connection((addr, 443), timeout=8)
except OSError as e:
    print("UNREACHABLE", type(e).__name__)
    sys.exit(0)
try:
    with ctx.wrap_socket(sock, server_hostname=sni) as tls:
        tls.sendall(b"GET /login HTTP/1.1\r\nHost: " + sni.encode() + b"\r\nConnection: close\r\n\r\n")
        data = tls.recv(64)
    line = data.split(b"\r\n", 1)[0].decode("latin-1")
    print("STATUS", line.split(" ")[1] if line.startswith("HTTP/") and " " in line else "none")
except (ssl.SSLError, ConnectionError, OSError) as e:
    print("CLOSED", type(e).__name__)
PY

chk_mgmt_nocert() {
    local out code
    if [[ $(inst_cstate mgmt-gateway) != running/* ]]; then
        if ! inst_wg_addr_present "${ANS[WG_ADDR]}"; then
            chk_record SKIP 5.1 "mgmt-gateway rejects a client without certificate" "not started: ${ANS[WG_ADDR]} not on this host yet"
        else
            chk_record FAIL 5.1 "mgmt-gateway rejects a client without certificate" "mgmt-gateway not running"
        fi
        return
    fi
    out=$(python3 -I -c "$CHK_NOCERT_PROBE" "${ANS[WG_ADDR]}" waf.internal 2>/dev/null || true)
    case $out in
        CLOSED*) chk_record PASS 5.1 "mgmt-gateway rejects a client without certificate" "$out" ;;
        STATUS*)
            code=${out#STATUS }
            if [[ $code =~ ^[23][0-9][0-9]$ ]]; then chk_record FAIL 5.1 "mgmt-gateway rejects a client without certificate" "$out"
            else chk_record PASS 5.1 "mgmt-gateway rejects a client without certificate" "$out"; fi ;;
        *) chk_record FAIL 5.1 "mgmt-gateway rejects a client without certificate" "${out:-no output} (expected a TLS-level rejection)" ;;
    esac
}

chk_run() {
    CHK_RESULTS=()
    if [[ $DRY_RUN == 1 ]]; then
        inst_plan "would check: every service healthy / one-shots exited 0; /healthz and /readyz in shop and web;"
        inst_plan "  waf-gateway /waf-health; edge probe (${INST_EDGE_NETWORK} ${INST_EDGE_PROBE_IP}) -> ${INST_GATEWAY_URL}/healthz Host ${ANS[PUBLIC_HOST]} = 200"
        inst_plan "  and /admin != 200; mgmt-gateway ${ANS[WG_ADDR]}:443 without client certificate = rejected; PASS/FAIL table"
        return 0
    fi
    chk_services
    chk_exec_http 2.1 shop 5000 /healthz
    chk_exec_http 2.2 shop 5000 /readyz
    chk_exec_http 2.3 web 5000 /healthz
    chk_exec_http 2.4 web 5000 /readyz
    chk_gateway_health
    chk_through_gateway
    chk_mgmt_nocert
    chk_table
}
