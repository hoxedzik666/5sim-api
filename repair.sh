#!/usr/bin/env bash
# repair.sh — Hybrid-mode start + DB restore from dump
# Run from the project root: bash repair.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
DUMP="$SCRIPT_DIR/appdb_dump_20261114_103327.sql"

# ── Load .env without printing values ────────────────────────────────────────
if [ ! -f "$SCRIPT_DIR/.env" ]; then
    echo "ERROR: .env not found in $SCRIPT_DIR"
    exit 1
fi

_env_get() {
    grep -E "^${1}=" "$SCRIPT_DIR/.env" \
        | head -1 \
        | sed -E "s/^${1}=//" \
        | sed -E 's/[[:space:]]*#.*//' \
        | sed -E "s/^['\"]|['\"]$//"
}

PG_DB="$(_env_get POSTGRES_DB)"
PG_USER="$(_env_get POSTGRES_USER)"
PG_PWD="$(_env_get POSTGRES_PASSWORD)"

PG_DB="${PG_DB:-appdb}"
PG_USER="${PG_USER:-appuser}"
PG_PWD="${PG_PWD:-password}"

# ── Step 1: start redis + db containers ──────────────────────────────────────
echo ""
echo "==> Starting redis and db containers (using local images)..."
cd "$SCRIPT_DIR"
docker compose up -d redis db

# ── Step 2: wait for postgres ─────────────────────────────────────────────────
echo "==> Waiting for PostgreSQL to be ready..."
for i in $(seq 1 30); do
    if docker exec five_sim_api_db pg_isready -U "$PG_USER" -d postgres -q 2>/dev/null; then
        echo "    PostgreSQL is ready."
        break
    fi
    if [ "$i" -eq 30 ]; then
        echo "ERROR: PostgreSQL did not become ready in time."
        exit 1
    fi
    sleep 1
done

# ── Step 3: restore dump ──────────────────────────────────────────────────────
if [ ! -f "$DUMP" ]; then
    echo "WARNING: Dump file not found: $DUMP"
    echo "         Skipping restore — the app will auto-create an empty schema."
elif [ "${1:-}" != "--force" ] && [ "$(docker exec -e PGPASSWORD="$PG_PWD" five_sim_api_db \
        psql -U "$PG_USER" -d "$PG_DB" -tAc "SELECT to_regclass('public.tgacc') IS NOT NULL" 2>/dev/null)" = "t" ]; then
    echo "==> Table tgacc already exists — skipping restore so newer data is kept."
    echo "    To overwrite it with the dump: bash repair.sh --force"
else
    echo "==> Restoring dump: $(basename "$DUMP")..."
    # Drop existing DB and recreate clean
    docker exec -e PGPASSWORD="$PG_PWD" five_sim_api_db \
        psql -U "$PG_USER" -d postgres -c \
        "DROP DATABASE IF EXISTS \"$PG_DB\";" > /dev/null
    docker exec -e PGPASSWORD="$PG_PWD" five_sim_api_db \
        psql -U "$PG_USER" -d postgres -c \
        "CREATE DATABASE \"$PG_DB\" OWNER \"$PG_USER\";" > /dev/null
    # Brief wait after CREATE DATABASE
    sleep 2
    docker exec -i -e PGPASSWORD="$PG_PWD" five_sim_api_db \
        psql -U "$PG_USER" -d "$PG_DB" < "$DUMP"
    echo "    Dump restored."
fi

# ── Step 4: write run_local.sh ────────────────────────────────────────────────
RUN_SCRIPT="$SCRIPT_DIR/run_local.sh"
cat > "$RUN_SCRIPT" <<'RUN'
#!/usr/bin/env bash
# run_local.sh — Run Flask locally against Dockerised DB+Redis
# POSTGRES_HOST and REDIS_HOST must be localhost when Flask runs outside Docker.
set -euo pipefail
cd "$(dirname "$0")"
# These two vars override the Docker service names stored in .env.
# python-dotenv's load_dotenv() does NOT override existing env vars,
# so setting them here takes priority.
export POSTGRES_HOST=localhost
export REDIS_HOST=localhost
exec .venv/bin/python app.py
RUN
chmod +x "$RUN_SCRIPT"

echo ""
echo "==> Done!"
echo ""
echo "    Redis and DB are running in Docker."
echo "    DB dump has been restored."
echo ""
echo "    To start the Flask app:"
echo "      bash run_local.sh"
echo ""
echo "    Panel URL: http://localhost:5000"
echo ""
