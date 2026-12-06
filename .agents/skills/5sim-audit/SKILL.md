---
name: 5sim-audit
description: Read-only audit of the real state of 5sim-api (code, database, containers, docs) with evidence. Use when asked to audit, inventory or check the actual state of the project.
---
# 5sim-api audit

Read-only. Do not edit code, write to the database, buy numbers or connect to Telegram.
Never read `.env`, `sessions/*.json` or `appdb_dump_*.sql`.

1. **Sources of truth, in order:** current code and live behaviour, then `.docs/instructions.md`,
   then hypotheses. Report every code/doc mismatch.
2. **Code:** routes and decorators in `app.py`, `config.py` env vars, templates and the SSE events
   they handle, `docker-compose.yml`, `run_local.sh`, `repair.sh`.
3. **Database (read-only):** `docker compose ps`; `\d tgacc`, row counts per `status`
   (credentials stay inside the container). Never select secret columns or phone numbers.
4. **Runtime:** `curl -s -o /dev/null -w '%{http_code}' localhost:5000/login (expect 200; /health needs a login)`; for job problems follow the `job-debug` skill.
5. Delegate wide sweeps to the read-only subagents `repo-architect`, `runtime-investigator`,
   `postgres-reviewer`, `security-reviewer` (at most three, in parallel).

## Report

| Problem | Dowód | Plik / moduł | Waga | Rekomendacja |
|---|---|---|---|---|

Every serious problem needs evidence (file:line or command output). Label hypotheses as such.
End with: what was not checked and why.
