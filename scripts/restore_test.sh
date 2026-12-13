#!/usr/bin/env bash
# Prove a backup can be restored: load it into a throwaway database, check it, drop the copy.
# Never touches the live database.
#   bash scripts/restore_test.sh                    # newest backups/hub_*.dump, scratch db in platform-db-1
#   bash scripts/restore_test.sh backups/hub_X.dump
#   TARGET=waf DB_CONTAINER=platform-waf-db-1 bash scripts/restore_test.sh   # WAF panel database (v2)
#   RESTORE_IN=throwaway bash scripts/restore_test.sh <file>   # separate postgres container, no network,
#                                                              # no load on the live server (needs docker only)
#   RESTORE_TEST_STAMP=/var/lib/platform/last_restore_test ... # touch it on success (platform-status)
#   VERIFY_IMAGE / VERIFY_PREFIX: throwaway image (postgres:16-alpine) and container name prefix (restore-test)
#
# Checks (infra/backup/lib/pgverify.sh): pg_restore succeeds (stops at the first error), required tables
# exist and are non-empty (HUB_REQUIRED_TABLES / WAF_REQUIRED_TABLES override the defaults), exactly one
# alembic revision per migration tree, append-only audit triggers present and enabled, and an UPDATE of
# an audit row is rejected by the trigger (inside the scratch copy, rolled back). Prints table names and
# row counts only.
# Off-site backups and their automated verification: infra/backup/ (restic, D10).
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=../infra/backup/lib/pgverify.sh
. infra/backup/lib/pgverify.sh

TARGET="${TARGET:-hub}"
case "$TARGET" in
  hub) default_container=platform-db-1 ;;   # legacy v1 stack: DB_CONTAINER=five_sim_api_db
  waf) default_container=platform-waf-db-1 ;;
  *) echo "TARGET must be hub or waf" >&2; exit 2 ;;
esac
CONTAINER="${DB_CONTAINER:-$default_container}"
RESTORE_IN="${RESTORE_IN:-live-scratch}"
case "$RESTORE_IN" in live-scratch|throwaway) ;; *) echo "RESTORE_IN must be live-scratch or throwaway" >&2; exit 2 ;; esac
file="${1:-$(ls -1t backups/"${TARGET}"_*.dump 2>/dev/null | head -n1)}"
[ -n "$file" ] && [ -f "$file" ] || { echo "No backup file found (run scripts/backup.sh first)"; exit 1; }
stamp="$(date -u +%s)"

if [ "$RESTORE_IN" = throwaway ]; then
  scratch=verify
  PGV_CONTAINER="${VERIFY_PREFIX:-restore-test}-${TARGET}-${stamp}-$RANDOM"
  PGV_RUNNER=pgv_exec_throwaway
  cleanup() { pgv_stop "$PGV_CONTAINER"; }
  trap cleanup EXIT
  pgv_start "$PGV_CONTAINER" "${VERIFY_IMAGE:-postgres:16-alpine}"
  pgv_restore_throwaway "$PGV_CONTAINER" "$file"
  where="throwaway container $PGV_CONTAINER (removed on exit)"
else
  scratch="restore_check_${stamp}"
  psql_c() { docker exec -i "$CONTAINER" sh -c "psql -X -q -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d $1 -Atc \"\$0\"" "$2"; }
  PGV_RUNNER=psql_c
  cleanup() { psql_c postgres "DROP DATABASE IF EXISTS $scratch" >/dev/null 2>&1 || true; }
  trap cleanup EXIT
  psql_c postgres "CREATE DATABASE $scratch" >/dev/null
  docker exec -i "$CONTAINER" sh -c "pg_restore --exit-on-error --no-owner -U \"\$POSTGRES_USER\" -d $scratch" < "$file"
  where="scratch database $scratch in $CONTAINER (dropped on exit)"
fi

echo "Restored $file into $where:"
rc=0
pgv_check "$TARGET" "$scratch" || rc=1
pgv_append_only_fires "$TARGET" "$scratch" || rc=1
if [ "$rc" -ne 0 ]; then
  echo "Restore test FAILED: ${PGV_FAILURES:-append-only probe}" >&2
  exit 1
fi
if [ -n "${RESTORE_TEST_STAMP:-}" ]; then touch -- "$RESTORE_TEST_STAMP"; fi
echo "Restore test passed."
