#!/usr/bin/env bash
# PROPOSED — not deployed. Owner-run installer for the off-site backup (D10) on the VPS host.
#
#   sudo infra/backup/install.sh --dry-run     # show what would change
#   sudo infra/backup/install.sh               # install scripts + units, daemon-reload
#   sudo infra/backup/install.sh --enable      # ... and enable/start the three timers
#
# Idempotent. Copies the scripts to /usr/local/lib/platform-backup (root:root 0755: root must never
# execute files from a checkout another user can write), the units to /etc/systemd/system, and
# creates /var/backups/platform (0700) and /etc/platform (0700). It NEVER creates or touches
# /etc/platform/backup.env, the restic password file or S3 credentials: those are owner steps
# (.docs/operations/backup-and-restore.md section "Install").
set -euo pipefail

SRC=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
DEST=/usr/local/lib/platform-backup
UNIT_DIR=/etc/systemd/system
DRY=0
ENABLE=0
for a in "$@"; do
    case $a in
        --dry-run) DRY=1 ;;
        --enable) ENABLE=1 ;;
        *) echo "usage: install.sh [--dry-run] [--enable]" >&2; exit 2 ;;
    esac
done
[[ $(id -u) == 0 || $DRY == 1 ]] || { echo "run as root (or with --dry-run)" >&2; exit 2; }

run() { if ((DRY)); then printf 'dry-run: %s\n' "$*"; else "$@"; fi; }

for c in docker jq flock sha256sum restic systemctl; do
    command -v "$c" >/dev/null 2>&1 || echo "WARNING: $c not found (apt install jq restic util-linux coreutils; Docker per infra/README.md)" >&2
done

run install -d -m 0755 -o root -g root "$DEST" "$DEST/lib"
run install -m 0755 -o root -g root "$SRC/backup.sh" "$SRC/restore-verify.sh" "$SRC/on-failure.sh" "$DEST/"
run install -m 0644 -o root -g root "$SRC/lib/common.sh" "$SRC/lib/pgverify.sh" "$DEST/lib/"
run install -d -m 0700 -o root -g root /var/backups/platform /etc/platform
for u in "$SRC"/systemd/*.service "$SRC"/systemd/*.timer; do
    run install -m 0644 -o root -g root "$u" "$UNIT_DIR/"
done
run systemctl daemon-reload

if [[ ! -f /etc/platform/backup.env ]]; then
    echo "NEXT (owner): create /etc/platform/backup.env (0600) from $SRC/backup.env.example, the restic password"
    echo "              file (0400) and S3 credentials (0600); store all three in the password manager;"
    echo "              then: $DEST/backup.sh init && $DEST/backup.sh run && $DEST/restore-verify.sh"
fi
if ((ENABLE)); then
    run systemctl enable --now platform-backup.timer platform-backup-check.timer platform-backup-verify.timer
else
    echo "Timers not enabled (re-run with --enable after the first manual run succeeded)."
fi
