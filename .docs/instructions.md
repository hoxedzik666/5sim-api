# 5sim · Delivery Hub — owner and operator manual

Private panel that hands out digital goods through one-time links: you define products (a PGP key +
passphrase for your own encrypted application files, or an automatic action), add stock, create a
link per sale and send it to the buyer. The buyer opens the link, presses **Claim** and gets the goods;
after each delivery the hub can call your webhook or send a message from your own Telegram bot.
Users with roles, background jobs and an append-only audit log come from the earlier Operations Hub.
The old 5SIM account generator was removed and does not come back (see "History" at the end).

Architecture and decisions: `.docs/architecture/SYSTEM_DESIGN.md`, `.docs/architecture/ADR.md`.
API: `.docs/api/API_CONTRACT.md`. Data retention and ownership: `.docs/architecture/DATA_RETENTION.md`.

## 1. Components

| Process | Command | Role |
|---|---|---|
| web | `gunicorn --config gunicorn.conf.py wsgi:app` (dev: `flask run`) | panel pages, `/api/v1` and the public buyer pages `/d/*` |
| worker | `flask jobs worker` | runs background jobs from the RQ queue |
| scheduler | `flask jobs scheduler` | every 30 s enqueues due schedules and system jobs (link expiry every 5 min, secret purge hourly, pruning daily) |
| db | PostgreSQL 16 | all data, including the `jobs` table (source of truth for job state) |
| redis | Redis 7 | job queue, sign-in and buyer-page rate limiting |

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

- Only the web port is published, on `127.0.0.1:${WEB_PORT:-5000}`. Never expose PostgreSQL or Redis.
- **Exposure.** Buyers must reach `/d/*` from the internet; the panel should not be public. Put a TLS
  reverse proxy (Caddy/nginx) in front and make **only `/d/` and `/static/` public**; everything else
  only through a VPN (WireGuard/Tailscale) or an IP allowlist. Add a rate limit at the proxy as well.
  Example (Caddy):

  ```
  shop.example.com {
      @public path /d/* /static/*
      handle @public { reverse_proxy 127.0.0.1:5000 }
      handle { respond 404 }
  }
  ```
- Set `PUBLIC_BASE_URL` to the public address buyers see (e.g. `https://shop.example.com`); links are
  built from it. Without it the panel's own address is used.
- Buyer-page limits per 5 minutes: `DELIVERY_IP_MAX_REQUESTS` (default 60 per client IP) and
  `DELIVERY_TOKEN_MAX_REQUESTS` (default 30 per link). Without Redis the buyer pages answer 503.
- The access log replaces link tokens with `/d/<redacted>` (`gunicorn.conf.py`). Keep it that way if you
  change the gunicorn command, and do not log full URLs at the proxy either.
- Behind HTTPS keep `SESSION_COOKIE_SECURE=true`. Set `ENABLE_HSTS=true` once TLS is permanent, and
  `TRUSTED_PROXIES=1` when a proxy sets `X-Forwarded-*`.
- `REDIS_PASSWORD` is required by the production compose file.
- Set `APP_ENCRYPTION_KEY` (`flask security gen-key`). If secrets were stored before it was set, run
  `flask security rotate-encryption` once afterwards. **All stock is encrypted with this key: losing it
  loses the stock.** Keep a copy off the server, separate from the database backups.
- `SESSIONS_DIR` (default: `sessions/` next to the application) is the only directory Telegram session
  files may be imported from. It is created on demand with mode 0700; keep it off any public path and
  delete the files once the accounts are in stock — they are full account access.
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
| see everything (except users and settings); never stock secrets | ✓ | ✓ | ✓ |
| products, product actions, stock (add, import, disable), links (create, revoke, extend) | | ✓ | ✓ |
| endpoints (integrations), schedules, test integrations, run/cancel jobs | | ✓ | ✓ |
| export audit log and configuration | | ✓ | ✓ |
| reveal one stock item's secret (audited), users, settings, backups | | | ✓ |

At least one active admin must remain, and admins cannot disable themselves.

## 5. Modules

- **Overview** — stock per product (available / reserved / delivered), recent links, deliveries in
  progress, failed actions and failed jobs.
- **Products** — name, type, text and instructions for the buyer, default validity (hours) and view
  limit, active switch. Types:
  - *Secret bundle* — a PGP key (`.asc`), its passphrase and an optional files URL. **Pool**: every
    buyer gets a different bundle. **Shared**: every buyer of the product gets the newest available
    bundle (one leak exposes it to everyone, so prefer one key per release or a pool).
  - *Action only* — no stock; the goods are the product's actions (e.g. a licence key returned by your
    webhook).
- **Stock** — bundles without secrets: label, status, product. **Add** one bundle (paste or upload the
  key, passphrase, files URL) or **Import** many from a JSON file
  (`[{"label": "...", "key_asc": "...", "password": "...", "files_url": "..."}]`, all rows or none).
  Disable/enable available items. An admin can **reveal** one item's secret (recorded in the audit log),
  e.g. to answer a complaint. Delivered secrets are deleted after `retention.delivered_secret_days`
  (default 14, Settings); metadata stays.
- **Links** — create a link (product, validity, view limit, note). The full address is shown **once**:
  copy it and send it to the buyer. Only a hash is stored, so a lost address cannot be shown again;
  revoke it and create a new one. A pool bundle is reserved when the link is created; no stock = no
  link. Statuses: active → claimed → delivered, or expired / revoked / failed. **Revoke** (active links)
  returns the reserved bundle to stock; **Extend** sets a new expiry for active or delivered links.
- **What the buyer sees** — `/d/<token>`: product name, instructions and a **Claim** button. Opening
  the page (or a chat app fetching a preview) consumes nothing. After Claim the browser gets a cookie
  for this link only; with it the buyer sees the passphrase, downloads the key and sees action results,
  at most *view limit* times until the link expires. Anyone else opening the link sees only "already
  claimed".
- **Actions** — run after every delivery of a product, in order of *position*:
  - *Webhook* — `POST` of JSON (`event`, `delivery_id`, `action_id`, product, note, time) to the
    endpoint's base URL + *path*, signed with HMAC-SHA256 of `<timestamp>.<body>` using the endpoint's
    secret: headers `X-Hub-Signature: sha256=<hex>`, `X-Hub-Timestamp` and `X-Hub-Delivery`
    (`<link id>:<action id>`, the same on every retry: use it to ignore duplicates). Reply with 2xx;
    5xx, 408 and 429 are retried, other errors and redirects are not. With *show result* on, a JSON
    reply's `buyer_message` field (e.g. `{"buyer_message": "Licence: ABCD-1234"}`, up to 2000
    characters) is shown to the buyer (stored encrypted); other replies are not shown.
  - *Telegram message* — your bot sends *text* to *chat ID*; placeholders `{product}`, `{delivery_id}`,
    `{note}`, `{claimed_at}`.
  Actions run as jobs with up to 5 attempts. A failed action never undoes a delivery; it shows on the
  overview, in Jobs and in the audit log.
- **Telegram accounts** — add a pre-owned account to the stock of a *Telegram account* product in one
  of three ways (`TELEGRAM_API_ID` and `TELEGRAM_API_HASH` are required for all of them):
  - *Manual login* — you have the number but no session. Enter the product and the phone; the hub
    starts a login job and opens a **progress page**. The job asks Telegram for the code itself and
    keeps one connection open for the whole login (a code is only valid in the session that asked for
    it), so leave the page open: it shows the stage, a log and the form for whatever is needed next —
    the login code, then the 2FA password if the account has one. If the code sent to the Telegram app
    cannot be used, the hub asks Telegram to resend it as SMS. A wrong code can be retyped (three
    attempts); five minutes of silence fails the job. Without JavaScript, use the input form on the
    job page instead. One login holds a worker slot while it waits.
  - *Import session* — paste a Telethon session string, or import a session file: type a file name
    from the server's session folder (`SESSIONS_DIR`, created on demand with mode 0700) or press
    **Scan session folder** and pick one of the `*.json` files found there
    (`{"phone": ..., "session": ..., "saved_at": ...}`). Only files inside that folder can be read;
    paths that point outside it, and symlinks that leave it, are refused. Leave the phone blank to
    take it from the file.
  - *5SIM generator* — buy a virtual number through 5SIM (`FIVESIM_API_KEY`) and log in automatically;
    the code arrives as an SMS on the order.
  Sessions are stored encrypted in the stock item and never written to files, logs or API responses.
  Codes and 2FA passwords live only in Redis for the length of the login.
- **Endpoints** (integrations) — webhook targets (generic REST: base URL + HMAC secret) and your own
  Telegram bots (Bot API token from @BotFather). Secrets are encrypted, write-only and shown only as
  `••••1234`. **Test connection** checks the endpoint. Addresses in link-local / metadata ranges are
  refused.
- **Jobs** — every background task with status, attempts, parameters, result and a redacted error.
  Failed jobs retry with backoff up to the job's limit. Configuration errors fail at once.
- **Schedules** — run a manual job type every N minutes or once at a set time. System jobs (link
  expiry, secret purge, pruning) run without a schedule.
- **Audit log** — append-only record of sign-ins, changes, link events (created, opened, claimed,
  delivered, viewed, key downloaded, revoked, expired), action results, stock reveals and exports
  (a database trigger blocks edits and deletes). Secrets are never recorded.
- **Settings & backups** — retention (including delivered secrets), configuration export (no secrets),
  backup files.

Projects, resources, monitors, alerts, usage, budgets and runbooks from the Operations Hub are hidden
from the navigation and will be removed (plan stage E).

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
| Creating a link says "out of stock" | the product is a pool bundle with no *available* item: add or enable stock; reserved items return when their links expire or are revoked |
| Buyer sees "already claimed" | the link was claimed from another browser, the view limit is used up, or cookies are blocked; check the link's history, then reveal the item (admin) or create a new link |
| Buyer pages answer 429 / 503 | rate limit hit (wait 5 minutes) / Redis unreachable |
| Action failed | `/jobs/<id>` and the link's audit entries; the delivery itself stands |
| Manual Telegram login asks for nothing | the progress page needs the worker on the `telegram` queue and Redis; check `/jobs/<id>` |
| "Only files inside the server's sessions folder" | put the file in `SESSIONS_DIR` (no symlinks out of it) and use its file name |
| 403 on a POST from a script | send `X-CSRFToken` and an `Origin`/`Referer` of the same host |

Logs are JSON on stdout (`LOG_FORMAT=text` for development). Tokens, `key=value` secrets and bearer
values are redacted; the gunicorn access log shows delivery links as `/d/<redacted>`.

## 9. History

Until December 2026 this repository was a 5SIM/Telethon account generator: it bought numbers, logged in
to Telegram accounts, stored StringSessions and 2FA data, and sold access through links. That code, the
`tgacc` and `panel_auth` tables, and the session files were removed. Migration `0002` kept only metadata
(masked phone, country, dates) as archived `telegram_account` resources. The old database dump
(`appdb_dump_*.sql`) is not part of the hub. The owner decides whether to keep it offline or delete it.
Telegram sessions created by the old tool remain valid on Telegram's side until they are terminated
from the account's own Telegram app (Settings → Devices).

Plan v2 (December 2026) turned the hub into the Delivery Hub (ADR-009). Selling Telegram accounts
(the 5SIM generator, session import and relaying login codes, plan stage D) stays out of scope: ADR-001
remains in force. Migration `0002`'s archived `telegram_account` resources are not stock and cannot be
sold.
