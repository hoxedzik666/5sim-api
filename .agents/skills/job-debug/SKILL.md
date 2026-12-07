---
name: job-debug
description: Root-cause diagnosis of Delivery Hub background job problems - jobs stuck in queued or running, failures and retries, delivery actions (webhook, bot message), link expiry or secret purge that do not run, schedules or alerts that do not fire, worker or scheduler not running, notifications not sent. Use when a job, schedule, alert notification, bot message, delivery action or backup misbehaves.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Job debugging

Find the root cause in code or configuration. Never enqueue, retry or cancel jobs, flush Redis or
call external services (integrations, Telegram Bot API, SMTP) to test a fix unless the owner asks.

## Job path (each layer can lose the job)
1. Trigger: `/jobs/run`, integration, bot and backup actions, `/api/v1/jobs`, or the scheduler ->
   `jobs.core.enqueue`/`create_job`. The `jobs` row in Postgres is the source of truth; a reused
   `idempotency_key` returns the existing job instead of a new one.
2. Queue: `push` puts only the job id on the RQ queue `hub-<dbname>` (`RQ_QUEUE` overrides), RQ id
   `<queue>-<job id>-<attempt>`. Redis down -> the job becomes `failed` / `queue_unavailable` (503).
3. Worker (`flask jobs worker`): `run_job` sets `running`, increments `attempts` and calls the
   handler from `app/jobs/handlers.py` (`integration.test`, `alert.notify`, `channel.test`,
   `maintenance.prune`, `backup.create`, `delivery.action`, `links.expire`, `stock.purge`, `price.refresh`, and
   the `tg_*` handlers on the separate `telegram` queue). Errors are redacted
   into `jobs.error`; retries go back to `queued` with backoff `BACKOFF_S` (delayed in RQ until the
   worker's built-in scheduler releases them) up to `max_attempts`; `PermanentJobError` fails at once;
   `timeout_s` stops slow work. Statuses: `queued|running|succeeded|failed|cancelled`.
4. Scheduler (`flask jobs scheduler`, every 30 s): `tick` under `pg_try_advisory_xact_lock` creates
   jobs for due `schedules` (`next_run_at`) and `SYSTEM_JOBS` (`links.expire` 5 min, `stock.purge` and
   `price.refresh` hourly, `maintenance.prune` daily). `flask jobs tick` runs one tick and creates jobs - only on purpose.
5. Outbound: `app/services/outbound.py` (HTTP checks, Telegram Bot API, SMTP, `OUTBOUND_TIMEOUT_SEC`);
   results land in `alerts`, `delivery_links`, `stock_items` and the job `result`.
6. View: `/jobs/<id>` and `/api/v1/jobs/<id>` (their cancel/retry actions change state - not for diagnosis).

## Evidence (read-only)
- `docker compose ps`; `docker compose logs --tail=200 web worker scheduler db redis`, or the
  `bash scripts/run_local.sh` output in development (web, worker and scheduler in one terminal).
- `curl -s localhost:5000/readyz` (database and redis checks).
- Jobs: `docker exec five_sim_api_db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT id, type, status, attempts, max_attempts, error, queued_at, started_at, finished_at FROM jobs ORDER BY id DESC LIMIT 20"'`
  (do not dump `params` or `result` wholesale).
- Queue: development `docker exec five_sim_api_redis redis-cli LLEN rq:queue:hub-<db>`; production
  `docker exec five_sim_api_redis sh -c 'redis-cli -a "$REDIS_PASSWORD" --no-auth-warning LLEN rq:queue:hub-<db>'`.
- Environment: Flask from the venv needs `POSTGRES_HOST=localhost` and `REDIS_HOST=localhost`
  (`scripts/run_local.sh` sets them). Two installs sharing one Redis must use different databases
  (or `RQ_QUEUE`), otherwise they consume each other's jobs ("job not found in this database").

## Typical causes
- `queued` forever: worker not running, web and worker on different databases/queues, Redis unreachable.
- `running` forever: worker killed mid-job; check the worker log and `timeout_s`.
- Schedule never runs: scheduler not running, `enabled` false, `next_run_at` empty or in
  the future, idempotency key already used for this time bucket.
- The same failure on every attempt: a permanent error that should raise `PermanentJobError`.

## Method
Reproduce, read the exact code path, state the root cause with evidence, fix minimally, verify
(`tests/test_jobs.py`). Keep separate: row created / pushed to RQ / picked by the worker / handler
finished / outbound result / alert, check or usage written.
