#!/usr/bin/env bash
# View-only monero-wallet-rpc against the ACTIVE primary node of MONERO_NODES_FILE.
# Spec: docs/superpowers/specs/xmr/04-infra-deployment.md 1.4 and 03-monero-node-access.md 3.2-3.4, 6.2-6.4.
#
# Installed twice in the image (dispatch on the program name):
#   /usr/local/bin/wallet-entrypoint  start the wallet RPC (container ENTRYPOINT)
#   /usr/local/bin/wallet-health      Docker healthcheck: gate marker present and RPC answers get_height
#
# Rules (each one has a case in test_entrypoint.sh):
#   - the daemon is never trusted: untrusted-daemon=1 always; --trusted-daemon (or any argument) is refused;
#   - nodes file checked with the same rules as nodes.load() in the app (03 6.3); clearnet plain HTTP refused;
#   - transport tor: http://<v3>.onion:port only, always through the Tor SOCKS proxy (WALLET_TOR_PROXY). The
#     pinned wallet accepts only an IP literal for --proxy, so a service name is resolved here and the start
#     fails closed when it does not resolve;
#   - two-phase start, so nothing talks to the node before the wallet is proven view-only:
#       phase 1: offline=1, RPC on 127.0.0.1 only, no daemon/proxy/login -> view-only gate + network check -> stop;
#       phase 2: the real config (node, proxy) -> the same gate again -> healthy marker.
#     (no-initial-sync alone does not help: the wallet's auto-refresh contacts the node ~200 ms after start);
#   - view-only gate: query_key spend_key must fail with the watch-only error (-29 on v0.18.5.5) and the
#     primary address must belong to MONERO_NETWORK; anything else exits 70 and the RPC is stopped;
#   - secrets never in argv, environment or logs: the wallet configs and the curl probe configs are 0600 files
#     on the /tmp tmpfs; logs name only the node id and transport; wallet output is filtered so no Monero
#     address (shop's primary address, subaddresses) or .onion host reaches the container log.
#
# Environment:
#   MONERO_NETWORK       mainnet | stagenet                      (required)
#   MONERO_NODES_FILE    nodes file (compose config, read-only)   (required)
#   WALLET_RPC_BIND_IP   IPv4 the RPC listens on (wallet network) (required)
#   WALLET_TOR_PROXY     <ip-or-name>:<port> of the Tor SOCKS port (required for transport tor)
#   MONERO_SECRETS_DIR   default /run/secrets  (xmr_wallet_rpc_password, xmr_wallet_password, monero_node_<id>)
#   MONERO_WALLET_DIR    default /wallet       MONERO_WALLET_FILE  default merchant
#   WALLET_RUNTIME_DIR   default /tmp/wallet-rpc (must be on tmpfs)
#   WALLET_START_TIMEOUT seconds to wait for the RPC to answer, default 120
#
# Exit codes: 64 bad environment or arguments, 78 bad nodes file or secrets, 70 wallet failed or gate refused.
set -Eeuo pipefail
umask 077

readonly EX_USAGE=64 EX_SOFTWARE=70 EX_CONFIG=78
readonly RPC_PORT=18083 RPC_USER=moneropay
prog=${0##*/}

die() { echo "wallet-entrypoint: $1" >&2; exit "${2:-$EX_CONFIG}"; }

RUN_DIR=${WALLET_RUNTIME_DIR:-/tmp/wallet-rpc}
[[ $RUN_DIR =~ ^/[A-Za-z0-9._/-]{1,200}$ && $RUN_DIR != *..* ]] || die "WALLET_RUNTIME_DIR invalid" "$EX_USAGE"
readonly RUN_DIR CONF=$RUN_DIR/wallet-rpc.conf PROBE=$RUN_DIR/probe.curl MARKER=$RUN_DIR/view-only.ok
readonly GATE_CONF=$RUN_DIR/wallet-rpc-gate.conf GATE_PROBE=$RUN_DIR/probe-gate.curl GATE_PORT=18084
probe=$PROBE

# JSON-RPC call through a 0600 curl config ($probe: digest login + URL live in it, never in argv).
rpc() {
  local params=${2-}
  [[ -n $params ]] || params='{}'
  local body
  body=$(jq -cn --arg m "$1" --argjson p "$params" '{jsonrpc: "2.0", id: "0", method: $m, params: $p}')
  curl -K "$probe" -H 'Content-Type: application/json' --data-binary "$body"
}

# ------------------------------------------------------------------ wallet-health (Docker healthcheck)
if [[ $prog == wallet-health ]]; then
  [[ -f $MARKER && -r $PROBE ]] || exit 1
  rpc get_height 2>/dev/null | jq -e '.result.height | type == "number" and . > 0' >/dev/null || exit 1
  exit 0
fi

# ------------------------------------------------------------------ arguments: none accepted
for arg in "$@"; do
  case $arg in
    --trusted-daemon* | -trusted-daemon* | trusted-daemon*)
      die "refusing --trusted-daemon: the daemon is never trusted (spec 03 3.2)" "$EX_USAGE" ;;
    *) die "unexpected argument; configuration comes only from MONERO_NODES_FILE and the environment" "$EX_USAGE" ;;
  esac
done

# ------------------------------------------------------------------ environment
: "${MONERO_NETWORK:?}" "${MONERO_NODES_FILE:?}" "${WALLET_RPC_BIND_IP:?}"
case $MONERO_NETWORK in
  mainnet)  net_line='';             addr_re='^4[1-9A-HJ-NP-Za-km-z]{94}$' ;;
  stagenet) net_line='stagenet=1';   addr_re='^5[1-9A-HJ-NP-Za-km-z]{94}$' ;;
  *) die "MONERO_NETWORK must be mainnet or stagenet" "$EX_USAGE" ;;
esac
ipv4_re='^((25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])\.){3}(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])$'
[[ $WALLET_RPC_BIND_IP =~ $ipv4_re ]] || die "WALLET_RPC_BIND_IP must be an IPv4 address" "$EX_USAGE"
WALLET_DIR=${MONERO_WALLET_DIR:-/wallet}
WALLET_FILE=${MONERO_WALLET_FILE:-merchant}
SECRETS=${MONERO_SECRETS_DIR:-/run/secrets}
[[ $WALLET_DIR =~ ^/[A-Za-z0-9._/-]{1,200}$ && $WALLET_DIR != *..* ]] || die "MONERO_WALLET_DIR invalid" "$EX_USAGE"
[[ $SECRETS =~ ^/[A-Za-z0-9._/-]{1,200}$ && $SECRETS != *..* ]] || die "MONERO_SECRETS_DIR invalid" "$EX_USAGE"
[[ $WALLET_FILE =~ ^[A-Za-z0-9_-]{1,64}$ ]] || die "MONERO_WALLET_FILE invalid" "$EX_USAGE"
START_TIMEOUT=${WALLET_START_TIMEOUT:-120}
[[ $START_TIMEOUT =~ ^[1-9][0-9]{0,3}$ ]] || die "WALLET_START_TIMEOUT must be 1-9999 seconds" "$EX_USAGE"

# ------------------------------------------------------------------ nodes file (same rules as nodes.load, 03 6.3)
f=$MONERO_NODES_FILE
[[ -f $f && -r $f ]] || die "nodes file not readable"
(( $(wc -c < "$f") <= 65536 )) || die "nodes file larger than 64 KiB"
jq -e . "$f" >/dev/null 2>&1 || die "nodes file is not valid JSON"

nodes_rules=$(cat <<'JQ'
def str: type == "string";
def port_ok: (capture(":(?<p>[0-9]{1,5})$").p | tonumber) as $p | $p >= 1 and $p <= 65535;
def url_ok:
  if .transport == "tor" then
    (.url | str) and (.url | test("^http://[a-z2-7]{56}\\.onion:[0-9]{1,5}$")) and (.url | port_ok)
  elif .transport == "tls" then
    (.url | str) and (.url | test("^https://[A-Za-z0-9.-]{1,253}:[0-9]{1,5}$"))
      and (.url | test("\\.onion:") | not) and (.url | port_ok)
  elif .transport == "docker" then
    (.url | str) and (.url | test("^http://[a-z][a-z0-9-]{0,62}:[0-9]{1,5}$"))
      and (.url | test("^http://localhost:") | not) and (.url | port_ok)
  else false end;
def node_errors:
  if type != "object" then "node entry is not an object"
  elif ((.id | str) and (.id | test("^[a-z0-9-]{1,40}$"))) | not then "node id invalid"
  else .id as $id |
    (if .role == "primary" or .role == "witness" then empty else "node \($id): role must be primary or witness" end),
    (if (.operator | str) and (.operator | length) >= 1 and (.operator | length) <= 64 then empty
     else "node \($id): operator missing" end),
    (if has("active") and (.active | type) != "boolean" then "node \($id): active must be true or false" else empty end),
    (if .transport == "tor" or .transport == "tls" or .transport == "docker" then
       (if url_ok then empty
        elif .transport == "tor" then "node \($id): transport tor needs http://<56-char v3>.onion:<port> (clearnet HTTP is refused)"
        elif .transport == "tls" then "node \($id): transport tls needs https://<host>:<port>"
        else "node \($id): transport docker needs http://<service-name>:<port>" end)
     else "node \($id): unknown transport (tor, tls or docker)" end),
    (if .transport == "tls" and ((.tls_fingerprints | type) != "array" or (.tls_fingerprints | length) == 0
         or ([.tls_fingerprints[] | select((str and test("^sha256:[0-9a-fA-F]{64}$")) | not)] | length) > 0)
     then "node \($id): transport tls requires tls_fingerprints [\"sha256:<64 hex>\"]" else empty end),
    (if has("secret") and (((.secret | str) and (.secret | test("^monero_node_[a-z0-9_]{1,40}$"))) | not)
     then "node \($id): secret must be monero_node_<name>" else empty end),
    (if has("witness_required") and .witness_required == false and .operator != "self"
     then "node \($id): witness_required=false is allowed only for operator self" else empty end)
  end;
if type != "object" then "nodes file: not a JSON object"
elif .version != 1 then "nodes file: version must be 1"
elif .network != $net then "nodes file: network does not match MONERO_NETWORK"
elif (.nodes | type) != "array" then "nodes file: nodes must be a list"
else
  (.nodes[] | node_errors),
  ([.nodes[] | objects | .id] | if length != (unique | length) then "nodes file: duplicate node id" else empty end),
  ([.nodes[] | objects | select(.role == "primary" and .active == true)] | length
    | if . != 1 then "nodes file: need exactly one active primary (found \(.))" else empty end),
  ([.nodes[] | objects | select(.role == "witness")] | length
    | if . < 2 then "nodes file: need at least 2 witnesses (found \(.))" else empty end),
  ([.nodes[] | objects | select(.role == "primary") | .operator] | unique) as $po
    | ([.nodes[] | objects | select(.role == "witness") | .operator] | unique) as $wo
    | if ([$po[] | select(. as $o | $wo | index([$o]))] | length) > 0
      then "nodes file: primary and witness pools share an operator" else empty end
end
JQ
)
first_error=$(jq -r --arg net "$MONERO_NETWORK" "[$nodes_rules] | first // empty" "$f") \
  || die "nodes file could not be checked"
[[ -z $first_error ]] || die "$first_error"

node=$(jq -c '.nodes[] | objects | select(.role == "primary" and .active == true)' "$f")
id=$(jq -r .id <<<"$node")
transport=$(jq -r .transport <<<"$node")
url=$(jq -r .url <<<"$node")
daemon_addr=${url#*://}

# ------------------------------------------------------------------ transport -> daemon connection settings
proxy_line='' fp_lines=''
case $transport in
  tor)
    # Always through Tor. The pinned monero-wallet-rpc (v0.18.5.5) takes only an IP literal for --proxy
    # ("tor:9050" -> "Invalid address specified for --proxy"), so a service name is resolved here. Checked on
    # v0.18.5.5: "<ip>:<port>" speaks SOCKS4a, "socks5://<ip>:<port>" speaks SOCKS5; the .onion name of the
    # daemon is passed to the proxy unresolved. SOCKS5 it is (Tor resolves, nothing leaks to local DNS).
    tp=${WALLET_TOR_PROXY:-}
    [[ -n $tp ]] || die "node $id: transport tor requires WALLET_TOR_PROXY (Tor SOCKS <ip-or-name>:<port>)" "$EX_USAGE"
    [[ $tp =~ ^([A-Za-z0-9.-]{1,253}):([0-9]{1,5})$ ]] || die "WALLET_TOR_PROXY must be <ip-or-name>:<port>" "$EX_USAGE"
    proxy_host=${BASH_REMATCH[1]} proxy_port=${BASH_REMATCH[2]}
    (( proxy_port >= 1 && proxy_port <= 65535 )) || die "WALLET_TOR_PROXY port out of range" "$EX_USAGE"
    if [[ $proxy_host =~ $ipv4_re ]]; then
      proxy_ip=$proxy_host
    else
      [[ $proxy_host != *.onion ]] || die "WALLET_TOR_PROXY must not be an .onion name" "$EX_USAGE"
      proxy_ip=$(getent ahostsv4 "$proxy_host" 2>/dev/null | awk 'NR == 1 { print $1 }') || proxy_ip=''
      [[ $proxy_ip =~ $ipv4_re ]] \
        || die "WALLET_TOR_PROXY host does not resolve to an IPv4 address; refusing to start without Tor" "$EX_CONFIG"
    fi
    proxy_line="proxy=socks5://${proxy_ip}:${proxy_port}"
    ssl=disabled ;;
  tls)
    # Reachable only with the emergency node-tls overlay (spec 04 2.5). Fingerprints without the sha256: prefix.
    fp_lines=$(jq -r '.tls_fingerprints[] | sub("^sha256:"; "") | "daemon-ssl-allowed-fingerprints=" + .' <<<"$node")
    ssl=enabled ;;
  docker)
    ssl=disabled ;;
esac

# ------------------------------------------------------------------ secrets (files only)
read_secret() { # path -> stdout, one line without CR/LF
  [[ -f $1 && -r $1 ]] || return 1
  tr -d '\r\n' < "$1"
}
rpc_pw=$(read_secret "$SECRETS/xmr_wallet_rpc_password") || die "wallet RPC password secret missing"
[[ $rpc_pw =~ ^[A-Za-z0-9]{32,128}$ ]] || die "wallet RPC password must be 32-128 letters/digits (openssl rand -hex 32)"
[[ -f $SECRETS/xmr_wallet_password && -r $SECRETS/xmr_wallet_password ]] || die "wallet password secret missing"
login_line=''
sec=$(jq -r '.secret // empty' <<<"$node")
if [[ -n $sec ]]; then
  login=$(read_secret "$SECRETS/$sec") || die "node $id: secret file missing"
  # Boost config files treat '#' as a comment and whitespace would split the value.
  [[ $login =~ ^[^[:space:]#:]{1,128}(:[^[:space:]#]{1,256})?$ ]] || die "node $id: secret must be user[:password] without spaces or #"
  login_line="daemon-login=$login"
  unset login
fi
[[ -f $WALLET_DIR/$WALLET_FILE.keys ]] || die "view-only wallet $WALLET_FILE not found in $WALLET_DIR (runbook spec 04 5.3)"

# ------------------------------------------------------------------ runtime files (tmpfs, 0700/0600)
mkdir -p -- "$RUN_DIR"
[[ -d $RUN_DIR && ! -L $RUN_DIR && -O $RUN_DIR ]] || die "WALLET_RUNTIME_DIR is not a directory owned by this user"
chmod 0700 -- "$RUN_DIR"
rm -f -- "$MARKER" "$CONF" "$PROBE" "$GATE_CONF" "$GATE_PROBE"

# Keys are the long option names of monero-wallet-rpc (boost config file, key=value).
common_conf() {
  printf '%s\n' "$net_line" "rpc-login=$RPC_USER:$rpc_pw"
  printf '%s\n' "wallet-file=$WALLET_DIR/$WALLET_FILE" "password-file=$SECRETS/xmr_wallet_password"
  printf '%s\n' "untrusted-daemon=1" "no-initial-sync=1" "non-interactive=1"
  printf '%s\n' "log-level=0" "log-file=$RUN_DIR/wallet-rpc.log" "max-log-file-size=10485760" "max-log-files=2"
  printf '%s\n' "shared-ringdb-dir=$RUN_DIR/ringdb"
}
write_probe() { # file ip port
  printf '%s\n' "user = \"$RPC_USER:$rpc_pw\"" digest silent show-error fail 'max-time = 8' 'connect-timeout = 3' \
    'noproxy = "*"' 'proto = "=http"' "url = \"http://$2:$3/json_rpc\"" > "$1"
}

# Phase 1 config: offline, loopback only - no daemon address, proxy or node login at all.
{
  common_conf
  printf '%s\n' "offline=1" "rpc-bind-ip=127.0.0.1" "rpc-bind-port=$GATE_PORT"
} | grep -v '^$' > "$GATE_CONF"
write_probe "$GATE_PROBE" 127.0.0.1 "$GATE_PORT"
if grep -Eq '^(daemon-|proxy=)' "$GATE_CONF"; then die "internal: node settings in the offline gate config" "$EX_SOFTWARE"; fi

# ------------------------------------------------------------------ start, gate, serve
# Wallet output is filtered: v0.18.5.5 prints "Loaded wallet keys file, with public address: ..." at start.
redact() {
  sed -uE -e 's/[4578][1-9A-HJ-NP-Za-km-z]{94}([1-9A-HJ-NP-Za-km-z]{11})?/<address>/g' \
          -e 's/[a-z2-7]{56}\.onion/<onion>/g'
}
pid=''
start_wallet() { # config file -> $pid = the wallet itself (the redirection is set up in the child before exec)
  monero-wallet-rpc --config-file "$1" > >(redact) 2>&1 &
  pid=$!
}
stop_wallet() {
  [[ -n $pid ]] || return 0
  kill -TERM "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
  pid=''
}
trap 'stop_wallet; exit 143' TERM INT

wait_rpc() {
  local deadline=$((SECONDS + START_TIMEOUT)) rc
  until rpc get_version 2>/dev/null | jq -e '.result.version | type == "number"' >/dev/null 2>&1; do
    if ! kill -0 "$pid" 2>/dev/null; then
      rc=0; wait "$pid" || rc=$?
      pid=''
      die "monero-wallet-rpc exited during start (status $rc)" "$EX_SOFTWARE"
    fi
    (( SECONDS < deadline )) || { stop_wallet; die "wallet RPC did not answer within ${START_TIMEOUT}s" "$EX_SOFTWARE"; }
    sleep 1
  done
}

# View-only gate (MD 4.2, S-18): only the watch-only error (-29, checked on v0.18.5.5) passes. A key in the
# answer (any value, all zeros included), another error, or no/invalid answer refuses. Nothing is printed.
view_only_gate() {
  local gate addr
  gate=$(rpc query_key '{"key_type":"spend_key"}' 2>/dev/null) || gate=''
  if ! jq -e '.error.code == -29' >/dev/null 2>&1 <<<"$gate"; then
    stop_wallet
    if jq -e '.result.key | type == "string"' >/dev/null 2>&1 <<<"$gate"; then
      die "SPEND KEY PRESENT - refusing to serve a spendable wallet (CRITICAL)" "$EX_SOFTWARE"
    fi
    die "view-only gate could not be evaluated - refusing to serve" "$EX_SOFTWARE"
  fi
  addr=$(rpc get_address '{"account_index":0}' 2>/dev/null | jq -r '.result.address // empty' 2>/dev/null) || addr=''
  if [[ ! $addr =~ $addr_re ]]; then
    stop_wallet
    die "wallet network does not match MONERO_NETWORK=$MONERO_NETWORK" "$EX_SOFTWARE"
  fi
}

# Phase 1: offline gate. A spendable or wrong-network wallet stops here, before any node is contacted.
probe=$GATE_PROBE
start_wallet "$GATE_CONF"
wait_rpc
view_only_gate
stop_wallet
rm -f -- "$GATE_CONF" "$GATE_PROBE"
echo "wallet-entrypoint: phase 1 (offline gate) passed"

# Phase 2: the online config is written only now; the gate runs again before the healthy marker.
bind_line="rpc-bind-ip=$WALLET_RPC_BIND_IP"
[[ $WALLET_RPC_BIND_IP == 127.* ]] || bind_line+=$'\nconfirm-external-bind=1'
{
  common_conf
  printf '%s\n' "$bind_line" "rpc-bind-port=$RPC_PORT"
  printf '%s\n' "daemon-address=$daemon_addr" "daemon-ssl=$ssl"
  printf '%s\n' "$proxy_line" "$fp_lines" "$login_line"
} | grep -v '^$' > "$CONF"
write_probe "$PROBE" "$WALLET_RPC_BIND_IP" "$RPC_PORT"
unset rpc_pw login_line
grep -Eq '^untrusted-daemon=1$' "$CONF" || die "internal: untrusted-daemon missing" "$EX_SOFTWARE"
if grep -Eq '^(trusted-daemon|offline)' "$CONF"; then die "internal: trusted-daemon or offline in the online config" "$EX_SOFTWARE"; fi

probe=$PROBE
start_wallet "$CONF"
wait_rpc
view_only_gate
: > "$MARKER"
echo "wallet-entrypoint: view-only wallet ready on $MONERO_NETWORK via node $id ($transport)"

rc=0; wait "$pid" || rc=$?
exit "$rc"
