---
name: verify-before-reporting
description: Checklist to run before claiming 5sim-api work is done - changed-file review against the backup, compile check, app start, health check, affected pages in the browser. Use at the end of every change.
---
# Verify before reporting

Run what covers the change; report exact commands and outcomes. Nothing counts unless it ran.

- No git here: `diff -u .backup-<date>/<file> <file>` for every changed file - scope, no secrets,
  no stray files, no session strings or 2FA data in code, logs or SSE payloads.
- `.venv/bin/python -m py_compile app.py config.py`
- Stack up: `docker compose up -d redis db`; app: `bash run_local.sh` starts without a traceback.
- `curl -s -o /dev/null -w '%{http_code}' localhost:5000/login (expect 200; /health needs a login)`
- Schema changed: `\d tgacc` read-only (see the `safe-schema-change` skill).
- UI changed: open the page, run the flow, check the browser console and network errors; check both
  `pl` and `en` texts in `static/i18n.js`.
- Never verify by buying a 5SIM number or logging in to Telegram unless the owner asks for it.
- Compare the result with the request; list what was not verified.

Final report: **WYKONANE / ZWERYFIKOWANE / NIEROZWIĄZANE / RYZYKA / NASTĘPNY KROK**.
