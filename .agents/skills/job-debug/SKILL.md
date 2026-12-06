---
name: job-debug
description: Root-cause diagnosis of 5sim-api background job problems - jobs that hang or fail, SSE streams that stop, 5SIM order errors, Telethon login or sell errors, accounts not saved. Use when a buy, login, import, sell or delete-chats job misbehaves.
---
# Job debugging

Find the root cause in code or configuration. Never test a fix by buying a 5SIM number or logging
in to Telegram unless the owner asks for it.

## Job path (each layer can lose the result)
1. Route starts the job: `/api/run`, `/api/accounts/manual-login`, `/api/accounts/import-session`,
   `/api/delete-chats/<id>`, `/api/sell/push-code` -> `_new_job()`.
2. Worker thread: `_run_job_thread`, `_run_manual_login_thread`, `_run_import_session_thread`,
   `_run_delete_chats_thread`, the sell push-code flow.
3. Events: `job.push(type, data)`; the browser reads them through `_sse_stream_job`
   (`/api/stream/<id>`, `/api/sell/stream/<id>`). A thread that dies without `done` leaves the page
   waiting.
4. Operator input: `/api/input/<id>` (whitelisted types, 512 chars) -> `wait_input` timeout.
5. 5SIM: `_buy_number_sync`, `_check_order_sync`, `_cancel_order_sync`, `_finish_order_sync`; an
   error after buying must cancel the order.
6. Persistence: `_save_session` (`sessions/`) and `_save_account_sync` (`tgacc`), read back by
   `_load_session_string`.
7. Cleanup: `_job_cleanup_worker` removes old jobs.

## Environment
- Flask outside Docker needs `POSTGRES_HOST=localhost` and `REDIS_HOST=localhost` (`run_local.sh`).
- `docker compose ps`, `docker compose logs --tail=200 db redis`, `curl -s -o /dev/null -w '%{http_code}' localhost:5000/login (expect 200; /health needs a login)`.

## Method
Reproduce, read the exact code path, state the root cause with evidence, fix minimally, verify.
Keep separate: number bought / code received / Telegram login done / account saved / order finished.
