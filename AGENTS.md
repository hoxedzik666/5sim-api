# 5sim-api

Small Flask web app with Redis and Postgres (Docker). Owner notes are in `.docs/instructions.md`.

## Commands (Linux)
- `docker compose up --build` (web :5000). Local: `.venv/bin/python app.py`. Setup: `setup.sh`.
- Hybrid (no Docker Hub needed): `docker compose up -d redis db`, then `bash run_local.sh`.
  `bash repair.sh` restores the dump only into an empty database; `--force` overwrites (ask first).
- Tests: `.venv/bin/python -m pytest -q tests/` (venv is uv-managed: `uv pip install --python .venv/bin/python -r requirements-dev.txt`).
- Panel login = password + Google Authenticator (TOTP). Lost phone: `POSTGRES_HOST=localhost .venv/bin/python reset_totp.py`
  on the server; the next login shows the setup again. Changing `FLASK_SECRET_KEY` also requires this reset.

## Agents
- Subagent roles live in `.claude/agents/` (Claude) and `.codex/agents/` (Codex), same nine roles.
  Prompts: `CLAUDE.md` (Claude), `CODEX_MASTER_PROMPT.md` (Codex).
- Skills: `.claude/skills/` (Claude) and `.agents/skills/` (Codex), same thirteen skills.

## Rules
- Do not read `.env` (API keys). `sessions/` holds login sessions and `appdb_dump_*.sql` holds data:
  never open them whole, print them, or commit them.
- Not a git repository: make a copy before larger changes.
