---
name: verify-before-reporting
description: Checklist to run before claiming Delivery Hub work is done - git diff review, compile, ruff, mypy, pytest, app start, /healthz and /readyz, login page, affected pages in the browser with screenshots. Use at the end of every change.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Verify before reporting

Run what covers the change; report exact commands and outcomes. Nothing counts unless it ran.

- `git status` and `git diff` for every changed file - scope, no secrets, no stray files, no
  tokens, TOTP secrets or decrypted values in code, logs, audit details or job errors.
- `.venv/bin/python -m py_compile <changed .py files>`, `.venv/bin/ruff check .`, `.venv/bin/mypy app`
- Tests: `POSTGRES_HOST=localhost .venv/bin/python -m pytest -q` (uses and resets `<POSTGRES_DB>_test`).
- Security-relevant change: `.venv/bin/bandit -q -c pyproject.toml -r app`; dependencies changed:
  `.venv/bin/pip-audit -r requirements.txt`.
- Stack up: `docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d db redis`; app:
  `bash scripts/run_local.sh` (web, worker, scheduler) starts without a traceback.
- `curl -s localhost:5000/healthz` (ok), `curl -s localhost:5000/readyz` (database and redis ok),
  `curl -s -o /dev/null -w '%{http_code}' localhost:5000/login` (expect 200).
- Schema changed: `flask db current` equals `flask db heads` (see the `safe-schema-change` skill).
- Jobs changed: run the flow and check the `jobs` row status (see the `job-debug` skill).
- UI changed: open the page logged in, run the flow, take screenshots, check the browser console for
  CSP and JS errors and the network tab; check `pl` and `en` (keys in `app/i18n/pl.json` and `en.json`).
- Never verify by calling real external services (integrations, Telegram Bot API, SMTP) unless the
  owner asks for it.
- Compare the result with the request; list what was not verified.

Final report: **WYKONANE / ZWERYFIKOWANE / NIEROZWIĄZANE / RYZYKA / NASTĘPNY KROK**.
