# Operations Hub — owner and operator manual

Private panel for running your own projects: an inventory of services and resources, integrations
(REST APIs and your own Telegram bots), monitors and alerts, background jobs, usage and costs, runbooks,
users with roles, and an audit log. It replaces the old 5SIM account generator, which was removed
(see "History" at the end).

Architecture and decisions: `.docs/architecture/SYSTEM_DESIGN.md`, `.docs/architecture/ADR.md`.
API: `.docs/api/API_CONTRACT.md`. Data retention and ownership: `.docs/architecture/DATA_RETENTION.md`.

## 1. Components

| Process | Command | Role |
|---|---|---|
| web | `gunicorn wsgi:app` (dev: `flask run`) | pages and `/api/v1` |
| worker | `flask jobs worker` | runs background jobs from the RQ queue |
| scheduler | `flask jobs scheduler` | every 30 s enqueues due schedules, monitor checks and system jobs |
| db | PostgreSQL 16 | all data, including the `jobs` table (source of truth for job state) |
| redis | Redis 7 | job queue and sign-in rate limiting |

Each database gets its own queue (`hub-<database name>`), so two installs that share one Redis never
run each other's jobs.

## 2. Local development (Linux)

```bash
# one-off: Python environment (uv-managed venv)
uv venv && uv pip install --python .venv/bin/python -r requirements-dev.txt
cp .env.example .env            # then fill in FLASK_SECRET_KEY, POSTGRES_*, PANEL_PASSWORD, ...

# database and Redis in Docker, published on 127.0.0.1 only
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d db redis

# migrations + web on http://127.0.0.1:5000 + worker + scheduler (Ctrl+C stops all three)
bash scripts/run_local.sh
bash scripts/run_local.sh web    # web only; WEB_PORT=5055 to use another port
```

Checks:

```bash
.venv/bin/ruff check .
.venv/bin/mypy app
POSTGRES_HOST=localhost .venv/bin/python -m pytest -q --cov=app   # uses and resets <POSTGRES_DB>_test
.venv/bin/bandit -q -c pyproject.toml -r app
.venv/bin/pip-audit -r requirements.txt
curl -s localhost:5000/healthz; curl -s localhost:5000/readyz
```

The test database must exist once: `docker exec five_sim_api_db sh -c 'psql -U "$POSTGRES_USER" -d postgres -c "CREATE DATABASE appdb_test"'`.

## 3. Production

```bash
docker compose up -d --build      # migrate (one-off) → web, worker, scheduler, db, redis
```

- Only the web port is published, on `127.0.0.1:${WEB_PORT:-5000}`. Reach it through a VPN
  (WireGuard/Tailscale) or a TLS reverse proxy (Caddy/nginx) on the same host. Never expose
  PostgreSQL or Redis.
- Behind HTTPS keep `SESSION_COOKIE_SECURE=true`. Set `ENABLE_HSTS=true` once TLS is permanent, and
  `TRUSTED_PROXIES=1` when a proxy sets `X-Forwarded-*`.
- `REDIS_PASSWORD` is required by the production compose file.
- Set `APP_ENCRYPTION_KEY` (`flask security gen-key`). If secrets were stored before it was set, run
  `flask security rotate-encryption` once afterwards.
- The image runs as a non-root user and includes `pg_dump` 16 for in-app backups.
- Building the image needs Docker Hub (`python:3.13-slim-bookworm`) and the PostgreSQL apt repository.

## 4. Sign-in and accounts

- Every account signs in with **e-mail + password + a 6-digit authenticator code** (Google
  Authenticator or any TOTP app). An account without an authenticator is shown the setup (QR code and
  key) right after the password, and the secret is stored only after a valid code.
- Codes are single-use (replay protection) and checked for the current ±1 time step.
- Five failed attempts per IP and per account in 5 minutes lock sign-in for that window. If Redis is
  down, sign-in is refused (fails closed).
- Password: at least 12 characters. Changing it signs out other sessions. **Sign out everywhere** on
  the account page revokes every session.
- New users get a temporary password, shown once to the admin, and must change it at first sign-in.

**First admin.** On an install upgraded from the old panel, migration `0002` creates the admin from
`ADMIN_EMAIL` (default `admin@localhost`) and `PANEL_PASSWORD`, and moves the enrolled authenticator, so
the existing Google Authenticator entry keeps working. The password must be changed at first sign-in.
On a fresh install:

```bash
FLASK_APP=wsgi .venv/bin/flask users create-admin --email you@example.com   # prints a one-time password
```

**Lost phone.** An admin uses **Reset authenticator** on the Users page, or on the server:
`POSTGRES_HOST=localhost FLASK_APP=wsgi .venv/bin/flask users reset-mfa --email you@example.com`.
Changing `FLASK_SECRET_KEY` signs everyone out. Without `APP_ENCRYPTION_KEY` it also makes stored
secrets and authenticators unreadable, so set `APP_ENCRYPTION_KEY` first.

### Roles

| Permission | viewer | operator | admin |
|---|:-:|:-:|:-:|
| see everything (except users and settings) | ✓ | ✓ | ✓ |
| projects, resources, runbooks, integrations, monitors, schedules, usage, budgets | | ✓ | ✓ |
| test integrations, run/cancel jobs, acknowledge/resolve alerts, sync bots | | ✓ | ✓ |
| export audit log and configuration | | ✓ | ✓ |
| users, settings, backups, notification channels, configuration import | | | ✓ |

At least one active admin must remain, and admins cannot disable themselves.

## 5. Modules

- **Overview** — open alerts, monitors down, failing integrations, jobs in the last 24 h, spend this
  month, recent jobs and activity.
- **Projects / Resources / Runbooks** — inventory. A resource is metadata only (kind, environment,
  URL, tags, notes). Never store passwords, codes or session data in notes.
- **Integrations** — generic REST API (base URL, health path, auth none/bearer/header/basic) or your own
  **Telegram bot** (official Bot API token from @BotFather). Secrets are encrypted, write-only and shown
  only as `••••1234`. **Test connection** calls the health path. **Rotate secret** replaces the value.
  Each call can record a usage cost (`cost per call`).
- **Telegram bots** — bot username and webhook status via `getMe` / `getWebhookInfo` (**Sync bot info**).
  Bots can send alert notifications. User-account automation is not supported.
- **Jobs** — every background task with status, attempts, parameters, result and a redacted error.
  Manual jobs: integration test, bot sync, monitor check, database backup (admin). Failed jobs retry
  after 10 s, 60 s and 300 s up to the job's limit. Configuration errors fail at once.
- **Schedules** — run a manual job type every N minutes or once at a set time.
- **Monitors** — HTTP check (URL + expected status) or integration test, every N seconds. After
  *failure threshold* consecutive failures a critical alert opens. It resolves on the next success.
- **Alerts** — open → acknowledged → resolved. New alerts are sent to enabled **notification channels**
  (e-mail via SMTP, or a chat through your bot) at or above the channel's minimum severity.
- **Usage & costs** — usage records (from jobs or entered by hand), costs by project and integration,
  CSV/JSON export (spreadsheet formula injection is neutralised).
- **Budgets** — monthly limit per project, integration or globally, evaluated hourly. One alert per
  month when the threshold is crossed.
- **Audit log** — append-only record of sign-ins, changes, jobs and exports (a database trigger blocks
  edits and deletes). Secrets are never recorded.
- **Settings & backups** — retention, default currency, configuration export (no secrets) and import
  (adds new projects, resources and runbooks only), backup files.

UI language: Polish or English (top bar, stored in a cookie). Theme: dark, light or system.

## 6. Backups and restore

```bash
bash scripts/backup.sh            # backups/hub_<UTC time>.dump (pg_dump custom format, mode 600), keeps 14
bash scripts/restore_test.sh      # restores the newest dump into a scratch DB, counts rows, drops it
```

The **Back up now** button runs the same `pg_dump` inside the worker and writes to the `hub_backups`
volume. Copy backups off the server. They contain encrypted secrets and personal data (e-mails,
IPs in the audit log). A real restore into the live database is a destructive operation: stop the app,
take a fresh backup first, then `pg_restore --clean`.

## 7. Database changes

Schema lives in `app/models.py` and Alembic migrations in `migrations/versions/`.

```bash
POSTGRES_HOST=localhost FLASK_APP=wsgi .venv/bin/flask db migrate -m "describe change"   # then review the file
POSTGRES_HOST=localhost FLASK_APP=wsgi .venv/bin/flask db upgrade
POSTGRES_HOST=localhost FLASK_APP=wsgi .venv/bin/flask db current
```

Never edit an applied migration. Take a backup before any destructive step (drop, type change, data
rewrite). The test suite runs every migration from an empty database.

## 8. Troubleshooting

| Symptom | Check |
|---|---|
| `/readyz` returns 503 | `checks` shows which of database/redis is down; `docker compose ps` |
| Sign-in says "temporarily unavailable" | Redis is unreachable (sign-in fails closed) |
| Job stays *queued* | worker running? It must use the same database: queue `hub-<db>` |
| Job *failed* | `/jobs/<id>`: error text (credentials are redacted) and attempts |
| Monitor never runs | scheduler running? monitor enabled? interval ≥ 30 s |
| "The form expired" | CSRF token missing/old: reload the page |
| 403 on a POST from a script | send `X-CSRFToken` and an `Origin`/`Referer` of the same host |

Logs are JSON on stdout (`LOG_FORMAT=text` for development). Tokens, `key=value` secrets and bearer
values are redacted.

## 9. History

Until December 2026 this repository was a 5SIM/Telethon account generator: it bought numbers, logged in
to Telegram accounts, stored StringSessions and 2FA data, and sold access through links. That code, the
`tgacc` and `panel_auth` tables, and the session files were removed. Migration `0002` kept only metadata
(masked phone, country, dates) as archived `telegram_account` resources. The old database dump
(`appdb_dump_*.sql`) is not part of the hub. The owner decides whether to keep it offline or delete it.
Telegram sessions created by the old tool remain valid on Telegram's side until they are terminated
from the account's own Telegram app (Settings → Devices).
