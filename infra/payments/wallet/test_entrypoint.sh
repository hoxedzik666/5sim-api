#!/usr/bin/env bash
# Tests for wallet-entrypoint.sh / wallet-store.sh (spec 04 section 8 item 4; same node-file cases as
# tests/test_monero_nodes.py). No network, no real node, nothing printed that is secret.
#
#   bash infra/payments/wallet/test_entrypoint.sh
#       Stubbed mode (default): fake monero-wallet-rpc, curl and getent on PATH; the fake curl answers the
#       JSON-RPC calls per scenario. Needs bash, jq, coreutils. Runs on the host or inside the image:
#   docker run --rm --network none --read-only --tmpfs /tmp:exec,size=64m,mode=1777 --user 10002:10002 --cap-drop ALL \
#     --security-opt no-new-privileges -v "$PWD/infra/payments/wallet/test_entrypoint.sh:/t/test_entrypoint.sh:ro" \
#     -e ENTRYPOINT=/usr/local/bin/wallet-entrypoint -e STORE=/usr/local/bin/wallet-store \
#     --entrypoint bash local/xmr-wallet-rpc:v0.18.5.5 /t/test_entrypoint.sh
#       (/tmp needs `exec` only for this test: the stubs live there; Docker's default tmpfs is noexec.
#        Append --real to also run the real-binary gate test; it refuses to run with a default route.)
#
#   --real  Real monero-wallet-rpc, offline: creates a throwaway stagenet wallet and its view-only twin in
#           a temp dir, then checks that the entrypoint exits 70 on the full wallet and serves the view-only
#           one (healthcheck and store included). Only inside the image started with --network none.
set -Eeuo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
EP=${ENTRYPOINT:-$HERE/wallet-entrypoint.sh}
STORE=${STORE:-$HERE/wallet-store.sh}
EXAMPLE=${NODES_EXAMPLE:-$HERE/../monero-nodes.example.json}
REAL=0
for a in "$@"; do
  case $a in --real) REAL=1 ;; *) echo "usage: $0 [--real]" >&2; exit 2 ;; esac
done
[[ -r $EP && -r $STORE ]] || { echo "entrypoint or store script not found" >&2; exit 2; }
command -v jq >/dev/null || { echo "jq is required" >&2; exit 2; }

WORK=$(mktemp -d)
trap 'rm -rf -- "$WORK"' EXIT
pass=0 fail=0 skip=0
ok()   { pass=$((pass + 1)); echo "ok    $1"; }
bad()  { fail=$((fail + 1)); echo "FAIL  $1: $2"; }

O1=$(printf 'a%.0s' {1..56}) O2=$(printf 'b%.0s' {1..56}) O3=$(printf 'c%.0s' {1..56}) O4=$(printf 'd%.0s' {1..56})
FPR=$(printf '0123456789abcdef%.0s' {1..4})
RPC_PW=$(printf 'f00dcafe%.0s' {1..8})          # 64 alnum, a fake value; must never appear in any output
NODE_LOGIN='nodeuser:nodepass-not-printed'

# ------------------------------------------------------------------ stubs
BIN=$WORK/bin
mkdir -p "$BIN"
cat > "$BIN/monero-wallet-rpc" <<'EOF'
#!/usr/bin/env bash
# fake wallet RPC: records argv and a copy of the config per phase (phase 1 = offline=1), counts starts,
# prints a fake primary address on stdout and stderr like the real one, then lives STUB_RPC_LIFETIME seconds
printf '%s\n' "$@" > "$STUB_DIR/rpc.argv"
echo start >> "$STUB_DIR/rpc.starts"
if [[ ${1:-} == --config-file && -r ${2:-} ]]; then
  if grep -q '^offline=1$' "$2"; then cp "$2" "$STUB_DIR/rpc-phase1.conf"; else cp "$2" "$STUB_DIR/rpc.conf"; fi
fi
[[ ${STUB_RPC_CRASH:-0} == 1 ]] && exit 1
echo "Loaded wallet keys file, with public address: 5$(printf 'B%.0s' {1..94})"
echo "subaddress 7$(printf 'C%.0s' {1..94}) integrated 4$(printf 'D%.0s' {1..105})" >&2
sleep "${STUB_RPC_LIFETIME:-1}"
EOF
cat > "$BIN/curl" <<'EOF'
#!/usr/bin/env bash
# fake curl: answers JSON-RPC by method and STUB_SCENARIO; records argv for the no-secret-in-argv check
printf '%s\n' "$@" >> "$STUB_DIR/curl.argv"
[[ ${STUB_RPC_CRASH:-0} == 1 ]] && exit 7          # crashed wallet: nothing listens
body='' phase=2
while (($#)); do
  [[ $1 == --data-binary ]] && { body=$2; shift; }
  [[ $1 == -K ]] && { grep -q '^url = "http://127\.0\.0\.1:' "$2" && phase=1; shift; }
  shift
done
m=$(jq -r .method <<<"$body")
a5="5$(printf 'A%.0s' {1..94})"; a4="4$(printf 'A%.0s' {1..94})"
case $m in
  get_version) echo '{"jsonrpc":"2.0","id":"0","result":{"version":65568,"release":true}}' ;;
  get_height)  echo '{"jsonrpc":"2.0","id":"0","result":{"height":1}}' ;;
  store)       [[ ${STUB_SCENARIO:-} == storefail ]] && exit 22; echo '{"jsonrpc":"2.0","id":"0","result":{}}' ;;
  get_address) if [[ ${STUB_SCENARIO:-} == wrongnet ]]; then a=$a4; else a=$a5; fi
               printf '{"jsonrpc":"2.0","id":"0","result":{"address":"%s"}}\n' "$a" ;;
  query_key)
    sc=${STUB_SCENARIO:-viewonly}
    [[ $sc == spendkey2 ]] && { if ((phase == 2)); then sc=spendkey; else sc=viewonly; fi; }
    case $sc in
      spendkey)   printf '{"jsonrpc":"2.0","id":"0","result":{"key":"%s"}}\n' "$(printf '1f%.0s' {1..32})" ;;
      zeros)      printf '{"jsonrpc":"2.0","id":"0","result":{"key":"%s"}}\n' "$(printf '0%.0s' {1..64})" ;;
      othererror) echo '{"jsonrpc":"2.0","id":"0","error":{"code":-13,"message":"No wallet file"}}' ;;
      garbage)    echo 'not json' ;;
      curlfail)   exit 22 ;;
      *)          echo '{"jsonrpc":"2.0","id":"0","error":{"code":-29,"message":"The wallet is watch-only. Cannot retrieve spend key."}}' ;;
    esac ;;
  *) exit 22 ;;
esac
EOF
cat > "$BIN/getent" <<'EOF'
#!/usr/bin/env bash
# fake getent ahostsv4: STUB_HOSTS="name=ip ..." ; anything else does not resolve (exit 2)
[[ $1 == ahostsv4 ]] || exit 1
for pair in ${STUB_HOSTS:-}; do
  [[ ${pair%%=*} == "$2" ]] && { printf '%s STREAM %s\n%s DGRAM\n' "${pair#*=}" "$2" "${pair#*=}"; exit 0; }
done
exit 2
EOF
chmod 0755 "$BIN"/*
ln -s "$EP" "$BIN/wallet-health"
printf '#!/bin/sh\nexit 0\n' > "$BIN/.exec-probe"; chmod 0755 "$BIN/.exec-probe"
"$BIN/.exec-probe" 2>/dev/null || { echo "temp dir is mounted noexec; the stubs cannot run (use --tmpfs /tmp:exec)" >&2; exit 2; }

# ------------------------------------------------------------------ fixtures
base_nodes() {
  jq -n --arg o1 "$O1" --arg o2 "$O2" --arg o3 "$O3" --arg fpr "$FPR" '{
    version: 1, network: "stagenet",
    nodes: [
      {id: "p-a", role: "primary", active: true,  operator: "community:alpha",   transport: "tor", url: "http://\($o1).onion:38089"},
      {id: "p-b", role: "primary", active: false, operator: "community:bravo",   transport: "tor", url: "http://\($o2).onion:38089"},
      {id: "w-c", role: "witness",                operator: "community:charlie", transport: "tor", url: "http://\($o3).onion:38089"},
      {id: "w-h", role: "witness", operator: "nownodes", transport: "tls", url: "https://node.example.net:443",
       tls_fingerprints: ["sha256:\($fpr)"], secret: "monero_node_w_h"}
    ]}'
}

# new_case NAME [jq-filter applied to the base nodes file] -> sets C (case dir) with nodes, secrets, wallet
new_case() {
  C=$WORK/case-$1
  mkdir -p "$C/secrets" "$C/wallet" "$C/stub"
  base_nodes | jq "${2:-.}" > "$C/nodes.json"
  printf '%s' "$RPC_PW" > "$C/secrets/xmr_wallet_rpc_password"
  printf '%s' 'wallet-file-password' > "$C/secrets/xmr_wallet_password"
  printf '%s\n' "$NODE_LOGIN" > "$C/secrets/monero_node_w_h"
  printf '%s\n' "$NODE_LOGIN" > "$C/secrets/monero_node_p_a"
  : > "$C/wallet/merchant.keys"
}

# run_ep [env assignments...] -- [entrypoint args...] ; sets RC, OUT (stdout+stderr)
run_ep() {
  local envs=() prog=$EP
  while (($#)) && [[ $1 != -- ]]; do envs+=("$1"); shift; done
  (($#)) && shift
  set +e
  OUT=$(env -i PATH="$BIN:$PATH" HOME="$WORK" STUB_DIR="$C/stub" \
    MONERO_NETWORK=stagenet MONERO_NODES_FILE="$C/nodes.json" WALLET_RPC_BIND_IP=172.30.31.10 \
    WALLET_TOR_PROXY=172.30.33.10:9050 MONERO_SECRETS_DIR="$C/secrets" MONERO_WALLET_DIR="$C/wallet" \
    WALLET_RUNTIME_DIR="$C/run" WALLET_START_TIMEOUT=5 "${envs[@]}" bash "$prog" "$@" 2>&1)
  RC=$?
  set -e
}
run_tool() { # wallet-health | wallet-store, same runtime dir as the case
  local tool=$1; shift
  set +e
  OUT=$(env -i PATH="$BIN:$PATH" HOME="$WORK" STUB_DIR="$C/stub" WALLET_RUNTIME_DIR="$C/run" "$@" bash "$tool" 2>&1)
  RC=$?
  set -e
}

# expect NAME RC [regex that the output must match]
expect() {
  local name=$1 want=$2 re=${3:-}
  if [[ $RC != "$want" ]]; then bad "$name" "exit $RC, want $want; output: ${OUT:0:300}"; return; fi
  if [[ -n $re && ! $OUT =~ $re ]]; then bad "$name" "output does not match /$re/: ${OUT:0:300}"; return; fi
  if [[ $OUT == *"$RPC_PW"* || $OUT == *nodepass-not-printed* || $OUT =~ [a-z2-7]{16}\.onion || $OUT == *example.org* ]]; then
    bad "$name" "secret or node URL in output"; return
  fi
  if [[ $OUT =~ [4578][1-9A-HJ-NP-Za-km-z]{94} ]]; then bad "$name" "a Monero address appears in the output"; return; fi
  ok "$name"
}
conf_has()     { grep -Eq "$2" "$C/stub/rpc.conf" || { bad "$1" "config lacks /$2/"; return 1; }; }
conf_lacks()   { if grep -Eq "$2" "$C/stub/rpc.conf"; then bad "$1" "config has /$2/"; return 1; fi; }
p1_has()       { grep -Eq "$2" "$C/stub/rpc-phase1.conf" || { bad "$1" "phase-1 config lacks /$2/"; return 1; }; }
p1_lacks()     { if grep -Eq "$2" "$C/stub/rpc-phase1.conf"; then bad "$1" "phase-1 config has /$2/"; return 1; fi; }
starts()       { [[ -f $C/stub/rpc.starts ]] && wc -l < "$C/stub/rpc.starts" || echo 0; }
not_started()  { if [[ -e $C/stub/rpc.argv ]]; then bad "$1" "wallet RPC was started"; else ok "$1: wallet RPC not started"; fi; }

# ================================================================== arguments
new_case trusted-arg;   run_ep -- --trusted-daemon;      expect "refuses --trusted-daemon" 64 'refusing --trusted-daemon'; not_started trusted-arg
new_case trusted-arg2;  run_ep -- --trusted-daemon=1;    expect "refuses --trusted-daemon=1" 64 'refusing --trusted-daemon'
new_case extra-arg;     run_ep -- --daemon-address x:1; expect "refuses any other argument" 64 'unexpected argument'
new_case bad-net;       run_ep MONERO_NETWORK=testnet --; expect "refuses MONERO_NETWORK=testnet" 64 'mainnet or stagenet'
new_case bad-bind;      run_ep WALLET_RPC_BIND_IP=0.0.0.0.1 --; expect "refuses invalid bind IP" 64 'IPv4'

# ================================================================== nodes file (tests/test_monero_nodes.py cases)
new_case clearnet '.nodes[0].url = "http://node.example.com:18089"'
run_ep --; expect "rejects clearnet http (transport tor)" 78 'clearnet HTTP is refused'; not_started clearnet
new_case clearnet-ip '.nodes[0].transport = "docker" | .nodes[0].url = "http://203.0.113.5:18081"'
run_ep --; expect "rejects clearnet http by IP (transport docker)" 78 'transport docker needs'
new_case http-transport '.nodes[0].transport = "http" | .nodes[0].url = "http://node.example.com:18089"'
run_ep --; expect "rejects unknown transport http" 78 'unknown transport'
new_case tls-onion '.nodes[0].transport = "tls" | .nodes[0].url = "https://\(.nodes[1].url | ltrimstr("http://"))" | .nodes[0].tls_fingerprints = ["sha256:'"$FPR"'"]'
run_ep --; expect "rejects .onion over transport tls" 78 'transport tls needs'
new_case tls-nofp 'del(.nodes[3].tls_fingerprints)'
run_ep --; expect "tls requires fingerprint" 78 'requires tls_fingerprints'
new_case tls-badfp '.nodes[3].tls_fingerprints = ["md5:abc"]'
run_ep --; expect "tls fingerprint must be sha256:<64 hex>" 78 'requires tls_fingerprints'
new_case onion-v2 ".nodes[0].url = \"http://$(printf 'a%.0s' {1..16}).onion:18089\""
run_ep --; expect "rejects onion v2" 78 'v3'
new_case port '.nodes[0].url = "http://'"$O1"'.onion:70000"'
run_ep --; expect "rejects port > 65535" 78 'transport tor needs'
new_case two-primaries '.nodes[1].active = true'
run_ep --; expect "two active primaries" 78 'exactly one active primary \(found 2\)'
new_case no-primary '.nodes[0].active = false'
run_ep --; expect "no active primary" 78 'exactly one active primary \(found 0\)'
new_case shared-op '.nodes[2].operator = "community:alpha"'
run_ep --; expect "shared operator across pools" 78 'share an operator'
new_case one-witness 'del(.nodes[3])'
run_ep --; expect "fewer than two witnesses" 78 'at least 2 witnesses'
new_case missing-secret '.nodes[0].secret = "monero_node_p_x"'
run_ep --; expect "missing secret file (active primary)" 78 'secret file missing'
new_case bad-secret-name '.nodes[0].secret = "../xmr_wallet_password"'
run_ep --; expect "secret name must be monero_node_<name>" 78 'secret must be monero_node_'
new_case net-mismatch '.network = "mainnet"'
run_ep --; expect "network mismatch" 78 'network does not match'
new_case witness-req '.nodes[2].witness_required = false'
run_ep --; expect "witness_required=false only for operator self" 78 'only for operator self'
new_case dup-id '.nodes[2].id = "p-b"'
run_ep --; expect "duplicate node id" 78 'duplicate node id'
new_case version '.version = 2'
run_ep --; expect "version must be 1" 78 'version must be 1'
new_case not-json; printf '{"version": 1,' > "$C/nodes.json"
run_ep --; expect "invalid JSON" 78 'not valid JSON'

# ================================================================== Tor proxy (IP literal required by the wallet)
new_case no-proxy;      run_ep WALLET_TOR_PROXY= --;  expect "tor transport requires the SOCKS proxy" 64 'requires WALLET_TOR_PROXY'; not_started no-proxy
new_case proxy-scheme;  run_ep WALLET_TOR_PROXY=socks5://tor:9050 --; expect "proxy must be <ip-or-name>:<port>" 64 'must be <ip-or-name>:<port>'
new_case proxy-onion;   run_ep WALLET_TOR_PROXY="$O4.onion:9050" --; expect "proxy must not be an .onion name" 64 'must not be an .onion'
new_case proxy-port;    run_ep WALLET_TOR_PROXY=172.30.33.10:0 --; expect "proxy port out of range" 64 'port out of range'
new_case proxy-noresolve
run_ep WALLET_TOR_PROXY=tor:9050 STUB_HOSTS= --; expect "proxy name that does not resolve fails closed" 78 'does not resolve'; not_started proxy-noresolve
new_case proxy-resolve
run_ep WALLET_TOR_PROXY=tor:9050 STUB_HOSTS="tor=172.30.33.10" --
expect "proxy name resolved to an IP" 0 'ready on stagenet via node p-a \(tor\)'
conf_has "proxy name resolved to an IP" '^proxy=socks5://172\.30\.33\.10:9050$' && conf_lacks "proxy name kept out of config" 'proxy=.*tor:' \
  && ok "resolved proxy written as socks5://<ip>:<port>"

# ================================================================== secrets and wallet files
new_case short-pw; printf 'short' > "$C/secrets/xmr_wallet_rpc_password"
run_ep --; expect "RPC password policy" 78 '32-128 letters'
new_case no-wpw; rm "$C/secrets/xmr_wallet_password"
run_ep --; expect "wallet password secret required" 78 'wallet password secret missing'
new_case no-keys; rm "$C/wallet/merchant.keys"
run_ep --; expect "view-only wallet file required" 78 'not found'
new_case login-hash '.nodes[0].secret = "monero_node_p_a"'; printf 'user:pa#ss' > "$C/secrets/monero_node_p_a"
run_ep --; expect "node login with # refused (boost comment)" 78 'without spaces or #'

# ================================================================== happy path (tor) and config contents
new_case ok
run_ep --
expect "view-only wallet starts (tor)" 0 'view-only wallet ready on stagenet via node p-a \(tor\)'
if conf_has ok '^untrusted-daemon=1$' && conf_lacks ok '^trusted-daemon' && conf_has ok '^proxy=socks5://172\.30\.33\.10:9050$' \
   && conf_has ok "^daemon-address=$O1\\.onion:38089\$" && conf_has ok '^daemon-ssl=disabled$' && conf_has ok '^stagenet=1$' \
   && conf_has ok '^no-initial-sync=1$' && conf_has ok '^confirm-external-bind=1$' && conf_has ok '^rpc-bind-ip=172\.30\.31\.10$' \
   && conf_lacks ok '^daemon-login=' && conf_lacks ok '^wallet-dir='; then ok "config: untrusted daemon, SOCKS5 Tor proxy, onion address, no wallet-dir"; fi
if p1_has ok '^offline=1$' && p1_has ok '^rpc-bind-ip=127\.0\.0\.1$' && p1_lacks ok '^daemon-' && p1_lacks ok '^proxy=' \
   && p1_lacks ok '^confirm-external-bind' && p1_has ok '^stagenet=1$' && p1_has ok '^wallet-file='; then
  ok "phase 1 config: offline=1 on 127.0.0.1, no daemon-address/proxy/login"
fi
if [[ $(starts) == 2 ]]; then ok "wallet started twice (offline gate, then online)"; else bad "phases" "wallet started $(starts) times"; fi
if [[ $OUT == *"<address>"* ]]; then ok "wallet output: addresses redacted"; else bad "redaction" "no <address> marker in output"; fi
if [[ ! -e $C/run/wallet-rpc-gate.conf && ! -e $C/run/probe-gate.curl ]]; then ok "phase 1 files removed"; else bad "phase 1 files" "left behind"; fi
if [[ $(stat -c %a "$C/run/wallet-rpc.conf") == 600 && $(stat -c %a "$C/run/probe.curl") == 600 && $(stat -c %a "$C/run") == 700 ]]; then
  ok "config and probe files 0600, runtime dir 0700"
else bad "file modes" "$(stat -c '%n %a' "$C/run" "$C/run/"*)"; fi
if [[ $(paste -sd' ' "$C/stub/rpc.argv") == "--config-file $C/run/wallet-rpc.conf" ]]; then
  ok "wallet argv is only --config-file"
else bad "wallet argv" "$(paste -sd' ' "$C/stub/rpc.argv")"; fi
if grep -qF "$RPC_PW" "$C/stub/rpc.argv" "$C/stub/curl.argv"; then bad "secrets in argv" "RPC password in argv"; else ok "RPC password never in argv"; fi
if [[ -f $C/run/view-only.ok ]]; then ok "gate marker written"; else bad "gate marker" "missing"; fi
run_tool "$BIN/wallet-health"; expect "healthcheck passes after the gate" 0
run_tool "$STORE"; expect "wallet-store stores" 0 'cache stored'
run_tool "$STORE" STUB_SCENARIO=storefail; expect "wallet-store reports a failed store" 1 'store failed'

new_case zeros; run_ep STUB_SCENARIO=zeros --; expect "gate: a key in the answer (even all zeros) -> exit 70" 70 'SPEND KEY PRESENT'

new_case tls '.nodes[0] = {id: "p-t", role: "primary", active: true, operator: "community:alpha", transport: "tls",
  url: "https://node.example.org:18089", tls_fingerprints: ["sha256:'"$FPR"'"], secret: "monero_node_p_a"}'
run_ep --
expect "tls primary starts without proxy" 0 'via node p-t \(tls\)'
conf_has tls '^daemon-ssl=enabled$' && conf_has tls "^daemon-ssl-allowed-fingerprints=$FPR\$" && conf_lacks tls '^proxy=' \
  && conf_has tls '^daemon-login=nodeuser:' && p1_lacks tls '^daemon-' \
  && ok "tls config: ssl enabled, pinned fingerprint, login only in the phase-2 config"

new_case docker '.nodes[0] = {id: "own", role: "primary", active: true, operator: "self", transport: "docker", url: "http://monerod:18081"}'
run_ep --; expect "docker primary (own node) starts" 0 'via node own \(docker\)'
conf_lacks docker '^proxy=' && conf_has docker '^daemon-address=monerod:18081$' && conf_has docker '^untrusted-daemon=1$' \
  && ok "docker config: no proxy, still untrusted"

# ================================================================== view-only gate
new_case spend; run_ep STUB_SCENARIO=spendkey --
expect "gate: spend key present -> exit 70" 70 'SPEND KEY PRESENT'
if [[ ! -e $C/run/view-only.ok ]]; then ok "gate: no marker after refusal"; else bad "gate marker" "written after refusal"; fi
if [[ $(starts) == 1 && ! -e $C/stub/rpc.conf && ! -e $C/run/wallet-rpc.conf ]]; then ok "gate: spend wallet never reaches phase 2 (online config never written)"
else bad "phase 2 reached" "starts=$(starts)"; fi
run_tool "$BIN/wallet-health"; expect "healthcheck fails after refusal" 1
run_tool "$STORE"; expect "wallet-store refuses before the gate" 1 'not ready'
new_case spend2; run_ep STUB_SCENARIO=spendkey2 --
expect "gate re-run in phase 2: spend key -> exit 70" 70 'SPEND KEY PRESENT'
if [[ $(starts) == 2 && ! -e $C/run/view-only.ok ]]; then ok "phase 2 gate blocks the marker"; else bad "phase 2 gate" "starts=$(starts)"; fi
new_case othererr; run_ep STUB_SCENARIO=othererror --; expect "gate: other RPC error -> exit 70" 70 'could not be evaluated'
new_case garbage;  run_ep STUB_SCENARIO=garbage --;    expect "gate: invalid answer -> exit 70" 70 'could not be evaluated'
new_case curlfail; run_ep STUB_SCENARIO=curlfail --;   expect "gate: no answer -> exit 70" 70 'could not be evaluated'
new_case wrongnet; run_ep STUB_SCENARIO=wrongnet --;   expect "gate: mainnet address on stagenet -> exit 70" 70 'does not match MONERO_NETWORK'
new_case crash;    run_ep STUB_RPC_CRASH=1 --;          expect "wallet RPC crash during start -> exit 70" 70 'exited during start'

# ================================================================== the committed example nodes file (task 3.2)
if [[ -r $EXAMPLE ]]; then
  new_case example
  cp "$EXAMPLE" "$C/nodes.json"
  for s in $(jq -r '.nodes[] | .secret // empty' "$C/nodes.json"); do printf '%s\n' "$NODE_LOGIN" > "$C/secrets/$s"; done
  run_ep --; expect "example nodes file is valid for stagenet" 0 'ready on stagenet'
else
  skip=$((skip + 1)); echo "skip  example nodes file is valid for stagenet ($EXAMPLE not present yet, task 3.2)"
fi

# ================================================================== real binary, offline (--real)
real_test() {
  local real_rpc
  real_rpc=$(command -v monero-wallet-rpc) || { bad "real" "monero-wallet-rpc not installed"; return; }
  if [[ -n $(awk 'NR > 1 && $2 == "00000000"' /proc/net/route 2>/dev/null) ]]; then
    bad "real" "refusing: a default route exists; run the container with --network none"; return
  fi
  local R=$WORK/real pw setup_pid
  mkdir -p "$R/wallets" "$R/secrets" "$R/setup"
  pw=$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')
  printf '%s' "$pw" > "$R/secrets/xmr_wallet_password"
  printf '%s' "$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')" > "$R/secrets/xmr_wallet_rpc_password"
  # throwaway wallet factory: offline, loopback only, its own port
  "$real_rpc" --stagenet --offline --wallet-dir "$R/wallets" --rpc-bind-ip 127.0.0.1 --rpc-bind-port 18099 \
    --disable-rpc-login --non-interactive --log-file "$R/setup/log" --shared-ringdb-dir "$R/setup/ring" >/dev/null 2>&1 &
  setup_pid=$!
  f() { "$real_curl" -s --max-time 30 -H 'Content-Type: application/json' --data-binary "$(jq -cn --arg m "$1" --argjson p "${2:-{\}}" \
        '{jsonrpc:"2.0",id:"0",method:$m,params:$p}')" http://127.0.0.1:18099/json_rpc; }
  local real_curl vk ad
  real_curl=$(PATH=/usr/local/bin:/usr/bin:/bin command -v curl)
  for _ in $(seq 60); do f get_version >/dev/null 2>&1 && break; sleep 1; done
  f create_wallet "$(jq -cn --arg p "$pw" '{filename:"full",password:$p,language:"English"}')" | jq -e '.error == null' >/dev/null \
    || { bad "real" "create_wallet failed"; kill "$setup_pid"; return; }
  vk=$(f query_key '{"key_type":"view_key"}' | jq -r .result.key)
  ad=$(f get_address '{"account_index":0}' | jq -r .result.address)
  f close_wallet >/dev/null
  f generate_from_keys "$(jq -cn --arg p "$pw" --arg a "$ad" --arg v "$vk" \
      '{filename:"viewonly",address:$a,viewkey:$v,password:$p,restore_height:0}')" | jq -e '.error == null' >/dev/null \
    || { bad "real" "generate_from_keys failed"; kill "$setup_pid"; return; }
  unset vk ad pw
  f close_wallet >/dev/null; kill "$setup_pid"; wait "$setup_pid" 2>/dev/null || true
  jq -n --arg o1 "$O1" --arg o2 "$O2" --arg o3 "$O3" '{version:1,network:"stagenet",nodes:[
    {id:"p-a",role:"primary",active:true,operator:"a",transport:"tor",url:"http://\($o1).onion:38089"},
    {id:"w-b",role:"witness",operator:"b",transport:"tor",url:"http://\($o2).onion:38089"},
    {id:"w-c",role:"witness",operator:"c",transport:"tor",url:"http://\($o3).onion:38089"}]}' > "$R/nodes.json"
  local renv=(PATH=/usr/local/bin:/usr/bin:/bin HOME="$R" MONERO_NETWORK=stagenet MONERO_NODES_FILE="$R/nodes.json"
              WALLET_RPC_BIND_IP=127.0.0.1 WALLET_TOR_PROXY=127.0.0.1:9 MONERO_SECRETS_DIR="$R/secrets"
              MONERO_WALLET_DIR="$R/wallets" WALLET_START_TIMEOUT=90)
  # 1) full wallet -> refused with 70
  set +e
  OUT=$(env -i "${renv[@]}" MONERO_WALLET_FILE=full WALLET_RUNTIME_DIR="$R/run-full" bash "$EP" 2>&1); RC=$?
  set -e
  C=$R; expect "real: full wallet (spend key) -> exit 70, no address in output" 70 'SPEND KEY PRESENT'
  if [[ ! -e $R/run-full/wallet-rpc.conf && $OUT != *"phase 1"*passed* ]]; then ok "real: spend wallet never reached phase 2"
  else bad "real: phase 2" "online config written or phase 1 passed"; fi
  # 2) view-only wallet -> ready, healthy, store works, TERM stops it
  env -i "${renv[@]}" MONERO_WALLET_FILE=viewonly WALLET_RUNTIME_DIR="$R/run-vo" bash "$EP" > "$R/vo.out" 2>&1 &
  local ep_pid=$!
  for _ in $(seq 90); do [[ -f $R/run-vo/view-only.ok ]] && break; kill -0 "$ep_pid" 2>/dev/null || break; sleep 1; done
  OUT=$(cat "$R/vo.out"); RC=0; [[ -f $R/run-vo/view-only.ok ]] || RC=1
  expect "real: view-only wallet passes both gates, no address in output" 0 'phase 1 \(offline gate\) passed.*ready on stagenet via node p-a \(tor\)'
  if grep -q '^proxy=socks5://127.0.0.1:9$' "$R/run-vo/wallet-rpc.conf"; then ok "real: wallet accepted proxy=socks5://<ip>:<port>"
  else bad "real: proxy line" "missing"; fi
  set +e
  OUT=$(env -i PATH=/usr/local/bin:/usr/bin:/bin WALLET_RUNTIME_DIR="$R/run-vo" bash "$BIN/wallet-health" 2>&1); RC=$?
  set -e
  expect "real: healthcheck passes" 0
  set +e
  OUT=$(env -i PATH=/usr/local/bin:/usr/bin:/bin WALLET_RUNTIME_DIR="$R/run-vo" bash "$STORE" 2>&1); RC=$?
  set -e
  expect "real: wallet-store stores" 0 'cache stored'
  kill -TERM "$ep_pid"; set +e; wait "$ep_pid"; RC=$?; set -e
  OUT=$(cat "$R/vo.out"); RC2=$RC; RC=0
  expect "real: complete wallet output has no address" 0
  RC=$RC2; OUT=''
  expect "real: TERM stops the wallet (143)" 143
  local left=0 c
  for c in /proc/[0-9]*/comm; do [[ $(cat "$c" 2>/dev/null) == monero-wallet-r* ]] && left=$((left + 1)); done
  if ((left)); then bad "real: TERM" "$left wallet process(es) still running"; else ok "real: no wallet process left after TERM"; fi
}
if ((REAL)); then real_test; fi

echo "---- $pass passed, $fail failed, $skip skipped"
((fail == 0))
