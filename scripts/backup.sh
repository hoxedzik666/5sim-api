#!/usr/bin/env bash
# Write a compressed custom-format dump of a database to backups/ (mode 600) and keep the newest N.
#   bash scripts/backup.sh                       # hub database (platform stack: platform-db-1), keep 14
#   KEEP=30 bash scripts/backup.sh
#   DB_CONTAINER=platform-db-1 bash scripts/backup.sh               # hub database in the v2 stack
#   TARGET=waf DB_CONTAINER=platform-waf-db-1 bash scripts/backup.sh # WAF panel database (v2 stack)
# TARGET only names the files (backups/<TARGET>_*.dump) and the retention set; the database and user
# come from the container's own POSTGRES_DB / POSTGRES_USER, as before.
set -euo pipefail
cd "$(dirname "$0")/.."

TARGET="${TARGET:-hub}"
case "$TARGET" in
  hub) default_container=platform-db-1 ;;   # legacy v1 stack: DB_CONTAINER=five_sim_api_db
  waf) default_container=platform-waf-db-1 ;;
  *) echo "TARGET must be hub or waf" >&2; exit 2 ;;
esac
CONTAINER="${DB_CONTAINER:-$default_container}"
KEEP="${KEEP:-14}"
[[ "$KEEP" =~ ^[1-9][0-9]*$ ]] || { echo "KEEP must be a positive integer" >&2; exit 2; }
mkdir -p backups && chmod 700 backups
out="backups/${TARGET}_$(date -u +%Y%m%d_%H%M%S).dump"

umask 077
docker exec "$CONTAINER" sh -c 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > "$out.partial"
mv "$out.partial" "$out"
echo "Backup written: $out ($(du -h "$out" | cut -f1))"

ls -1t backups/"${TARGET}"_*.dump 2>/dev/null | tail -n +"$((KEEP + 1))" | while read -r old; do
  rm -f -- "$old"
  echo "Removed old backup: $old"
done
echo "Copy backups off this server (they contain encrypted secrets and user data)."
