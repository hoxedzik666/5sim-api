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
