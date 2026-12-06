# Operations & Integrations Hub — system design

Status: Accepted (2026-12-06). Source: `5sim-api-plan-rozwoju-i-audyt.md` §1, §5, §6, §10.
Owner decisions applied: legacy data = metadata only (secrets wiped, `sessions/` deleted);
RBAC from day one; generic REST connector first; private access (VPN / TLS reverse proxy).

## 1. Requirements

**Functional (from plan §1):** Overview, Integrations, Projects & Resources, Activity & Audit (P0);
Jobs & Automations, Monitoring & Alerts, Usage & Costs, Users & Access, Settings & Backups (P1);
Telegram Bots (official Bot API only), Notes & Runbooks (P2). The account generator, 5SIM,
Telethon sessions, OTP/2FA handling and public transfer links are removed, not hidden.

**Non-functional:**
- 1–10 operators, a few hundred resources, thousands of audit events and check results per day.
  Single host, one Postgres, one Redis. No horizontal scaling target.
- Security first: secrets never returned by any API, page or log; MFA mandatory; CSRF on every
  mutation; audit trail append-only; DB/Redis only on the private container network.
- Jobs survive a restart of the web process; a check failure produces an alert.
- PL/EN UI, keyboard accessible, works on mobile.

**Constraints:** Flask/Jinja stays (plan §2, §5); one-person team plus agents; Docker Hub may be
unreachable, so the app must also run in Hybrid mode (DB+Redis in Docker, app on the host).

## 2. High-level design

```
 Browser ──HTTPS──> reverse proxy (TLS, VPN) ──> gunicorn: Flask app (web)
                                                    │  pages (Jinja)   /api/v1 (JSON)
                                                    │  services ─ repositories (SQLAlchemy)
                                                    ├──────────────> PostgreSQL 16  (state, audit)
                                                    └──enqueue────> Redis 7 ──> RQ worker(s)
                                                                       ▲          │ runs jobs, writes
                                       scheduler (flask jobs scheduler)┘          ▼ results to Postgres
                                       enqueues due schedules every 30 s      external APIs, SMTP,
                                                                              Telegram Bot API
```

- **web** — HTTP only: auth, pages, `/api/v1`, enqueue. Never calls slow external APIs inline
  except a bounded "test connection" that is also run as a job.
- **worker** — `rq worker` with the same code base (`create_app()` context per job).
- **scheduler** — one small loop process; takes a Postgres advisory lock so two copies never
  enqueue the same schedule.
- Redis holds the queue and rate-limit counters only; Postgres is the source of truth for jobs.

## 3. Code layout (plan §5)

```
app/
  __init__.py      create_app(), blueprint registration, CLI
  config.py        validated settings (env), dev/prod/test
  extensions.py    db (SQLAlchemy), migrate, csrf, login_manager, redis
  models/          SQLAlchemy models (one module per domain)
  common/          auth (login, MFA, RBAC), security (headers, crypto, rate limit),
                   audit, errors, pagination, i18n helpers
  modules/<name>/  routes_pages.py, routes_api.py, services.py, forms/validators
  jobs/            job registry, enqueue, runners (worker side), scheduler
  templates/ static/
migrations/        Alembic (Flask-Migrate)
tests/             unit/, api/, security/, integration/
wsgi.py            gunicorn entry point
```

## 4. Data model

All tables: `id BIGINT identity`, `created_at timestamptz default now()`; mutable tables also
`updated_at`, `created_by` (FK users, nullable for system).

| Table | Key columns | Notes |
|---|---|---|
| `users` | email (unique, citext-like lower index), display_name, password_hash, is_active, mfa_secret_enc, mfa_last_step, must_change_password, last_login_at | scrypt hashes (werkzeug) |
| `roles`, `user_roles` | name (admin/operator/viewer) | permissions mapped in code |
| `secret_refs` | name, ciphertext, version, hint (last 4), rotated_at | Fernet; plaintext never leaves the service layer |
| `projects` | name, slug (unique), description, owner_id, tags text[], status | |
| `resources` | project_id, kind, name, environment, status, owner_id, url, tags, notes, attributes jsonb | non-secret metadata only; legacy accounts land here as `kind='telegram_account'` |
| `integrations` | name, provider (`generic_rest`, `telegram_bot`), base_url, auth_type, auth_header, secret_ref_id, project_id, status, last_tested_at, last_test_ok, last_test_message, rate_limit_per_min | |
| `jobs` | type, status (queued/running/succeeded/failed/cancelled), params jsonb, result jsonb, error, attempts, max_attempts, idempotency_key (unique), owner_id, rq_id, timeout_s, queued_at, started_at, finished_at | survives restarts |
| `schedules` | name, job_type, params, interval_s or run_at, enabled, next_run_at, last_job_id, owner_id | |
| `monitors` | name, kind (http/integration), target, integration_id, interval_s, expected_status, timeout_s, enabled, last_status, last_checked_at, consecutive_failures | |
| `monitor_checks` | monitor_id, ok, status_code, latency_ms, message, checked_at | retention-pruned |
| `alerts` | source_type, source_id, severity, title, message, status (open/acknowledged/resolved), opened_at, resolved_at | |
| `notification_channels` | kind (email/telegram_bot), name, target, integration_id, enabled | |
| `usage_records` | integration_id, project_id, metric, quantity, unit_cost, cost, currency, occurred_at, source | |
| `budgets` | name, scope (project/integration), scope_id, period (month), limit_amount, currency, alert_threshold_pct | |
| `runbooks` | title, body (plain text/markdown shown as text), project_id, resource_id, tags | |
| `audit_events` | actor_id, actor_label, action, target_type, target_id, ip, request_id, details jsonb | append-only (DB trigger blocks UPDATE/DELETE) |
| `app_settings` | key (PK), value jsonb | non-secret settings, retention days |

Removed: `tgacc` (after metadata migration), `panel_auth` (MFA moves to `users`).

## 5. API (`/api/v1`)

- Session cookie auth + `X-CSRFToken` header for mutations; `Origin`/`Referer` must match host.
- Errors: `{"error": {"code": "validation_error", "message": "...", "fields": {"name": "..."}}}`
  with 400/401/403/404/409/422/429/503. Lists: `?limit=50&offset=0` → `{"items": [...], "total": n}`.
- Resources: `projects`, `resources`, `integrations` (+ `POST /{id}/test`, `POST /{id}/rotate-secret`),
  `jobs` (+ `POST /{id}/cancel`), `schedules`, `monitors`, `alerts` (+ ack/resolve),
  `usage`, `budgets`, `runbooks`, `audit` (read/export), `users` (admin), `me`.
- Serializers are explicit allow-lists; secrets appear only as `{"secret": {"set": true, "hint": "••••a1b2", "version": 3}}`.
Contract details: `.docs/api/API_CONTRACT.md`.

## 6. Jobs, retries, idempotency

`enqueue(type, params, idempotency_key=None)` inserts a `jobs` row first (unique key → 409/returns
existing), then pushes an RQ job carrying only the job id. Runner loads the row, marks `running`,
executes the registered handler with a timeout, writes `result`/`error`. Retries: RQ `Retry`
with backoff 10 s / 60 s / 300 s, bounded by `max_attempts`. Cancel: queued → removed from queue;
running → RQ stop command, status `cancelled`. Progress UI polls `GET /api/v1/jobs/{id}` (no
long-lived SSE connections tying up gunicorn workers).

## 7. Security model

Users + roles (admin: everything; operator: manage projects/resources/integrations/jobs/monitors;
viewer: read only, no audit export). Login = email + password, then TOTP (setup on first login),
rate-limited per IP and per account, fail-closed without Redis. Session cookie `Secure` (prod),
`HttpOnly`, `SameSite=Lax`, 8 h lifetime, rotated on login; logout is POST. Headers: CSP
(`default-src 'self'`; no inline script in new templates), HSTS when `TLS=true`,
`Permissions-Policy`, `Referrer-Policy: same-origin`, frame deny. Encryption key `APP_ENCRYPTION_KEY`
(separate from `FLASK_SECRET_KEY`; derived from it with a warning only in development).
Logs: JSON lines with request_id/job_id; a redaction filter masks token-like values.

## 8. Reliability and operations

Health: `/healthz` (public, `{"status":"ok"}` only) and `/readyz` (DB + Redis reachability, no
error text). Backups: `scripts/backup.sh` (pg_dump to `backups/`, chmod 600) and
`scripts/restore_test.sh` (restore into a throwaway database and run integrity checks).
Retention: `monitor_checks` 30 days, finished `jobs` 90 days, audit kept (configurable).

## 9. Trade-offs and what to revisit

- **Server-rendered pages + JSON API on the same services** — little JS, accessible, CSRF via
  forms; costs some duplication in route layers. Revisit if a SPA is ever approved.
- **RQ over Celery** — fewer moving parts, Redis already present; no complex workflows or
  periodic tasks built in (own scheduler). Revisit if chains/chords are needed.
- **Polling over SSE for job progress** — simpler under gunicorn; up to 2 s latency.
- **Single Postgres + Redis** — enough for the stated scale; backups are the main resilience.
- Revisit: per-integration rate limiting in the worker, SSO/OIDC for users, multi-host workers.
