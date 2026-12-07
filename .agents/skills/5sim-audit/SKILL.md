---
name: 5sim-audit
description: Read-only audit of the real state of the Delivery Hub in the 5sim-api folder (code, migrations, containers, tests, docs) with evidence. Use when asked to audit, inventory or check the actual state of the project.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Delivery Hub audit

The skill keeps its old name; it audits the current hub (Flask app factory in `app/`).
Read-only: do not edit code, write to the database or Redis, run `flask db upgrade`, enqueue jobs or
call external services (integrations, Telegram Bot API, SMTP).
Never read `.env`, `sessions/`, `backups/` or `appdb_dump_*.sql`.

1. **Sources of truth, in order:** current code and live behaviour, then `.docs/instructions.md`,
   then hypotheses. Report every code/doc mismatch, including leftovers of the removed legacy panel.
2. **Code:** `git status`, `git log --oneline -10`; `create_app` and the CLI in `app/__init__.py`,
   env vars in `app/config.py`, blueprints and `require(...)` permissions in `app/modules/`, handlers
   and scheduler in `app/jobs/`, `docker-compose.yml`, `docker-compose.dev.yml`, `scripts/`.
3. **Migrations:** `POSTGRES_HOST=localhost FLASK_APP=wsgi .venv/bin/flask db current` must equal
   `db heads`; `app/models.py` must match `migrations/versions/`.
4. **Database (read-only):** `docker compose ps`; `\dt`, `\d <table>`, counts per `jobs.status` and
   open alerts through `docker exec five_sim_api_db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "..."'`
   (credentials stay inside the container). Never select password hashes, MFA secrets,
   `secret_refs.ciphertext` or personal data.
5. **Runtime:** `curl -s localhost:5000/healthz`, `curl -s localhost:5000/readyz`,
   `curl -s -o /dev/null -w '%{http_code}' localhost:5000/login` (expect 200); web, worker and
   scheduler running. For job problems follow the `job-debug` skill.
6. **Quality:** `.venv/bin/ruff check .`, `.venv/bin/mypy app`,
   `POSTGRES_HOST=localhost .venv/bin/python -m pytest -q` (writes only to `<POSTGRES_DB>_test`),
   `.venv/bin/bandit -q -c pyproject.toml -r app`, `.venv/bin/pip-audit -r requirements.txt` (network).
7. Delegate wide sweeps to the read-only subagents `repo-architect`, `runtime-investigator`,
   `postgres-reviewer`, `security-reviewer` (at most three, in parallel).

## Report

| Problem | Dowód | Plik / moduł | Waga | Rekomendacja |
|---|---|---|---|---|

Every serious problem needs evidence (file:line or command output). Label hypotheses as such.
End with: what was not checked and why.
