# 5sim-api — Delivery Hub

Flask app (`app/` package, `create_app()` in `app/__init__.py`) with PostgreSQL, Redis, RQ worker and
scheduler (Docker). It hands out digital goods through one-time links (ADR-009). Owner manual:
`.docs/instructions.md`. Design: `.docs/architecture/SYSTEM_DESIGN.md`, `.docs/architecture/ADR.md`.
Plan: `5sim-api-plan-rozwoju-i-audyt.md`.

## Commands (Linux)
- Hybrid (no Docker Hub needed): `docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d db redis`,
  then `bash scripts/run_local.sh` (migrations, web :5000, worker, scheduler).
- Production: `docker compose up -d --build` (gunicorn with `gunicorn.conf.py`).
- Tests: `POSTGRES_HOST=localhost .venv/bin/python -m pytest -q tests/` (resets `<POSTGRES_DB>_test`).
  Lint/types: `.venv/bin/ruff check .`, `.venv/bin/mypy app`. Venv is uv-managed:
  `uv pip install --python .venv/bin/python -r requirements-dev.txt`.
- Migrations: `POSTGRES_HOST=localhost FLASK_APP=wsgi .venv/bin/flask db upgrade` (Alembic in `migrations/`).
- Panel login = e-mail + password + TOTP. Lost phone: Users page **Reset authenticator**, or
  `POSTGRES_HOST=localhost FLASK_APP=wsgi .venv/bin/flask users reset-mfa --email <e-mail>`.

## Agents
- Agents, skills and workflows are generated from one canonical source: `ai-engineering/canonical/`
  (`python3 ai-engineering/bin/aie sync`; `aie check` fails on drift). Never hand-edit a generated file
  in `.claude/agents/`, `.codex/agents/`, `.claude/skills/` or `.agents/skills/` (they carry a
  "Generated" marker); the 8 design skills are hand-managed. Guide: `ai-engineering/README.md`.
- Two domains: the 9 Delivery Hub roles (app) and 18 WAF/infrastructure roles (`waf/`, Docker, proxy,
  monitoring) with `waf-project-manager` as orchestrator. Prompts: `CLAUDE.md` (Claude),
  `CODEX_MASTER_PROMPT.md` (Codex).
- WAF/infra work follows `ai-engineering/canonical/policies/agent-security-policy.md` and uses the
  `aie` tools (read-only Docker access, validated input, redacted output). WAF rules start
  `experimental` in monitor mode; promotion and mode changes are owner decisions.

## Rules
- Do not read `.env` (keys). `sessions/`, `backups/` and `appdb_dump_*.sql` hold data: never open them
  whole, print them, or commit them.
- Never print, log or return secrets: stock payloads, link or claim tokens, integration secrets, TOTP seeds.
- Telegram accounts (`telegram_account` product type, 5SIM generator, session import, OTP relay) are **in scope** per ADR-011. Sessions go only into `stock_items.payload_enc`; never into files, logs or HTTP responses.
- Git repository: commit only when the owner asks; destructive Docker or database commands need approval.
