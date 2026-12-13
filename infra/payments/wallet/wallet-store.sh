#!/usr/bin/env bash
# Flush the wallet cache to /wallet before a backup (spec 04 6.2):
#   docker exec <wallet-container> /usr/local/bin/wallet-store
# Uses the 0600 curl config written by wallet-entrypoint (digest login and URL never in argv).
# Prints no keys, addresses or passwords. Exit: 0 stored, 1 wallet not ready or store failed.
set -Eeuo pipefail

RUN_DIR=${WALLET_RUNTIME_DIR:-/tmp/wallet-rpc}
[[ $RUN_DIR =~ ^/[A-Za-z0-9._/-]{1,200}$ && $RUN_DIR != *..* ]] || { echo "wallet-store: WALLET_RUNTIME_DIR invalid" >&2; exit 1; }
probe=$RUN_DIR/probe.curl

if [[ ! -f $RUN_DIR/view-only.ok || ! -r $probe ]]; then
  echo "wallet-store: wallet not ready (view-only gate not passed yet)" >&2
  exit 1
fi
resp=$(curl -K "$probe" -H 'Content-Type: application/json' \
  --data-binary '{"jsonrpc":"2.0","id":"0","method":"store","params":{}}' 2>/dev/null) || resp=''
if ! jq -e '(.error == null) and (.result | type == "object")' >/dev/null 2>&1 <<<"$resp"; then
  echo "wallet-store: store failed" >&2
  exit 1
fi
echo "wallet-store: wallet cache stored"
