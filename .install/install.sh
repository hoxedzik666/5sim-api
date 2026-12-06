#!/usr/bin/env bash
set -e

PROJECT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_ROOT"

python -m pip install --upgrade pip
python -m pip install --no-cache-dir -r requirements.txt

echo "Dependencies installed successfully."
