#!/usr/bin/env bash
# Run the hub from the local venv against the dev containers (no image build, no Docker Hub needed).
#   docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d db redis
#   bash scripts/run_local.sh            # web on http://127.0.0.1:5000 + worker + scheduler
#   bash scripts/run_local.sh web        # web only
set -euo pipefail
cd "$(dirname "$0")/.."

PY=.venv/bin/python
[ -x "$PY" ] || { echo "Missing .venv - create it: uv venv && uv pip install --python .venv/bin/python -r requirements-dev.txt"; exit 1; }
[ -f .env ] || { echo "Missing .env - copy .env.example and fill it in"; exit 1; }

export POSTGRES_HOST=localhost REDIS_HOST=localhost FLASK_APP=wsgi
export FLASK_ENV="${FLASK_ENV:-development}" SESSION_COOKIE_SECURE="${SESSION_COOKIE_SECURE:-false}" LOG_FORMAT="${LOG_FORMAT:-text}"

"$PY" -m flask db upgrade

if [ "${1:-all}" = "web" ]; then
  exec "$PY" -m flask run --host 127.0.0.1 --port "${WEB_PORT:-5000}"
fi

pids=()
cleanup() { kill "${pids[@]}" 2>/dev/null || true; }
trap cleanup EXIT INT TERM
"$PY" -m flask jobs worker & pids+=($!)
"$PY" -m flask jobs scheduler & pids+=($!)
"$PY" -m flask run --host 127.0.0.1 --port "${WEB_PORT:-5000}" & pids+=($!)
wait -n
