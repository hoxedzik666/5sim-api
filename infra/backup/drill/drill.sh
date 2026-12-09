#!/usr/bin/env bash
# Backup / disaster-recovery DRILL for infra/backup (D10). Local only, compose project `v2bak`,
# throwaway secrets generated into DRILL_DIR (must be OUTSIDE the repository). Never touches any other
# Docker resource and never reads the repository's .env.
#
#   DRILL_DIR=/path/outside/repo RESTIC_BIN=/path/to/restic infra/backup/drill/drill.sh [--keep]
#
#  1. throwaway secrets, restic password + S3 credentials FILES, backup.env, a fake recovery-config tree
#     (fake .env, infra/secrets, mgmt TLS, waf/keys, sessions, wg0.conf) - the restic password file
#     deliberately sits INSIDE a backed-up directory to prove it is excluded
#  2. compose up: S3 stand-in, hub db, waf-db (init script creates the roles, as in production)
#  3. hub schema from this repository's migrations/ (copy of app/ outside the repo, dotenv disabled),
#     waf-db schemas via `python -m panels.migrate`, synthetic rows (seed_*.sql)
#  4. backup.sh init / run --dry-run / run / (more writes) / run / check / snapshots
#  5. simulated host loss: source containers + volumes removed, local dumps, status, cache and the
#     config tree wiped; repository settings survive only in the "password manager" directory
#  6. restore-verify.sh (throwaway containers)
#  7. full DR restore per the runbook into NEW containers, re-run of both migrations (no-op + grants),
#     row counts + per-table checksums + config file hashes compared with the pre-loss state
#  8. cleanup of every v2bak resource (unless --keep); evidence stays in DRILL_DIR/evidence
set -Eeuo pipefail
umask 077

HERE=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
REPO=$(cd "$HERE/../../.." && pwd)
KEEP=0
[[ ${1:-} == --keep ]] && KEEP=1
: "${DRILL_DIR:?set DRILL_DIR to a scratch directory outside the repository}"
RESTIC_BIN=${RESTIC_BIN:-restic}
VENV_PY=${VENV_PY:-$REPO/.venv/bin/python}
mkdir -p "$DRILL_DIR"
DRILL_DIR=$(readlink -f "$DRILL_DIR")
case "$DRILL_DIR/" in "$REPO"/*) echo "DRILL_DIR must be outside the repository" >&2; exit 2 ;; esac
command -v "$RESTIC_BIN" >/dev/null || { echo "restic not found (RESTIC_BIN)" >&2; exit 2; }
RESTIC_BIN=$(command -v "$RESTIC_BIN")
export DRILL_DIR S3_PORT=${S3_PORT:-19000} HUB_PG_PORT=${HUB_PG_PORT:-15432} WAF_PG_PORT=${WAF_PG_PORT:-15433}

EV=$DRILL_DIR/evidence
mkdir -p "$EV"
: > "$EV/timings.tsv"
dc() { docker compose -f "$HERE/compose.drill.yml" "$@"; }
say() { printf '\n=== %s\n' "$*" | tee -a "$EV/transcript.txt" >&2; }
ms_now() { date +%s%N | cut -c1-13; }
timed() { # <label> <cmd...>: runs, records wall time (ms) in timings.tsv
    local label=$1 t0 rc=0
    shift
    t0=$(ms_now)
    "$@" 2>&1 | tee -a "$EV/transcript.txt" >&2 || rc=${PIPESTATUS[0]}
    printf '%s\t%s\t%s\n' "$label" "$(($(ms_now) - t0))" "$rc" >> "$EV/timings.tsv"
    return "$rc"
}

cleanup() {
    local rc=$?
    if ((KEEP)); then echo "kept v2bak resources (--keep)" >&2; return; fi
    dc down -v --remove-orphans >/dev/null 2>&1 || true
    docker ps -aq --filter label=platform.backup=restore-verify --filter name=^/v2bak-verify- | xargs -r docker rm -f -v >/dev/null 2>&1 || true
    rm -rf --one-file-system -- "${DRILL_DIR:?}/root" "${DRILL_DIR:?}/pm" "${DRILL_DIR:?}/var" "$DRILL_DIR/dr" "$DRILL_DIR/secrets" \
        "$DRILL_DIR/hubsrc" "$DRILL_DIR/s3.env" "$DRILL_DIR/dr-cache"
    echo "cleanup done (exit $rc); evidence in $EV" >&2
}
trap cleanup EXIT

# ------------------------------------------------------------------ 1. secrets and config tree
say "1. throwaway secrets, repository files, fake recovery-config tree"
dc down -v --remove-orphans >/dev/null 2>&1 || true
rm -rf -- "${DRILL_DIR:?}/root" "${DRILL_DIR:?}/pm" "${DRILL_DIR:?}/var" "$DRILL_DIR/dr" "$DRILL_DIR/secrets"
install -d -m 0700 "$DRILL_DIR/secrets"
(umask 0222; for n in hub_db_password waf_db_password waf_panel_db_password waf_publisher_db_password \
        event_sink_db_password infra_admin_db_password; do
    openssl rand -hex 24 | tr -d '\n' > "$DRILL_DIR/secrets/$n"; done)
AK="drill$(openssl rand -hex 6)"
SK=$(openssl rand -hex 20)
printf 'RCLONE_AUTH_KEY=%s,%s\n' "$AK" "$SK" > "$DRILL_DIR/s3.env"

ROOT=$DRILL_DIR/root
ETC=$ROOT/etc/platform
OPT=$ROOT/opt/5sim-api
install -d -m 0700 "$ETC" "$OPT/infra/secrets" "$OPT/infra/mgmt/tls" "$OPT/sessions" "$ROOT/etc/wireguard"
install -d -m 0755 "$OPT/waf/keys"
openssl rand -base64 48 | tr -d '\n' > "$ETC/restic.pass" && chmod 0400 "$ETC/restic.pass"
printf '[platform-backup]\naws_access_key_id = %s\naws_secret_access_key = %s\n' "$AK" "$SK" > "$ETC/restic-s3.credentials"
chmod 0600 "$ETC/restic-s3.credentials"
unset AK SK
printf 'STATUS_DIR=/var/lib/platform/status\n' > "$ETC/platform-status.env"
printf 'FAKE_ENV=%s\n' "$(openssl rand -hex 16)" > "$OPT/.env"
for n in waf_db_password waf_panel_secret_key infra_status_token; do openssl rand -hex 32 > "$OPT/infra/secrets/$n"; done
openssl req -x509 -newkey ed25519 -nodes -days 2 -subj /CN=drill.internal -keyout "$OPT/infra/mgmt/tls/server.key" \
    -out "$OPT/infra/mgmt/tls/server.crt" 2>/dev/null
chown 65534 "$OPT/infra/mgmt/tls/server.key" && chmod 0400 "$OPT/infra/mgmt/tls/server.key"
openssl rand -base64 32 > "$OPT/waf/keys/kdrill.pub"; echo 7 > "$OPT/waf/keys/min_serial"
for i in 1 2 3 4 5; do head -c 4096 /dev/urandom > "$OPT/sessions/acct$i.session.enc"; done
printf '[Interface]\nPrivateKey = %s\n' "$(openssl rand -base64 32)" > "$ROOT/etc/wireguard/wg0.conf"
chmod 0600 "$ROOT/etc/wireguard/wg0.conf"
(cd "$ROOT" && find . -type f ! -path './etc/platform/restic.pass' ! -path './etc/platform/backup.env' \
    ! -path './etc/platform/restic-s3.credentials' -print0 | sort -z | xargs -0 sha256sum) > "$EV/config.before.sha256"

V=$DRILL_DIR/var
cat > "$ETC/backup.env" <<EOF
RESTIC_REPOSITORY=s3:http://127.0.0.1:$S3_PORT/platform-backup-drill
RESTIC_PASSWORD_FILE=$ETC/restic.pass
AWS_SHARED_CREDENTIALS_FILE=$ETC/restic-s3.credentials
AWS_PROFILE=platform-backup
AWS_DEFAULT_REGION=us-east-1
BACKUP_HOST=v2bak-drill
COMPOSE_PROJECT=v2bak
HUB_DB_CONTAINER=v2bak-db-1
WAF_DB_CONTAINER=v2bak-waf-db-1
BACKUP_PATHS=$OPT/.env $OPT/infra/platform.env $OPT/infra/secrets $OPT/infra/mgmt/tls $OPT/waf/keys $OPT/sessions $ROOT/etc/wireguard $ETC
BACKUP_ROOT=$V/backups/platform
STATE_DIR=$V/lib/platform/backup
TEXTFILE_DIR=$V/lib/node_exporter/textfile
RESTORE_TEST_STAMP=$V/lib/platform/last_restore_test
RESTIC_BIN=$RESTIC_BIN
RESTIC_CACHE_DIR=$V/cache/restic
PRUNE_EVERY_RUN=1
VERIFY_PREFIX=v2bak-verify
VERIFY_WORK_DIR=$V/tmp/platform-restore-verify
EOF
chmod 0600 "$ETC/backup.env"
install -d -m 0755 "$V/lib/node_exporter/textfile"
install -d -m 0750 "$V/lib/platform"
export BACKUP_ENV_FILE=$ETC/backup.env

# ------------------------------------------------------------------ 2-3. stack, schema, data
say "2. compose up (project v2bak): s3 stand-in, db, waf-db"
timed compose_up dc up -d --wait
# The S3 stand-in has no healthcheck: wait until it answers HTTP at all (403 without a signature is fine).
for _ in $(seq 1 60); do curl -s -o /dev/null "http://127.0.0.1:$S3_PORT/" && break; sleep 0.5; done
say "3. hub migrations (copy of app/ outside the repository, dotenv disabled) + panels.migrate + seed"
rm -rf "$DRILL_DIR/hubsrc" && mkdir -p "$DRILL_DIR/hubsrc"
cp -r "$REPO/app" "$REPO/migrations" "$REPO/wsgi.py" "$DRILL_DIR/hubsrc/"
hub_migrate() {
    (cd "$DRILL_DIR/hubsrc" && env -i PATH=/usr/bin:/bin HOME=/tmp PYTHON_DOTENV_DISABLED=1 \
        DATABASE_URL="postgresql+psycopg2://appuser:$(cat "$DRILL_DIR/secrets/hub_db_password")@127.0.0.1:$HUB_PG_PORT/appdb" \
        FLASK_SECRET_KEY=drill-not-a-secret-0123456789abcdef FLASK_ENV=development LOG_FORMAT=text FLASK_APP=wsgi \
        "$(dirname "$VENV_PY")/flask" db upgrade)
}
waf_migrate() {
    (cd "$REPO" && env -i PATH=/usr/bin:/bin HOME=/tmp PANELS_ENV=development DB_HOST=127.0.0.1 DB_PORT="$WAF_PG_PORT" \
        DB_NAME=waf DB_USER=waf DB_PASSWORD_FILE="$DRILL_DIR/secrets/waf_db_password" "$VENV_PY" -m panels.migrate)
}
timed hub_migrate hub_migrate
timed waf_migrate waf_migrate
docker exec -i v2bak-db-1 psql -X -q -v ON_ERROR_STOP=1 -U appuser -d appdb < "$HERE/seed_hub.sql"
docker exec -i v2bak-waf-db-1 psql -X -q -v ON_ERROR_STOP=1 -U waf -d waf < "$HERE/seed_waf.sql"

HUB_TABLES="alembic_version roles users user_roles products stock_items delivery_links audit_events projects integrations"
WAF_TABLES="waf.alembic_version infra.alembic_version waf.users waf.audit_events waf.config_versions waf.publish_requests waf.published_snapshots waf.ip_reputation waf.events waf.payloads infra.users infra.audit_events infra.onboarding_requests"
measure() { # <container> <user> <db> <tables> -> "table count md5" lines
    local c=$1 u=$2 d=$3 t
    for t in $4; do
        docker exec "$c" psql -X -U "$u" -d "$d" -At -F ' ' -c \
            "SELECT '$t', count(*), coalesce(md5(string_agg(x::text, '|' ORDER BY x::text)), '-') FROM $t x"
    done
}

# ------------------------------------------------------------------ 4. backups
B=$REPO/infra/backup
say "4. backup.sh init / run --dry-run / run / writes / run / check / snapshots"
timed init "$B/backup.sh" init
timed run_dry "$B/backup.sh" run --dry-run
timed run_1 "$B/backup.sh" run
docker exec v2bak-db-1 psql -X -q -U appuser -d appdb -c \
    "INSERT INTO audit_events (actor_label, action, target_type, target_id, ip, request_id, details) SELECT 'drill', 'after.run1', 'drill', i::text, '192.0.2.1', md5('r2' || i), '{}' FROM generate_series(1, 250) i"
docker exec v2bak-waf-db-1 psql -X -q -U waf -d waf -c "INSERT INTO waf.audit_events (actor_label, action) VALUES ('drill', 'after.run1')"
timed run_2 env PLATFORM_DEPLOY_TAG=v0.0.0-drill "$B/backup.sh" run
timed check "$B/backup.sh" check
"$B/backup.sh" snapshots 2>&1 | tee -a "$EV/transcript.txt" >&2
# Source of truth for the comparison: the state captured by run_2 (no writes after it).
{ measure v2bak-db-1 appuser appdb "$HUB_TABLES"; measure v2bak-waf-db-1 waf waf "$WAF_TABLES"; } > "$EV/source.tsv"
cp "$V/lib/platform/backup/status.json" "$EV/status.after_backup.json"
cp "$V/lib/node_exporter/textfile/backup.prom" "$EV/backup.after_backup.prom"
ls -l "$V/backups/platform/local" | tee -a "$EV/transcript.txt" >&2
# Unchanged infra/host/platform-status.sh reads the local copies (BACKUP_SOURCES) as before.
install -d -m 0750 "$V/lib/platform/status"
STATUS_DIR=$V/lib/platform/status BACKUP_SOURCES="hub:$V/backups/platform/local:hub_*.dump waf:$V/backups/platform/local:waf_*.dump" \
    RESTORE_TEST_STAMP=$V/lib/platform/last_restore_test CERT_FILES='' CRL_FILES='' \
    bash "$REPO/infra/host/platform-status.sh" 2>/dev/null || true
cp "$V/lib/platform/status/backups.json" "$EV/platform-status.backups.json" 2>/dev/null || true

# ------------------------------------------------------------------ 5. host loss
say "5. simulated host loss: source containers + volumes, local dumps, state, cache, config tree"
LOSS_AT=$(ms_now)
mkdir -p "$DRILL_DIR/pm" && chmod 0700 "$DRILL_DIR/pm"
# The "password manager": repository URL, password, S3 credentials (the only things DR needs).
cp -p "$ETC/restic.pass" "$ETC/restic-s3.credentials" "$ETC/backup.env" "$DRILL_DIR/pm/"
dc rm -s -f -v db waf-db >/dev/null
docker volume rm v2bak_postgres_data v2bak_waf_db_data >/dev/null
rm -rf -- "$ROOT" "$V"
echo "removed: v2bak-db-1, v2bak-waf-db-1, their volumes, $ROOT, $V" | tee -a "$EV/transcript.txt" >&2

# Rebuild only the root-only repository files from the "password manager" (DR runbook step).
install -d -m 0700 "$ETC"
cp -p "$DRILL_DIR/pm/restic.pass" "$DRILL_DIR/pm/restic-s3.credentials" "$DRILL_DIR/pm/backup.env" "$ETC/"
install -d -m 0755 "$V/lib/node_exporter/textfile"
install -d -m 0750 "$V/lib/platform"

# ------------------------------------------------------------------ 6. restore-verify
say "6. restore-verify.sh (newest snapshot -> scratch -> throwaway containers, no network)"
timed restore_verify "$B/restore-verify.sh"
cp "$V/lib/platform/backup/status.json" "$EV/status.after_verify.json"
cp "$V/lib/node_exporter/textfile/backup.prom" "$EV/backup.after_verify.prom"

# ------------------------------------------------------------------ 7. full DR restore
say "7. full restore into NEW containers (runbook order), compare with the pre-loss state"
DR_T0=$(ms_now)
timed dr_compose_up dc up -d --wait db waf-db
dr_restic_restore() {
    install -d -m 0700 "$DRILL_DIR/dr"
    # Same minimal environment as the scripts use; values from the files, never on argv.
    # Inherited AWS_* (this shell's other tooling) would win over the file in restic's chain: drop them.
    # shellcheck disable=SC2034 # exported by set -a for restic
    (unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN
     set -a; RESTIC_REPOSITORY=$(sed -n 's/^RESTIC_REPOSITORY=//p' "$ETC/backup.env"); RESTIC_PASSWORD_FILE=$ETC/restic.pass
     AWS_SHARED_CREDENTIALS_FILE=$ETC/restic-s3.credentials; AWS_PROFILE=platform-backup; AWS_DEFAULT_REGION=us-east-1
     RESTIC_CACHE_DIR=$DRILL_DIR/dr-cache; set +a
     "$RESTIC_BIN" restore latest --host v2bak-drill --tag platform --target "$DRILL_DIR/dr")
}
timed dr_restic_restore dr_restic_restore
DUMPS=$DRILL_DIR/dr$V/backups/platform/staging
(cd "$DUMPS" && sha256sum --check --strict MANIFEST.sha256) 2>&1 | tee -a "$EV/transcript.txt" >&2
dr_pg_restore_hub() { docker exec -i v2bak-db-1 pg_restore --exit-on-error --single-transaction --no-owner -U appuser -d appdb < "$DUMPS/hub.dump"; }
dr_pg_restore_waf() { docker exec -i v2bak-waf-db-1 pg_restore --exit-on-error --single-transaction --no-owner -U waf -d waf < "$DUMPS/waf.dump"; }
timed dr_pg_restore_hub dr_pg_restore_hub
timed dr_pg_restore_waf dr_pg_restore_waf
timed dr_hub_migrate_noop hub_migrate
timed dr_waf_migrate_grants waf_migrate
DR_MS=$(($(ms_now) - DR_T0))
printf 'dr_total_data_restore\t%s\t0\n' "$DR_MS" >> "$EV/timings.tsv"
printf 'loss_to_restored_total\t%s\t0\n' "$(($(ms_now) - LOSS_AT))" >> "$EV/timings.tsv"
{ measure v2bak-db-1 appuser appdb "$HUB_TABLES"; measure v2bak-waf-db-1 waf waf "$WAF_TABLES"; } > "$EV/restored.tsv"
# Grants survived (roles from the init script + ACLs from the dump + panels.migrate re-grant).
docker exec v2bak-waf-db-1 psql -X -U waf -d waf -At -c \
    "SELECT 'grant waf_panel SELECT waf.config_versions', has_table_privilege('waf_panel', 'waf.config_versions', 'SELECT')
     UNION ALL SELECT 'grant event_sink INSERT waf.events', has_table_privilege('event_sink', 'waf.events', 'INSERT')
     UNION ALL SELECT 'grant infra_admin waf.users (must be false)', has_table_privilege('infra_admin', 'waf.users', 'SELECT')" \
    | tee "$EV/grants.txt" >&2
if (cd "$DRILL_DIR/dr$ROOT" && sha256sum --check --strict --quiet "$EV/config.before.sha256") > "$EV/config.compare.txt" 2>&1; then
    echo "config: every file restored byte-identical ($(wc -l < "$EV/config.before.sha256") files)" | tee -a "$EV/transcript.txt" >&2
else
    echo "config: MISMATCH" | tee -a "$EV/transcript.txt" >&2
fi
[[ ! -e $DRILL_DIR/dr$ETC/restic.pass && ! -e $DRILL_DIR/dr$ETC/backup.env && ! -e $DRILL_DIR/dr$ETC/restic-s3.credentials ]] \
    && echo "repository secrets NOT in the snapshot (restic.pass, backup.env, credentials)" | tee -a "$EV/transcript.txt" >&2

say "comparison (table, source count, restored count, checksum equal)"
join -j1 <(sort "$EV/source.tsv") <(sort "$EV/restored.tsv") | awk '
  { eq = ($3 == $5) ? "equal" : "DIFFERENT"
    expect = ($1 == "waf.events" || $1 == "waf.payloads") ? " (data excluded by design: WAF_EXCLUDE_TABLE_DATA)" : ""
    printf "%-28s %7s %7s %s%s\n", $1, $2, $4, eq, expect }' | tee "$EV/compare.txt" >&2
bad=$(awk '$4 != "equal" && $1 != "waf.events" && $1 != "waf.payloads"' "$EV/compare.txt" | wc -l)
say "timings (ms)"
awk -F'\t' '{ printf "%-26s %9s ms  exit %s\n", $1, $2, $3 }' "$EV/timings.tsv" | tee -a "$EV/transcript.txt" >&2
if ((bad == 0)); then echo "DRILL PASSED" | tee -a "$EV/transcript.txt" >&2; else echo "DRILL FAILED: $bad table(s) differ" | tee -a "$EV/transcript.txt" >&2; exit 1; fi
