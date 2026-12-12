# Management panels (`panels/`)

One Python package, one image (`platform-panels`, `panels/Dockerfile`), several processes
(`.docs/architecture/INFRA_V2_CONTRACTS.md` section 1). Design: `.docs/architecture/INFRA_V2.md`
section 7; UI: `infra/panels/design-system.md`.

| Path | What |
|---|---|
| `config.py` | env + `*_FILE` secrets (contract section 2); fails fast in production (`PANELS_ENV` unset) |
| `migrate.py` | `python -m panels.migrate`: Alembic upgrade + grants for every schema tree |
| `gunicorn.conf.py` | shared by every panel web process (port 8000, no control socket, no query strings in logs) |
| `common/` | app factory, auth (scrypt, TOTP, step-up), RBAC, CSRF + same-origin, client-cert gate, audit, i18n, base layout, CLI |
| `static/css/` | `tokens.css` (Hub tokens + WAF tokens), `panel.css` (components) |
| `i18n/` | `pl.json` (default), `en.json` - same keys |
| `waf_panel/` | WAF panel (schema `waf`), `publisher.py`, `event_sink.py`, `keys.py`, `cli.py` |
| `infra_status/` | infra-status sidecar (separate owner); tests in `panels/infra_status/tests` |
| `infra_admin/` | infra admin panel (schema `infra`): services, resources, network drift, WireGuard, backups, certificates, app onboarding; tests in `panels/infra_admin/tests` (own conftest and throwaway cluster); `python -m panels.infra_admin.tests.support --port N --token-file F` runs a fake infra-status for manual checks |
| `tests/` | `python -m pytest -q panels/tests` (starts a throwaway PostgreSQL and redis-server under /tmp) |

All panel suites: `.venv/bin/python -m pytest -q panels/tests panels/infra_status/tests panels/infra_admin`.
The section below is the original guide used to build `infra_admin/`; the shipped grants are narrower
(see contract section 3).

## Adding a panel (the infra admin, schema `infra`)

1. **Models** - `panels/infra_admin/models.py`:
   ```python
   from panels.common.models import make_auth_models
   AUTH = make_auth_models("infra")        # users, audit_events, stepup_grants, auth_throttle in schema infra
   ```
   Own tables: `__table_args__ = {"schema": "infra"}` on `panels.common.extensions.db.Model`.
2. **Migrations** - `panels/infra_admin/migrations/`:
   - `env.py`: `from panels.common.alembic_env import run_migrations` / `run_migrations(schema="infra")`
   - `script.py.mako`: copy `panels/waf_panel/migrations/script.py.mako`
   - `versions/infra_0001_initial.py` (revision ids prefixed `infra_`, `down_revision = None`):
     `from panels.common import migration_ops as mo` then `mo.create_auth_tables(op, "infra")` and your
     tables; `mo.append_only(op, "infra", "<table>")` for any further append-only table.
   - The version table is `infra.alembic_version`, independent of the `waf` chain.
   `panels/migrate.py` already lists `Tree("infra", panels/infra_admin/migrations, "panels.infra_admin.grants")`
   and picks it up as soon as `env.py` exists - no edit needed.
3. **Grants** - `panels/infra_admin/grants.py`: `SCHEMA = "infra"` and
   `GRANTS = {"infra_admin": ["GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {schema} TO {role}",
   "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {schema} TO {role}"]}` (contract section 3: everything
   in `infra` only; keep the audit table INSERT/SELECT only if you want the privilege boundary too).
   Grants run after every upgrade, only for roles that exist, and are idempotent.
4. **App** - `panels/infra_admin/app.py`:
   ```python
   SPEC = PanelSpec(name="infra", schema="infra", title_key="infra.brand", models=AUTH,
                    home_endpoint="infra.services", totp_issuer="Infra admin", blueprints=(bp,),
                    nav=(NavItem("infra.services", "infra.nav.services"), NavItem("admin.audit_log", "nav.audit", "operator"),
                         NavItem("admin.users", "nav.users", "owner")),
                    template_folder=Path(__file__).parent / "templates",
                    required_secrets=("DB_PASSWORD", "SECRET_KEY", "FERNET_KEY", "INFRA_STATUS_TOKEN"))
   def create_app(config=None): return create_panel_app(SPEC, config)
   ```
   `wsgi.py`: `app = create_app()`. `cli.py`: `panels.common.cli.main(create_app, "python -m panels.infra_admin.cli")`.
   You get `/healthz`, login + TOTP enrolment, `/stepup`, `/account`, `/users` (owner), `/audit`
   (operator), CSRF, same-origin, the client-cert gate and the base layout for free.
5. **Pages** - guard every view with `@require("viewer"|"operator"|"owner")` (a test asserts that every
   route of the WAF panel has one; copy it). Dangerous actions (restarts, D2): `@require("owner")` and
   `panels.common.auth.consume_stepup("<purpose>", request.form.get("stepup_code"))`, then
   `panels.common.audit.record(action, target, before, after)` and commit. Templates extend `base.html`
   and import macros from `_macros.html` (`csrf()`, `stepup_field(always=true)`, badges). Render any
   value from containers/hosts with `| inert`; never `|safe`.
6. **Text** - add keys to both `panels/i18n/pl.json` and `en.json` (prefix `infra.`).

## Secrets and env actually read

`DB_HOST`, `DB_PORT` (5432), `DB_NAME`, `DB_USER`, `REDIS_HOST`, `REDIS_PORT` (6379), `REDIS_USER`,
`TRUSTED_PROXIES` (0), `REQUIRE_CLIENT_CERT` (1), `PANEL_BASE_URL`, `INFRA_STATUS_URL`, `WAF_KEY_ID`,
`HEARTBEAT_FILE` (`/tmp/heartbeat`), `PANELS_ENV` (`production`), `PAYLOAD_CACHE_ROLE` (`owner`),
gunicorn: `GUNICORN_WORKERS` (2), `GUNICORN_LOG_LEVEL` (info), `FORWARDED_ALLOW_IPS` (127.0.0.1).
Secret files: `DB_PASSWORD_FILE`, `REDIS_PASSWORD_FILE`, `SECRET_KEY_FILE`, `FERNET_KEY_FILE` (one
Fernet key per line, first encrypts), `SIGNING_KEY_FILE`, `INFRA_STATUS_TOKEN_FILE`.

## Owner bootstrap (WAF panel)

```bash
python -m panels.migrate                                        # as DB_USER=waf
python -m panels.waf_panel.keys generate --out-dir infra/secrets/tmp --key-id k2026a
#   -> k2026a.pem becomes the waf_config_signing_key secret; k2026a.pub goes to waf/keys/
python -m panels.waf_panel.cli create-owner --email owner@example.org
python -m panels.waf_panel.cli import-config --apps waf/apps/apps.json --rules waf/rules/core.json
# sign in (TOTP enrolment), Config page -> Publish (owner + authenticator code)
```

### First owner from the browser (first-run wizard)

While a panel's schema has no users, `create_panel_app` serves a shared first-run wizard at `/setup/`
(every other route redirects there; the mTLS client-cert gate and security headers still apply). As an
alternative to `create-owner`, open the panel and:

```bash
python -m panels.<panel>.cli setup-code    # prints a one-time code (hash only in Redis, 30 min, single use)
# open /setup/ -> enter the code -> set the owner e-mail + password -> enrol the authenticator
```

The wizard creates exactly one owner (audited as `users.created`, actor `setup`), then hands off to the
existing first-login TOTP enrolment. Once any user exists the wizard closes (it redirects to the login
page). It needs a writable Redis for the one-time code; where a panel has none (e.g. the infra admin),
use `create-owner`. `create-owner` / `reset-totp` remain the supported fallbacks.
