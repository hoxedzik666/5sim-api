#!/usr/bin/env bash
# Give the Docker containers (user `hub`, uid 10001) write access to ./sessions on the host, where
# the app stores Fernet-encrypted Telegram session backups (ADR-011). Idempotent; no sudo needed
# when you own the folder. Uses POSIX ACLs, so the folder keeps its owner and your own access.
#
#   bash scripts/prepare_sessions_dir.sh            # default: ./sessions, uid 10001
#   HUB_UID=10001 bash scripts/prepare_sessions_dir.sh /path/to/sessions
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIR="${1:-$ROOT/sessions}"
HUB_UID="${HUB_UID:-10001}"
OWNER_UID="$(id -u)"

if ! command -v setfacl >/dev/null 2>&1; then
  echo "setfacl not found (Debian: apt install acl). Alternative: sudo chown $HUB_UID \"$DIR\"" >&2
  exit 1
fi

mkdir -p "$DIR"
chmod 700 "$DIR"
# Access ACL: the container user may create and read files here.
setfacl -m "u:${HUB_UID}:rwx" "$DIR"
# Default ACLs for new entries. The app writes backups with mode 0600 (they stay owner-only and
# encrypted); you can still list, move and delete them because you own the folder.
setfacl -d -m "u:${HUB_UID}:rwx,u:${OWNER_UID}:rwx" "$DIR"
echo "OK: $DIR is writable for uid $HUB_UID (container) and uid $OWNER_UID (you)."
getfacl -p "$DIR" 2>/dev/null | sed -n '1,12p'
