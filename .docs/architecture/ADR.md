# Architecture Decision Records — Operations & Integrations Hub

Deciders: project owner (charli3vintage77). Date: 2026-12-06. All Accepted unless noted.

---

## ADR-001: Remove the account generator and transfer flow completely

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
(forced password change) and is then unused. Secrets (`secret_refs`, MFA secrets) use Fernet with
`APP_ENCRYPTION_KEY`; in development it may be derived from `FLASK_SECRET_KEY` with a warning,
in production it is required. **Consequences.** Rotating `FLASK_SECRET_KEY` no longer breaks MFA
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
