# Architecture Decision Records — Operations Hub / Delivery Hub

Deciders: project owner (charli3vintage77). Date: 2026-12-06. All Accepted unless noted.

---

## ADR-001: Remove the account generator and transfer flow completely

**Status:** Accepted, still in force under ADR-009 (the Delivery Hub does not bring it back).

**Context.** The old panel bought virtual numbers (5SIM), registered Telegram accounts, stored
StringSessions/2FA data and exposed a public transfer page. Plan §1/§3/§4 forbids these in the
target product. **Decision.** Delete routes, threads, templates, `fivesim`/`telethon`
dependencies and config keys (`API_KEY`, `SELL_SECRET_KEY`, `TELETHON_*`). Legacy rows keep only
metadata (masked phone, country, status, dates) as `resources`; secrets are wiped; `sessions/`
files are deleted. **Options.** Hide behind a flag (rejected: still deployable), keep 410 stubs
(only during the transition, removed in the target). **Consequences.** No path in code can buy
numbers, read login codes or export sessions. Sessions still active on Telegram's side must be
terminated by the owner from their own Telegram app.

## ADR-002: Modular monolith — `create_app()` + Blueprints

| Option | Complexity | Fit |
|---|---|---|
| Keep single `app.py` | Low now, high later | Fails plan §5 |
| **Flask app factory + blueprints per module** | Medium | Keeps Flask/Jinja, testable |
| Django / FastAPI rewrite | High | Rejected in plan §2 |

**Decision.** `app/` package, one blueprint per module, services/repositories separated from HTTP.
**Consequences.** Tests can build an app per test; adding a module is a folder, not edits to a
2 000-line file.

## ADR-003: SQLAlchemy 2 + Alembic (Flask-Migrate) for data and migrations

**Context.** Schema changes ran in `init_db()` at startup. **Decision.** Flask-SQLAlchemy models,
Alembic migrations reproducible from an empty database; the legacy `tgacc` table is migrated in a
data migration and dropped. Raw `psycopg2` calls are removed. **Trade-off.** An ORM adds a layer,
but gives typed models, migrations and test fixtures; queries stay explicit.

## ADR-004: Background work — RQ worker + Postgres job table + own scheduler

| Option | Complexity | Notes |
|---|---|---|
| Threads in the web process (today) | Low | Lost on restart; breaks with >1 process |
| **RQ + `jobs` table** | Low/Medium | Redis already present; durable state in Postgres |
| Celery + beat | Medium/High | More features than needed now |

**Decision.** RQ for execution, `jobs` table for state, a scheduler process that enqueues due
`schedules` under a Postgres advisory lock. Retries with backoff, idempotency keys, cancel,
timeouts. **Revisit** if workflows (chains) become necessary.

## ADR-005: Identity — users, roles, MFA; secrets encrypted with a dedicated key

**Decision.** Users with scrypt password hashes, roles admin/operator/viewer (permission map in
code), mandatory TOTP (setup on first login, replay-protected), per-IP and per-account
rate limiting that fails closed. The shared `PANEL_PASSWORD` only seeds the first `admin` user
(forced password change) and is then unused. Secrets (`secret_refs`, MFA secrets, stock payloads) use
MultiFernet: `APP_ENCRYPTION_KEY` first, plus a key derived from `FLASK_SECRET_KEY` as a read
fallback. Without `APP_ENCRYPTION_KEY` the app logs a warning and encrypts with the derived key
(any environment); `flask security rotate-encryption` re-encrypts everything once the key is set.
Production deployments must set it (documented requirement, not enforced at start-up). **Consequences.** Rotating `FLASK_SECRET_KEY` no longer breaks MFA
once `APP_ENCRYPTION_KEY` is set; losing `APP_ENCRYPTION_KEY` makes stored secrets unrecoverable
(re-enter them; reset MFA with `flask users reset-mfa`).

## ADR-006: CSRF, cookies and headers

**Decision.** Flask-WTF `CSRFProtect` for all non-GET requests (forms: hidden field; fetch:
`X-CSRFToken`), plus Origin/Referer check. Cookies `HttpOnly`, `SameSite=Lax`, `Secure` when
`SESSION_COOKIE_SECURE=1` (default in production). CSP without inline scripts for new templates,
HSTS behind TLS, `Permissions-Policy`. Logout via POST.

## ADR-007: UI — server-rendered Jinja pages + `/api/v1` JSON on the same services

**Decision.** Pages render data server-side and mutate through forms (PRG); `/api/v1` exposes the
same services for automation and the few interactive widgets (job progress, test connection).
Shared design tokens in `static/css/tokens.css` and a small component stylesheet; no frontend
build step, no new JS framework. **Trade-off.** Two thin route layers per module, in exchange for
accessibility, no JS requirement and simple CSRF.

## ADR-008: Deployment — gunicorn, non-root image, private network, dev/prod compose

**Decision.** `gunicorn wsgi:app` (gthread), non-root user in the image, `.dockerignore`,
`docker-compose.yml` (production: DB/Redis without host ports, Redis password, healthchecks,
`web`/`worker`/`scheduler` services) and `docker-compose.dev.yml` (ports bound to 127.0.0.1 for
Hybrid mode). Quality gates in CI: ruff, mypy (gradual), pytest+coverage, pip-audit, bandit,
gitleaks.

## ADR-009: Delivery Hub — products, stock and one-time delivery links

**Status:** Accepted (2026-12-06), scope limited as below. **Context.** Plan v2 turns the hub into a
panel that hands out digital goods through a link generated in the panel: a PGP key + passphrase
for the owner's own encrypted application files, and automatic actions (signed webhook, message from
the owner's bot). **Decision.**

- Tables `products` (`secret_bundle` | `action_only`; bundles `pool` or `shared`), `stock_items`
  (Fernet-encrypted JSON payload), `delivery_links` (only the SHA-256 of a 32-byte token is stored)
  and `product_actions`, migration `0003`.
- Delivery happens only on `POST /d/<token>/claim` (link previews fetched with GET consume nothing).
  The claim is a compare-and-set update; pool items are reserved with `FOR UPDATE SKIP LOCKED` when
  the link is created, so a link never exists without stock.
- The buyer proves the claim with a random cookie scoped to `/d/<token>` (hash stored in the link);
  repeated views are limited by `max_views` and the expiry time.
- Actions run as jobs (`delivery.action`, idempotency key per link and action, retries with backoff).
  A failed action never undoes a delivery; it is visible in Jobs, the overview and the audit log.
- `/d/*` pages: `no-store`, `no-referrer`, `noindex`, same CSP, per-IP and per-token rate limits
  that fail closed, no links to the panel. Only `/d/` and `/static/` should be public at the proxy.
- Delivered payloads are purged after `retention.delivered_secret_days` (default 14).
- Old Operations Hub modules leave the navigation now and the code later (plan stage E).

**Telegram accounts:** initially deferred (stage D decisions D1/D6 pending). Superseded by ADR-011.

**Consequences.** Losing `APP_ENCRYPTION_KEY` loses the stock: keep a copy of the key off the server,
separate from database backups. A `shared` bundle leaks to everyone if one buyer leaks it; prefer a
pool or one key per release.

## ADR-010: Hardening after the December 2026 reviews

**Decision.**
- Outbound HTTP follows redirects manually: each hop is resolved and rejected if it is link-local
  (cloud metadata), multicast, unspecified or reserved. Credentials go only to the original origin.
  Private LAN targets stay allowed on purpose (the hub monitors the owner's own services).
- Changing an integration's provider, URL or authentication requires entering the secret again, so a
  stored secret can never be redirected to a new destination.
- Job state changes are compare-and-set `UPDATE ... WHERE status IN (...)`, so a cancel cannot be
  overwritten by a worker; the RQ queue and job ids are namespaced per database (`hub-<db>`).
- Login limits: 5 attempts per account and `LOGIN_IP_MAX_ATTEMPTS` (default 30) per client IP in 5
  minutes, because many users share one address behind NAT or a proxy.
- Retry and "run now" enforce the job type's permission, like manual runs.

**Accepted risk.** Sessions are signed cookies: logging out clears the cookie in that browser but a
copied cookie stays valid until it expires (8 h). "Sign out everywhere" (session version bump)
revokes all of a user's sessions; server-side session storage is the follow-up if this matters.

## ADR-011: Stage D — Telegram account product type in scope (2026-12-06)

**Status:** Accepted (supersedes the "out of scope" note in ADR-009 for Telegram accounts).

**Decision.** The owner has explicitly requested Stage D: `telegram_account` as a third product type,
including the 5SIM generator, manual login, session import and OTP relay delivery (port of
`_sell_push_code_flow` from `ffcbc64`). This supersedes the deferral in ADR-009.

Implementation constraints (all from the plan §3 and §6):
- Sessions stored only in `stock_items.payload_enc` (Fernet); no `sessions/` files; session strings
  never sent to the browser or written to logs.
- Delivery page shows the buyer only the phone number and 2FA password; the OTP code from 777000
  is shown via polling `/d/<token>/status` (requires claim cookie).
- A separate `telegram` RQ queue with its own worker and 15-minute job timeout, so long handoff jobs
  do not block the main queue.
- The 5SIM API key, Telegram API ID and API hash stored as env vars only (`FIVESIM_API_KEY`,
  `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`); never hardcoded.
- Tests mock Telethon and 5SIM; no real network calls in the test suite.

**Known risk (documented in plan §8).** Telegram's terms prohibit transferring accounts. The panel
does not eliminate account blocks; a complaints policy (replacement within 24 h) is recommended. The
owner accepts this risk.

## Note to ADR-009/ADR-011: the Operations Hub modules were removed (2026-12-06)

Migration `0007_drop_v1_modules` drops six v1 tables — `monitor_checks`, `monitors`, `usage_records`,
`runbooks`, `budgets`, `resources` — together with their screens, CRUD specs, jobs
(`monitor.check`, `budget.evaluate`, `bot.sync`), permissions and translations. The owner approved the
destructive step and a backup was taken first (`backups/hub_*.dump`); `downgrade()` recreates the six
tables and their indexes, but not their data.

Deliberately **kept**: `projects`, `alerts`, `notification_channels` and `integrations.project_id`,
plus the `alerts.manage` and `channels.write` permissions and the `open_alert` / `resolve_alerts` /
`notify_later` helpers with the `alert.notify` handler. They are not Operations Hub leftovers any
more: the next stages reuse `projects` for integration projects, and `alerts` +
`notification_channels` + `alert.notify` as the notification system (feed in the panel, Telegram
channel). Dropping and rebuilding them would be strictly more work and more risk.
