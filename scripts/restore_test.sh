#!/usr/bin/env bash
# Prove a backup can be restored: load it into a throwaway database, count rows, drop the copy.
# Never touches the live database.
#   bash scripts/restore_test.sh                    # newest backups/hub_*.dump
#   bash scripts/restore_test.sh backups/hub_X.dump
set -euo pipefail
cd "$(dirname "$0")/.."

CONTAINER="${DB_CONTAINER:-five_sim_api_db}"
file="${1:-$(ls -1t backups/hub_*.dump 2>/dev/null | head -n1)}"
[ -n "$file" ] && [ -f "$file" ] || { echo "No backup file found (run scripts/backup.sh first)"; exit 1; }
scratch="restore_check_$(date -u +%s)"

psql_c() { docker exec -i "$CONTAINER" sh -c "psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d $1 -Atc \"$2\""; }
cleanup() { psql_c postgres "DROP DATABASE IF EXISTS $scratch" >/dev/null 2>&1 || true; }
trap cleanup EXIT

psql_c postgres "CREATE DATABASE $scratch" >/dev/null
docker exec -i "$CONTAINER" sh -c "pg_restore --no-owner -U \"\$POSTGRES_USER\" -d $scratch" < "$file"

echo "Restored $file into $scratch:"
for table in users products stock_items delivery_links integrations jobs audit_events alembic_version; do
  printf '  %-16s %s\n' "$table" "$(psql_c "$scratch" "SELECT count(*) FROM $table")"
done
echo "Restore test passed; scratch database dropped."
