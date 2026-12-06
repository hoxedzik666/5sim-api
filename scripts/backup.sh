#!/usr/bin/env bash
# Write a compressed custom-format dump of the hub database to backups/ (mode 600) and keep the newest N.
#   bash scripts/backup.sh            # keep 14
#   KEEP=30 bash scripts/backup.sh
set -euo pipefail
cd "$(dirname "$0")/.."

CONTAINER="${DB_CONTAINER:-five_sim_api_db}"
KEEP="${KEEP:-14}"
mkdir -p backups && chmod 700 backups
out="backups/hub_$(date -u +%Y%m%d_%H%M%S).dump"

umask 077
docker exec "$CONTAINER" sh -c 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > "$out.partial"
mv "$out.partial" "$out"
echo "Backup written: $out ($(du -h "$out" | cut -f1))"

ls -1t backups/hub_*.dump 2>/dev/null | tail -n +"$((KEEP + 1))" | while read -r old; do
  rm -f -- "$old"
  echo "Removed old backup: $old"
done
echo "Copy backups off this server (they contain encrypted secrets and user data)."
