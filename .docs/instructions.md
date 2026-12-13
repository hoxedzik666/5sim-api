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
| shop | the same command with `HUB_ROLE=shop` (dev: `bash scripts/run_local.sh shop`) | the public Client Hub: published home page or catalogue `/`, catalogue `/shop`, site pages `/p/<slug>`, `/contact`, `/pgp.asc`, buyer pages `/d/*`, `/healthz`; no panel, no `/api/v1`, no login, no `/site/*` or `/onboarding/*` |
| worker | `flask jobs worker` | runs background jobs from the RQ queue |
| scheduler | `flask jobs scheduler` | every 30 s enqueues due schedules and system jobs (link expiry every 5 min, secret purge hourly, pruning daily) |
| db | PostgreSQL 16 | all data, including the `jobs` table (source of truth for job state) |
| redis | Redis 7 | job queue, sign-in and buyer-page rate limiting |

Each database gets its own queue (`hub-<database name>`), so two installs that share one Redis never
run each other's jobs.

RQ carries only the job id, as JSON (`app/jobs/rq_safety.py`): no pickle, and the worker runs no
callable except `app.jobs.core.run_job` and no RQ callbacks, so a write to Redis cannot run code in
the worker. Web, shop and workers must run the same version: jobs queued by an older (pickle)
version fail on upgrade, so let the queue drain first, or retry such jobs from **Jobs** afterwards.

In `docker-compose.yml` the `internal` network (db, redis, migrate, scheduler) has no internet
route (`internal: true`); web, shop and the workers also join `egress` for published ports and
outbound calls. An existing stack must be recreated once to pick this up:
`docker compose down && docker compose up -d` (never `down -v`, which deletes the data volumes).

## 2. Local development (Linux)

```bash
# one-off: Python environment (uv-managed venv)
uv venv && uv pip install --python .venv/bin/python -r requirements-dev.txt
python3 scripts/setup_env.py --profile dev   # .env from .env.example: generates FLASK_SECRET_KEY,
                                             # APP_ENCRYPTION_KEY, POSTGRES_PASSWORD (dev Redis has no password)

# database and Redis in Docker, published on 127.0.0.1 only
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d db redis

# migrations + web on http://127.0.0.1:5000 + worker + scheduler (Ctrl+C stops all three)
bash scripts/run_local.sh
bash scripts/run_local.sh web    # web only; WEB_PORT=5055 to use another port
```

File products need the GnuPG `gpg` executable on the panel process `PATH`; the Docker image includes
it, while a local development machine must provide its own GnuPG installation.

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
python3 scripts/setup_env.py --profile production   # once: .env with generated secrets (mode 0600)
docker compose up -d --build      # migrate (one-off) → web, shop, worker, scheduler, db, redis
docker compose exec web flask setup code            # one-time code for the first-run wizard at /setup/
```

- Only the web (panel) port `127.0.0.1:${WEB_PORT:-5000}` and the shop port
  `127.0.0.1:${SHOP_PORT:-5001}` are published. Never expose PostgreSQL or Redis.
- **Exposure.** Buyers must reach the shop and `/d/*` from the internet; the panel should not be
  public. The `shop` service (`HUB_ROLE=shop`, same image, database and Redis) registers only the
  catalogue, the published site pages, the contact page, the buyer pages and `/healthz`/`/readyz`:
  the panel, `/api/v1`, login, `/setup`, `/onboarding` and the site builder `/site` do not exist in
  that process (every such URL is 404), so a proxy mistake cannot expose them. The WAF registry
  (`waf/apps/apps.example.json`, app `hub`) lets through only the public paths: `/`, `/shop`, `/p/`,
  `/d/`, `/static/`, `/healthz`, `/contact`, `/pgp.asc`, `/lang/`. Point the public domain at the shop port and keep the panel (web) behind a VPN
  (WireGuard/Tailscale) or an IP allowlist. Add a rate limit at the proxy as well. Example (Caddy):

  ```
  shop.example.com {
      reverse_proxy 127.0.0.1:5001
  }
  ```

  The shop process uses its own session cookie name (`hub_shop_session`) and never signs anyone in.
  Its pages are rate limited per client IP (`SHOP_IP_MAX_REQUESTS`, default 120 per 5 minutes; without
  Redis they answer 503) and carry `noindex`. The shop service trusts one proxy hop by default
  (`SHOP_TRUSTED_PROXIES`, default 1; its port is bound to 127.0.0.1, so only your local proxy reaches
  it) so the limits count buyers, not the proxy; the panel keeps its own `TRUSTED_PROXIES`. The shop
  reads the same `.env` as the panel (it needs `APP_ENCRYPTION_KEY` to hand out goods on `/d/*`), so
  protect the host as a whole. Cards show the product **name**: name shop products as buyers should
  see them.
  Without the shop service, the older setup still works: expose only `/d/` and `/static/` of the web
  port.
- Set `PUBLIC_BASE_URL` to the public address buyers see (the shop domain, e.g.
  `https://shop.example.com`); delivery links are built from it. Without it the panel's own address
  is used.
- Buyer-page limits per 5 minutes: `DELIVERY_IP_MAX_REQUESTS` (default 60 per client IP) and
  `DELIVERY_TOKEN_MAX_REQUESTS` (default 30 per link). Without Redis the buyer pages answer 503.
- Shop API (`POST /api/v1/external/links`, section 5 *API tokens*): `API_TOKEN_IP_MAX_FAILURES`
  (default 20 failed token checks per client IP), `API_TOKEN_MAX_REQUESTS` (default 60 per token),
  `API_TOKEN_WINDOW_SEC` (default 300). Behind a proxy set `TRUSTED_PROXIES=1`, otherwise every
  client shares the proxy's address for the failure limit.
- The access log replaces link tokens with `/d/<redacted>` (`gunicorn.conf.py`). Keep it that way if you
  change the gunicorn command, and do not log full URLs at the proxy either.
- Behind HTTPS keep `SESSION_COOKIE_SECURE=true`. Set `ENABLE_HSTS=true` once TLS is permanent, and
  `TRUSTED_PROXIES=1` when a proxy sets `X-Forwarded-*`.
- `REDIS_PASSWORD` is required by the production compose file (Redis runs with `--requirepass`); the dev
  override runs Redis without a password. The wizard's **Redis authentication** check connects once
  without credentials to see which of the two the server really does, and warns when a production
  Redis accepts unauthenticated connections.
- Set `APP_ENCRYPTION_KEY` (`flask security gen-key`). If secrets were stored before it was set, run
  `flask security rotate-encryption` once afterwards. **All stock is encrypted with this key: losing it
  loses the stock.** Keep a copy off the server, separate from the database backups.
- `SESSIONS_DIR` (default: `sessions/` next to the application) is the only directory Telegram session
  files may be imported from, and where encrypted backup session files are written. It is created on
  demand with mode 0700; keep it off any public path. Plaintext files you dropped in for an import are
  full account access: delete them once the accounts are in stock. In Docker it is `/app/sessions`,
  bind-mounted from `./sessions` on the host for the web and both workers (`docker-compose.yml`). The
  containers run as uid 10001, so give that user write access once, before the first start:

  ```bash
  bash scripts/prepare_sessions_dir.sh     # mkdir ./sessions, mode 700, ACL rwx for uid 10001 and for you
  ```

  It needs `setfacl` (Debian: `apt install acl`); without it, `sudo chown 10001 sessions` works too.
  **Settings → Platform status** shows whether the folder is writable (yes/no, never the path).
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

**First run (fresh install).** While the database has no user, `/login` redirects to the setup wizard
at `/setup/`; once any account exists every `/setup/` page answers 404, so there is no public sign-up.

1. **Start** — what the hub is, the steps ahead and the state of PostgreSQL, migrations and Redis. Enter
   the one-time **setup code**, which proves you have access to the server:

   ```bash
   docker compose exec web flask setup code                                # Docker
   POSTGRES_HOST=localhost FLASK_APP=wsgi .venv/bin/flask setup code       # local venv
   ```

   It is printed only to your terminal (never logged), valid for 30 minutes and single-use; only its
   SHA-256 is kept in Redis. Running the command again replaces the previous code.
2. **Administrator** — user name (shown in the panel and audit log), e-mail (the sign-in name), password
   (at least 12 characters) and confirmation. There is no default password; the session keeps only an
   encrypted password hash until the account is created.
3. **Security & configuration** — checks of the database, migrations, Redis connection and Redis
   authentication, `FLASK_SECRET_KEY` (length, not a placeholder), `APP_ENCRYPTION_KEY`,
   `SESSION_COOKIE_SECURE`, debug mode, `PUBLIC_BASE_URL` and a leftover `PANEL_PASSWORD`. Only states are
   shown, never values. Red items block the last step: fix `.env`, restart and reload.
   **Create administrator account** creates the admin (role `admin`, audit events `user.created` and
   `setup.completed`) and continues to step 4.
4. **Authenticator** — the usual TOTP enrolment at `/login/mfa`; after a valid code you are signed in.

The Flask secret key cannot be generated by the web wizard: the app refuses to start without it. Secrets
come from `scripts/setup_env.py`, which fills only empty values in `.env` (written atomically, mode 0600,
never a symlink), prints variable names but no values, and never overwrites an existing value unless you
pass `--force-key NAME` (rotating `FLASK_SECRET_KEY` signs everyone out; rotating database or Redis
passwords on existing volumes breaks the connection). `--profile production` also generates
`REDIS_PASSWORD`; `--profile dev` leaves it empty because the dev Redis has no password. `--dry-run` shows
what would change.

**First admin from the old panel.** On an install upgraded from the old panel, migration `0002` creates the
admin from `ADMIN_EMAIL` (default `admin@localhost`) and `PANEL_PASSWORD`, and moves the enrolled
authenticator, so the existing Google Authenticator entry keeps working. The password must be changed at
first sign-in. Remove `PANEL_PASSWORD` from `.env` afterwards. Without
the wizard you can still create an admin on the server:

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
| reveal one stock item's secret or re-show one link's address (audited), users, settings, backups | | | ✓ |
| API tokens for shops and bots (create, disable, delete) | | | ✓ |
| delete a product that still has links or stock (with the typed product name as confirmation) | | | ✓ |
| site pages: create, edit metadata and draft blocks, preview (`site.manage`) | | ✓ | ✓ |
| publish or unpublish a page, change the theme, change or delete a page that is already live (`site.publish`) | | | ✓ |
| first-run checklist `/onboarding/` (`settings.manage`) | | | ✓ |

At least one active admin must remain, and admins cannot disable themselves.

A denied action always answers **HTTP 403** ("Brak dostępu" / "No access") — on pages and on
`/api/v1` alike. Hiding a button is only cosmetic; the server-side check is what protects the data.

## 5. Modules

- **Overview** — stock per product (available / reserved / delivered), recent links, deliveries in
  progress, failed actions and failed jobs. On top: links created and delivered, claim rate
  (delivered / created) and failed delivery actions for the last 7 days next to the 7 days before,
  and a 14-day chart of links created and delivered per day (UTC calendar days). **In progress**
  lists the oldest 8 links a buyer has claimed but not yet received (*claimed* / *handoff*) with the
  total count; a link waiting longer than the handoff timeout (Settings,
  `telegram.handoff_timeout_min`) is marked as stuck. **5SIM balance** appears when an active
  `fivesim` integration exists: it shows the balance stored by that integration's last **Test**
  (the page itself never calls 5SIM); use **Test** to refresh it. `GET /api/v1/overview` also
  returns `kpis` and `trend` (days as ISO dates).
- **Products** — name, type, price in USD (optional), text and instructions for the buyer, default
  validity (hours) and view limit, active switch. **Price:** the product list and page show the USD
  price and, next to it, the Monero equivalent with the date of the rate (`≈ 0.2500 XMR`, "XMR rate
  from …"). The rate comes from the system job `price.refresh` (every hour, CoinGecko, no key; an
  active `coingecko` integration overrides the address) and is stored in `app_settings`
  (`price.xmr_usd`). With no rate, or a rate older than 24 h, the panel shows the USD price and
  "XMR rate unavailable" — never a guessed number. **Delete**: a product with no links and no stock is deleted at once
  (operator or admin). A product that still has links or stock can be deleted only by an **admin**,
  who must type the exact product name into the confirmation field (`confirm` in the form or in the
  JSON body of `DELETE /api/v1/products/<id>`); otherwise the hub answers 403
  (`delete_requires_admin`) or 409 (`delete_confirmation_required`) and the page shows a message.
  Deleting then, in one transaction, revokes the active links (their addresses stop working at
  once), deletes every link and every stock item of the product (the encrypted secrets go with them;
  **this cannot be undone** except from a database backup) and the product's actions. It is refused
  with 409 (`product_handoff_in_progress`) while any link of the product is *claimed* — a buyer is
  still receiving an account. The product page shows what a delete would remove. The audit log gets
  `product.deleted` with counts only (links, active links revoked, stock available / reserved /
  delivered) plus one `link.revoked` (reason `product_deleted`) per active link. Encrypted backup
  session files in `SESSIONS_DIR` are **kept**: a deleted Telegram account can be brought back with
  *Import session*. Deactivating a product (active switch) is the non-destructive alternative.
  Types:
  - *Secret bundle* — a PGP key (`.asc`), its passphrase and an optional files URL. **Pool**: every
    buyer gets a different bundle. **Shared**: every buyer of the product gets the newest available
    bundle (one leak exposes it to everyone, so prefer one key per release or a pool).
  - *File* — upload a file up to 5 MiB. The source is encrypted at rest; when a delivery link is
    created, the hub encrypts a per-link copy with a random PGP passphrase and then to the buyer's
    PGP public key. After claiming the link, the buyer gets both the `.asc` file and passphrase; they
    decrypt first with the matching private key and then with the passphrase. **Pool** consumes a source file per
    link; **Shared** reuses the source but still creates a distinct ciphertext for each buyer key.
    Payment remains external: after confirmation, pass `recipient_public_key` when creating the link.
  - *Action only* — no stock; the goods are the product's actions (e.g. a licence key returned by your
    webhook).
- **Stock (magazyn)** — bundles, files and accounts without their secrets: label, status, product. **Add** one
  bundle (paste or upload the key, passphrase, files URL), upload a file (up to 5 MiB), or **Import** many
  PGP bundles from a JSON file (`[{"label": "...", "key_asc": "...", "password": "...", "files_url": "..."}]`, all rows or none).
  Filter the list by product and by status (all / available / reserved / delivered / failed / disabled).
  Disable/enable available items. An admin can **reveal** one item's secret or inspect a file's safe
  metadata (both recorded in the audit log), e.g. to answer a complaint. Delivered secrets are deleted after `retention.delivered_secret_days`
  (default 14, Settings); metadata stays.
  **Write backup file** (operator or admin; `POST /stock/<id>/session-backup`, API
  `POST /api/v1/stock/<id>/session-backup`) writes the encrypted backup session file for an existing
  Telegram account that has none yet — e.g. one added before backups existed, or while they were off.
  The session is decrypted only in memory and written encrypted; the audit log records only the item
  and whether it worked (`stock.session_backup_written`). It ignores the `sessions.backup_files`
  setting (it is an explicit action) and answers 409 (`backup_not_possible`) for an item that is not a
  Telegram account, has no stored session any more, or already has a backup file; 503 via the API
  when the folder is not writable.
  One item's page shows what can safely be shown: id, creation time, status, where it came from
  (`meta.source`), whether the secret is still stored or already purged, the name of its backup
  session file if it has one, whether it can still back a new link, and — for a Telegram account —
  the phone number masked to its last four digits (`••••1234`). **Operation history** on the same page
  is read from the audit log (added, enabled, disabled, revealed, delivered…); there is no second
  table and the audit log is never edited. A session string, a 2FA password, PGP material and a full
  phone number never appear in a list, on a page, in an API response, in a log or in an audit entry.
- **Links** — create a link (product, validity, view limit, note). The full address is shown right
  after it is created: copy it and send it to the buyer. If it is lost, an **admin** can re-show the
  same address from the link's page (audited as `link.revealed`) — the token is not rotated, so any
  address already sent to the buyer keeps working. Links created before migration `0006`, and links
  that are revoked, expired or past retention, have no stored token and report that the address cannot
  be shown again; revoke and create a new one. A pool bundle is reserved when the link is created;
  no stock = no link. Statuses: active → claimed → delivered, or expired / revoked / failed.
  **Revoke** (active links) returns the reserved bundle to stock; **Extend** sets a new expiry for
  active or delivered links.

  *Trade-off (December 2026).* To make re-showing possible, the raw link token is now kept in
  `delivery_links.token_enc`, **Fernet-encrypted**, next to the SHA-256 `token_hash` that is still the
  only lookup key. The database therefore holds recoverable addresses of live links. What protects
  them is `APP_ENCRYPTION_KEY`, which belongs outside the server (and outside the backups): a database
  dump or a stolen `backups/*.dump` alone does not expose a single live link. Set
  `APP_ENCRYPTION_KEY`; without it the hub falls back to a key derived from `FLASK_SECRET_KEY`, which
  does live on the server. The token is wiped as soon as it is useless — on revoke, on expiry, and
  when `stock.purge` cleans up delivered links after the retention period.
- **What the buyer sees** — `/d/<token>`: product name, instructions and a **Claim** button. Opening
  the page (or a chat app fetching a preview) consumes nothing. After Claim the browser gets a cookie
  for this link only; with it the buyer sees the passphrase, downloads the key and sees action results,
  at most *view limit* times until the link expires. Anyone else opening the link sees only "already
  claimed".

  *Telegram account.* After Claim the link stays **claimed** and the account stays **reserved** until
  it is actually handed over. With the cookie, `/d/<token>` shows the phone number and the 2FA
  password (if any) with a status box, and does **not** count views (the page is refreshed while the
  buyer logs in). The buyer has two ways to receive the account:
  1. **Get code** (code relay) — press *Get code* first, then log in with the number on their own
     device. The hub's session (job `tg_handoff`, `telegram` queue) watches the account's service
     messages, shows the login code on the page and waits until a new device appears in the account.
     Statuses: *waiting* → *listening* → *code shown* → *delivered*, or *timeout*. The order matters:
     a code sent before *Get code* was pressed is ignored, so the buyer then asks Telegram for a new
     code. Success: the hub's session logs out, the stored session is deleted and link and item become
     *delivered*. **Timeout** (no login within `telegram.handoff_timeout_min`, default 10 minutes):
     nothing is deleted, the hub's session stays valid and the item stays reserved, so the buyer can
     press *Get code* again (each attempt is a new job; a double click does not start a second one).
     The code lives only in Redis while the relay runs.
  2. **Download session file** — a Telethon session JSON (phone, session, username, user id). All other
     sessions of the account are signed out first; the hub's own app credentials (`api_id`,
     `api_hash`) are not included — the buyer uses their own. Only while the link is claimed and no
     relay is running; afterwards the link is delivered and the stored session is deleted.

  Both work without JavaScript (plain forms and a *Refresh* link). `GET /d/<token>/status` returns
  `{"status", "code", "delivered"}` for the page's own polling. The session string is never on the
  page. Buyer-page rate limits apply to the polling too (`DELIVERY_TOKEN_MAX_REQUESTS` per link per 5
  minutes).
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
    the code arrives as an SMS on the order. The form is prefilled with `fivesim.default_country` and
    `fivesim.default_operator` from Settings.
  The session is stored encrypted in the stock item and never appears in a log or an API response.
  Codes and 2FA passwords live only in Redis for the length of the login.

  *Backup session files.* A successful manual login, generator run or import of a **pasted** session
  string also writes one **encrypted** backup file into `SESSIONS_DIR` (an imported file already is the
  backup, so none is written for it). The setting `sessions.backup_files` (default on) turns these
  automatic backups off; **Write backup file** on a stock item still works. The folder is created on
  demand (mode 0700); each file is mode 0600 and named
  `tg-<last 4 digits>-<UTC time>-<random>.json`. Its content is `{"v": 1, "enc": "<Fernet(JSON)>"}`;
  the phone, the session and the save time are inside the encrypted blob, so the file is useless
  without `APP_ENCRYPTION_KEY`. The file name (never a path) is recorded in the stock item's
  `meta.session_file`, which is what links the account row to the file. Writing the file is best
  effort: on a read-only mount or a full disk the account is still saved and a warning (without the
  session) goes to the log. The import path reads both formats — the encrypted one and the old
  plaintext `{"phone": ..., "session": ..., "saved_at": ...}` an operator may drop into the folder.
- **Endpoints** (integrations) — the four providers the hub really supports: `telegram_bot` (your
  own bot, Bot API token from @BotFather), `generic_rest` (signed HMAC-SHA256 webhook: base URL +
  signing secret), `fivesim` (API key for the Telegram account generator) and `coingecko` (the
  public XMR/USD rate, **no key**). The catalogue lives in `app/services/providers.py`; each entry
  has an icon, a one-line purpose, numbered "where to get the data" steps, a configuration example
  and a connection test, all shown on the connect form. Endpoints that the catalogue fixes
  (`base_url`, `auth_type`, `health_path` for Telegram, 5SIM and CoinGecko) are written by the
  server, not taken from the form, so a credential cannot be sent to a mistyped host. Secrets are
  encrypted, write-only and shown only as `••••1234`.
  **At most 3 configurations per provider.** The cap is checked server-side in the one save path
  both the panel form and `POST /api/v1/integrations` use, so a fourth is refused with 409
  (`provider_limit`) whichever way it is attempted; the provider card also shows `n of 3` and offers
  no Add button at the limit. Rows that already exceed the cap are **never removed automatically**:
  they keep working and stay editable, the settings page shows a warning, and
  `flask integrations report-limits` lists them (id, name, status, creation date) so the owner can
  decide what to retire. Only creating more is blocked.
  The 5SIM key now has two sources: an **active** `fivesim` endpoint takes precedence, and
  `FIVESIM_API_KEY` remains the fallback, so existing installations keep working unchanged.
- **Projects** (`/projects`) — the scope an endpoint belongs to: name, slug, status, description. A
  fresh install and every upgraded one get one project, `5sim-api` (migration 0008, which also binds
  endpoints that had no project). Deleting a project that still holds endpoints is refused with 409
  (`project_in_use`). One hub can serve several shops this way. **Test connection** checks the endpoint. **Send test message** (`integrations.test`;
  `POST /integrations/<id>/send-test`, API `POST /api/v1/integrations/<id>/send-test` → 202 with the
  job) really sends something, as job `integration.send_test` (one attempt): a Telegram bot sends
  "Delivery Hub: test message <UTC time>" to `chat_id` (form/JSON field, or the bot's
  `attributes.default_chat_id`; neither → 422 `chat_id` required); a generic REST endpoint receives a
  signed webhook `{"event": "test.ping", ...}` at base URL + optional `path`, signed like product
  actions. The job result is `{ok, status_code, message}` (never the token or the URL); it is audited
  as `integration.test_sent` with `ok` only. Other providers → 409.
  Addresses in link-local / metadata ranges are refused.
- **Integration settings** (`/settings/integrations`) — the place integrations are configured from,
  in six sections: *API providers* (a card per catalogued provider: purpose, `n of 3`, and the
  connect flow — pick a provider, read what it is for and where to get the data, paste it, save,
  then test),
  *Connections* (every endpoint with its status, secret hint and last test), *Actions* (every product
  action with its product and endpoint), *Tools* (test connection, rotate secret, Telegram accounts),
  *Configuration* (which environment settings are set — credential values and
  server paths are reported as yes/no only) and *Diagnostics* (the last `integration.test` and
  `integration.send_test` jobs). Endpoints, actions and projects keep their own routes and are still
  edited there; this page is the entry point, not a second copy of them. Integrations sit under
  **Settings** in the menu (Settings · Integrations · Projects · Users · Activity), not as a
  top-level tab. An endpoint's own page lists what depends on it ("Used in": product actions and
  notification channels) before you edit or delete it. Needs `integrations.write` (operator or
  admin).
- **Notifications** (`/notifications`) — the feed of things the hub noticed, and the bell in the top
  bar (count of open items, the ten newest in a dropdown). Two layers on purpose: the **feed** always
  gets the event, so it can be acknowledged (*seen, I am on it*) or resolved (*over*); a **channel**
  gets a message only when the event is at least as severe as that channel's *Send from severity*,
  which defaults to `warning`. So routine `info` events stay in the panel instead of waking anyone
  up. Neither action is reversible: a new occurrence of the same source opens a fresh notification.
  Reading needs `view`; acknowledge and resolve need `alerts.manage` (operator or admin).
  What raises one (`app/services/notify.py`):

  | Event | Severity | Raised by | Clears itself |
  |---|---|---|---|
  | A delivery was claimed and handed over | `info` | `delivery.claim` | — |
  | A product ran out of available items | `warning` | the link that took the last one | yes, when stock is added |
  | A background job used up its attempts | `warning` | `jobs.core` | — |
  | A post-delivery action failed for good | `critical` | the same hook, by job type | — |
  | A connection test failed | `warning` | `integration.test` | yes, when a test passes |

  One notification exists per source at a time, so a flapping connection or an empty product cannot
  bury the feed. Failures of `alert.notify` and `channel.test` deliberately raise **nothing** — an
  alert about a broken notification path would try to send itself through that same path.
- **Notification settings** (`/settings/notifications`, needs `channels.write`, admin) — the channels
  and the step-by-step for wiring one: add a Telegram bot connection, add the bot to your channel as
  an **administrator** with permission to post, then create a channel with `@your_channel` (or the
  numeric chat id such as `-1001234567890`) as the target. **Send a test notification** queues
  `channel.test`, which sends one real message so you can watch it arrive; the job result says only
  whether it worked, never the token. An e-mail channel uses the server's mail settings and cannot
  hold a connection; a Telegram channel without a bot connection is refused on the form (422).
  Notification text is built from metadata only — a product name, a link id, a job type, a redacted
  job error. A delivery token, a stock payload or a bot token never reaches it, and
  `tests/test_notifications.py` enforces that.
- **Shop (Client Hub)** — what the public `shop` process shows. Per product (product form, section
  *Price and shop*): **Show in the shop** (off by default; inactive products never show), **XMRBazaar
  offer link** (https only; without it the card shows *Ask about availability* linking to the contact
  page, and the product page in the panel flags "No offer link") and **Shop description** (public;
  not the post-purchase buyer instructions). The catalogue shows the name, description, USD price
  with the dated XMR equivalent, and only *Available* / *Temporarily out of stock* — never stock
  counts. Products without stock (*Actions only*) are always available; *PGP bundle* and *Telegram
  account* products are available while they have stock. **Settings → Shop** holds the
  shop name, introduction, contact channels (one per line `Label | address`; `https://`, `mailto:`,
  `xmpp:` and Telegram `@handle` become links, anything else is plain text) and the owner's **public**
  PGP key: the contact page shows it with its fingerprint (v4/v6 keys) and serves it at `/pgp.asc`.
  A private key block, or a secret subkey hidden after the public key, is refused when saving (and
  never shown back in the form). There are no accounts, carts or payments in the shop:
  orders and escrow happen on XMRBazaar, and the hub never calls XMRBazaar.
- **First-run checklist (onboarding)** — after the first admin exists, a new install asks for three
  steps before normal use. While it is pending, every panel page opened by a user with
  `settings.manage` (admins) leads to `/onboarding/`; sign-in, `/setup`, `/api/v1`, static files,
  health checks and the language switch are never redirected, and operators/viewers only get the
  `onboarding_pending` flag for a banner. Steps: **Shop identity** (shop name, introduction, contact
  channels, public PGP key, default currency — the same settings as *Settings → Shop*),
  **Site** (pick a starter template — *Landing page*, *Shop only* or *Minimal* — which creates draft
  pages only when no page exists yet, optionally publishing them at once), **Infrastructure** (the
  read-only environment checks of the setup wizard plus three required confirmations: WAF baseline
  published in the WAF panel, panel owner accounts created, backups configured and a restore tested;
  nothing here changes the WAF or the host). **Finish setup** works once all three are done. The state
  is the setting `platform.onboarding` (`{"shop", "site", "infra", "completed_at"}`, ISO times);
  `GET /api/v1/onboarding` returns it with `pending`. Audit: `onboarding.step_completed`,
  `onboarding.completed`. Existing installs are not affected: migration `0012` marks onboarding
  completed when the database already had users. A platform reset empties the settings, so the
  checklist appears again afterwards.
- **Site pages (site builder)** — the public site of the shop process, composed from typed blocks
  (ADR-019). **Site pages** (`/site/pages/`) lists pages: title, address (`slug`, used as
  `/p/<slug>`; lowercase letters, digits and hyphens, not `shop`, `contact`, `d`, `static`, `api`,
  `admin`, `setup`, `auth`, `lang`, `healthz`, `readyz`, `pgp.asc`), kind, **Home page** (at most one:
  marking another page as home moves the flag), **Show in navigation** with its order, SEO title (70)
  and description (160). **Edit blocks** opens the editor: blocks `hero`, `text`, `features`,
  `products` (live catalogue, up to 48), `cta`, `faq`, `steps`, `contact` (the contact channels and
  the PGP key link from *Settings → Shop*) and `divider`; at most 40 blocks and 64 KiB per page. All
  text is plain text (a blank line starts a new paragraph); links are `https://…` or a path starting
  with one `/`; icons are Bootstrap Icons names such as `shield-lock`. There is no HTML, CSS or script
  from the owner. Edits go to the **draft**; **Preview** opens the draft in a new tab inside the
  panel; **Publish the draft** (admin) copies it to the public version and **Unpublish** removes the
  page from the site. A form or API call that carries the page's `updated_at` is refused when someone
  else changed the page meanwhile (reload and repeat). **Site theme** (`/site/theme`) sets the preset
  (`obsidian` default, `light`, `ocean`, `forest`, `sunset`), the brand name (60, empty = shop name)
  and the footer text (500); saving is admin only because it is live at once. On the shop: `/` shows
  the published home page, or the catalogue while there is none (as before); `/shop` is always the
  catalogue; `/p/<slug>` shows another published page (404 otherwise). Published pages and `/shop` are
  indexable (`Cache-Control: public, max-age=60`, no `noindex`); `/contact`, `/d/*`, errors and the
  catalogue on `/` keep `noindex`. API (`site.manage`; publishing `site.publish`; CSRF header
  `X-CSRFToken`): `GET /api/v1/site/pages`, `GET /api/v1/site/pages/<id>` (with the draft and
  published blocks), `PUT /api/v1/site/pages/<id>/blocks` (`{"blocks": [...], "updated_at"?}` → 200
  `{"blocks", "updated_at"}`, 400 `{"error": "validation", "fields": {"<index>.<field>": "<i18n key>"}}`,
  409 when stale), `POST /api/v1/site/pages/<id>/publish` and `/unpublish`, `GET /api/v1/site/block-types`.
  Audit: `site_page.created/updated/deleted`, `site_page.blocks_saved`, `site_page.published`,
  `site_page.unpublished`, `settings.updated` (theme).
- **Jobs** — every background task with status, attempts, parameters, result and a redacted error.
  Failed jobs retry with backoff up to the job's limit. Configuration errors fail at once.
  The list says in one sentence what each job did ("Post-delivery action: Konto PL · link #412";
  phone numbers only as the last four digits) and filters by status and kind (*Sales*, *Telegram*,
  *Integrations*, *System*). System jobs (`maintenance.prune`, `links.expire`, `stock.purge`,
  `price.refresh`) are hidden unless **Show system jobs** is ticked or the *System* kind is picked;
  the JSON API `GET /api/v1/jobs` still lists everything. *Start a job* sits under **Advanced**.
  A job page shows a summary built from the result (`app/services/job_summary.py`, one formatter
  per job type; an unknown type lists its plain result fields), the error with a hint what to do
  for known causes (missing secret, blocked address, missing chat ID, deleted connection, Redis
  down, timeout …) and the raw parameters and result as JSON under **Technical data**.
- **Schedules** — run a manual job type every N minutes or once at a set time. System jobs (link
  expiry, secret purge, pruning, XMR rate refresh) run without a schedule.
- **Audit log** — append-only record of sign-ins, changes, link events (created, opened, claimed,
  delivered, viewed, key downloaded, revoked, expired), action results, stock reveals and exports
  (a database trigger blocks edits and deletes). Secrets are never recorded.
- **Settings & backups** — retention (including delivered secrets), configuration export (no secrets),
  backup files, and for Telegram accounts:

  | Key | Default | Effect |
  |---|---|---|
  | `sessions.backup_files` | on | write an encrypted backup session file for each new account |
  | `telegram.handoff_timeout_min` | 10 (3–15) | the buyer's window per *Get code* attempt (code wait + login) |
  | `fivesim.default_country` | empty | prefills the 5SIM generator form |
  | `fivesim.default_operator` | `any` | prefills the 5SIM generator form |
  | `public.support_contact` | empty | contact (e-mail, @handle) shown on the buyer's Telegram page |

  A settings form changes only the keys it posts; the others keep their stored values. A checkbox
  is posted as a hidden `0` followed by the box's `1`. **Platform status** shows yes/no for: sessions
  folder writable, `APP_ENCRYPTION_KEY` set, `FIVESIM_API_KEY` set, `TELEGRAM_API_ID` +
  `TELEGRAM_API_HASH` set, `PUBLIC_BASE_URL` set — never the values or paths.

- **Platform reset** (*Settings → Danger zone → Reset the platform…*, `/settings/reset`, permission
  `settings.manage`, ADR-013) — start from zero without reinstalling. The screen counts what would go;
  the reset needs **all four**: your password, a **fresh** code from the authenticator app (a code
  already used, e.g. for this sign-in, is refused), the installation name typed exactly (the database
  name, shown under the field) and the *I understand* box, then the confirmation dialog. Five attempts
  (any form post, counted before checking) lock the form for 15 minutes; every refused attempt is in
  the audit log as `platform.reset_denied` with the names of the failed fields only. It refuses to run
  (409) while a job is running or a buyer is in a Telegram handoff (link *claimed* or *handoff*).

  Order: the hub first runs `backup.create` (the same `pg_dump` as *Back up now*, synchronously in the
  web process). **If the backup fails, nothing is deleted** (audit `platform.reset_aborted`). Then, in one
  transaction, it locks the affected tables against writes (waiting at most 5 s for other requests),
  checks again that no job started and no handoff began during the backup and that no row was added or
  removed meanwhile (the backup would miss it); if any of that fails it stops with 409 and deletes
  nothing (`platform.reset_aborted` with the reason). Otherwise it deletes product actions, delivery
  links, stock (with the encrypted secrets), products, jobs, schedules, notification channels, alerts,
  API tokens, endpoints, stored secrets, projects other than the default `5sim-api`, every setting and
  every **other** user. Kept: your account (password and authenticator unchanged, *must change
  password* set, every session ended), roles, the default project and the **audit log** (append-only;
  deleted users' events keep their e-mail as the label; the reset is recorded as `platform.reset` with
  the backup file name and one count per table). Files on disk are not touched: backups in
  `hub_backups` and encrypted session files in `SESSIONS_DIR`. After the reset you are signed out; sign
  in with your password and authenticator code and choose a new password. To undo a reset, restore the
  backup it took (section 6). On a large database the backup can outlast your reverse proxy's read
  timeout: the browser then shows a proxy error while the reset still finishes on the server. Check the
  audit log (`platform.reset` or `platform.reset_aborted`) before trying again; if the web process died
  mid-backup, the `backup.create` job stays *running* and blocks the next attempt: cancel it on the Jobs
  page.

The Operations Hub modules are **gone** (December 2026, migration `0007`, owner-approved with a
backup): resources, runbooks, monitors, monitor checks, usage records and budgets — tables, screens,
jobs (`monitor.check`, `budget.evaluate`, `bot.sync`), permissions (`resources.write`,
`monitors.write`, `usage.write`, `budgets.write`, `runbooks.write`, `bots.write`) and their
translations. The *Telegram bots* page is gone too; bots are ordinary endpoints (integrations).
The `projects`, `alerts` and `notification_channels` tables **stay** (with `integrations.project_id`,
`alerts.manage` and `channels.write`): they are the foundation of the integration projects and of the
notification system. They have no screens for now, so a project is only visible as a choice in the
endpoint form, and alerts only as the counter in the top bar. Configuration export now covers
projects, endpoints, schedules and settings; configuration import still creates missing projects.

The authenticator label was renamed from "Operations Hub" to **"Delivery Hub"**. This only changes the
name of a *new* QR code: entries already enrolled in an authenticator app keep working (the issuer is
part of the label, not of the secret), so nobody has to re-enrol.

UI language: Polish or English (top bar, stored in a cookie). Theme: dark, light or system.

### XMR payments and the Telegram merchant bot (ADR-020, stagenet only)

Status (December 2026): **implemented for stagenet, not deployed, off by default**
(`PAYMENTS_ENABLED=false`). `Config.validate()` refuses `PAYMENTS_ENABLED=true` together with
`MONERO_NETWORK=mainnet`: mainnet needs the amount-level witness (plan task 4.4b), which does not exist yet.
Design: `docs/superpowers/specs/2026-12-12-xmr-payment-gateway-design.md` (rev 3, §21 overrides) and
`docs/superpowers/specs/xmr/01…07`; plan `docs/superpowers/plans/2026-12-13-xmr-payment-gateway.md`.

**How a sale works.** A buyer opens the merchant bot in a private chat (groups and channels are
ignored), picks a product from the catalogue (only active, priced, sellable products marked for the
bot; never `file` products) and confirms. The hub reserves one stock item, freezes the price in
piconero (rounded up, from an XMR rate no older than 15 min) and asks MoneroPay for a **new
subaddress** for that invoice. The bot shows the amount, the address and a QR code. A
`payments.check_invoice` job then follows the payment. After 10 confirmations, and only when an
**independent witness node** agrees, the order is delivered automatically: a one-time `/d/` link, as
for any other delivery. The server only holds a view-only wallet: it can receive and see payments,
but it can **never spend**. Refunds are always sent by hand.

**Never delivered on one node's word.** The primary node (a public `.onion` node reached over Tor) is
cross-checked by witness nodes run by other operators (`payments.witness_check`). With no fresh
agreeing witness the invoice stays *confirming* with the `witness_pending` flag. A witness conflict, a
double spend, a non-zero `unlock_time`, an address or amount mismatch, or a confirmation count that
goes backwards moves the invoice to **manual review**. A witness conflict also pauses intake for
every product until an admin resumes it. A witness conflict counts
even if the primary later reports the transaction at another height, and a later "agree" from the
same node does not erase it. On stagenet a witness proves that the block and txid exist, **not the
amount**: a malicious primary could fake a payment inside a real block (spike V-1). That is accepted
for stagenet coins only. Do not sell real goods for stagenet coins.

**Underpaid, overpaid, late.** Underpayment within the tolerance is accepted. Otherwise the invoice
becomes *partially paid* and, at expiry, *underpaid*. In the MVP only the full amount settles an
order. Overpayment is delivered and the surplus is booked as owed to the buyer. A payment that
arrives after expiry, but within the watch window, is recorded but neither settles the order nor
releases stock. Every amount goes through a double-entry ledger that the database itself keeps balanced and
append-only.

**Refund address.** When something is owed to the buyer, or money is held in *suspense* during
review, the order screen in the bot offers **Give a refund address**. The bot checks the address
(Monero base58, Keccak-256 checksum, the configured network, no integrated addresses, not one of our
invoice addresses), repeats it in full in the chat so the buyer can check it, and stores it
encrypted on the order. In Redis it is kept only encrypted, for 10 minutes. It is never written to
logs, jobs or the audit log, and it cannot be changed once a refund request exists. After 5 invalid
addresses within an hour the bot stops asking for one.

**Processes and isolation** (overlay `infra/compose.payments.yml`, profiles `payments-infra`,
`payments-app`, `payments-bot`; own node `own-node` later):

| Process | Command | Reaches |
|---|---|---|
| worker-payments | `flask jobs worker --queue payments` | MoneroPay, Tor (nodes), db, redis |
| bot | `flask bot run` with `HUB_ROLE=bot` (no HTTP routes) | Telegram API (`egress-bot`), db, redis |
| moneropay, monero-wallet-rpc (view-only), tor | images from `infra/payments/` | wallet ↔ Tor ↔ public nodes |

Only `worker-payments` can reach MoneroPay and Tor. The web, shop, general worker and bot cannot
(`scripts/check_payments_compose.py` asserts this). A job type pinned to the `payments` queue runs
only on a worker bound to that queue, and that worker refuses every other job type (`wrong_queue`).
The panel never calls MoneroPay. Its connection test is also a job on the `payments` queue.

**Configuration** (`app/config.py`): `PAYMENTS_ENABLED`, `MONERO_NETWORK` (`stagenet` default;
`testnet`; `mainnet` refused), `MONEROPAY_URL` (deployment-owned, cannot be edited in the panel),
`MONERO_NODES_FILE` (JSON, see `infra/payments/monero-nodes.example.json`: at least two witnesses from
independent operators, `.onion` or pinned TLS only), `MONERO_TOR_SOCKS`, `MONERO_SECRETS_DIR`
(`/run/secrets`), `MONERO_NODE_TIMEOUT_SEC`, `MONERO_NODE_MAX_BYTES`, `BOT_TELEGRAM_TOKEN` (bot
process). Role env files: `infra/payments/worker-payments.conf.example` and `bot.conf.example`.
`flask jobs worker --queue payments` refuses to start on an invalid nodes file.

```bash
bash scripts/compose-payments.sh --help                     # static check (default) or up per profile
.venv/bin/flask bot status                                  # progress of the bot runner, never the token
```

**Images and local inputs.** Build three local images before the first start:
`docker build -t local/xmr-tor:0.4.9.18 infra/payments/tor`,
`docker build -t local/xmr-wallet-rpc:v0.18.5.5 infra/payments/wallet` and
`docker build -t local/xmr-moneropay:v2.8.1 infra/payments/moneropay` (upstream binary pinned by
digest; `curl` is added for the healthcheck, because the upstream image has no shell). The
interpolation file, nodes file and secrets live outside the repository; the list is in
`infra/payments/stagenet.compose.example`. The services join the `platform` project with
`compose-payments.sh --local ... --profile payments-infra|payments-app|payments-bot up`; plain
`docker compose up -d` in the root does not manage them. `worker-payments` and `bot` need
`APP_ENCRYPTION_KEY`, because their own `FLASK_SECRET_KEY` cannot open secrets the hub stored under
its derived key: set it in `.env`, recreate the hub and run `flask security rotate-encryption` once.

**Roles.**

| Permission | viewer | operator | admin | step-up code |
|---|:-:|:-:|:-:|:-:|
| `payments.view`: orders, invoices, history (no addresses, no tokens) | ✓ | ✓ | ✓ | |
| `payments.manage`, `refunds.request`, `bot.manage` | | ✓ | ✓ | |
| `payments.settle`, `refunds.approve`, `payments.configure` | | | ✓ | ✓ |

**Step-up code.** A step-up action asks for a **fresh** authenticator code, used for that one action
only. The code from sign-in is not accepted, and neither is a code already used for an earlier action.
At most 5 step-up attempts per account in 15 minutes (successful ones count too). A failed code
changes nothing and is audited without the code.

**Panel: Payments** (`/payments/`, navigation entry *Payments*). Orders with status, amounts,
held funds and the event history (the ledger and per-transaction views of plan task 8.1 are not
built yet). Addresses, `/d/` tokens and TOTP codes never appear on these
pages. Filter `?review=1` lists the manual-review queue. *Settings* (`/payments/settings`) and
*Provider* (`/payments/provider`, MoneroPay address read-only) are visible to every role. Forms appear
only for roles that may use them, and every action is a POST with CSRF, same-origin check and audit.

| Action | Path (POST) | Permission | Step-up |
|---|---|---|---|
| cancel an invoice that has no payment (job on the `payments` queue) | `/payments/invoices/<id>/cancel` | `payments.manage` | |
| retry delivery of a paid order | `/payments/orders/<id>/fulfill` | `payments.manage` | |
| issue the delivery link again (shown **once**, `no-store`; never in jobs or audit) | `/payments/orders/<id>/reissue` | `payments.manage` | |
| test the MoneroPay connection (job `payments.provider_test`) | `/payments/provider/test` | `payments.manage` | |
| bot settings: enabled, sales enabled, welcome and contact texts | `/payments/settings/bot` | `bot.manage` | |
| settle a reviewed invoice manually, full amount only (job `payments.settle_manually`) | `/payments/invoices/<id>/settle` | `payments.settle` | ✓ |
| reject a review: the money becomes owed to the buyer, the order is cancelled and its item released | `/payments/invoices/<id>/reject` | `payments.settle` | ✓ |
| payment policy | `/payments/settings/policy` | `payments.configure` | ✓ |
| confirm a held XMR rate or enter one by hand | `/payments/settings/rate` | `payments.configure` | ✓ |
| resume intake after a fork or a witness conflict | `/payments/settings/resume` | `payments.configure` | ✓ |
| which Telegram integration the bot uses | `/payments/settings/bot-integration` | `payments.configure` | ✓ |

The server checks a step-up form fully **before** it uses the code, so a typo or an action that is not
possible (for example a short amount: `second_person_required`, refused in the MVP) does not burn it.
Manual settlement re-reads the invoice from MoneroPay on the payments worker and refuses on any
anomaly. Only the reason *witness unavailable* lets an admin count confirmed transfers that no
witness has vouched for (the documented emergency exit). **Resume intake** does not reopen sales at
once: the node probe reopens intake after its usual run of healthy checks.

**Not done yet / owner gates.** Stagenet run with real Tor traffic and faucet coins (gate G-NET2), the
amount-level witness and mainnet (4.4b, G-MAIN), web checkout `/checkout` and `/o/` (phase 7,
needs the `v2test` stack, G-V2TEST), refunds with two admins (phase 11, G-2ADM), XMRBazaar (phase 10).

### API tokens (shop integration)

A shop or bot can create a delivery link by itself after a payment, without a panel login. An
**admin** creates a token in **Settings → API tokens** (`/settings/api-tokens`): a name and,
optionally, an integration as a label (it only tells you which shop uses the token; it does not
limit what the token can do). The token (`dhk_…`) is shown **once**, on the
page right after creation; the hub stores only its SHA-256 hash and a masked hint (`••••` + last 4
characters), so a lost token cannot be shown again — create a new one and delete the old. The list
can disable, re-enable and delete tokens. Every token has the scope `links.create` only: it cannot
read stock, links or anything else.

```bash
curl -X POST https://host/api/v1/external/links \
  -H "Authorization: Bearer dhk_…" -H "Content-Type: application/json" \
  -d '{"product_id": 1, "note": "order 123"}'
```

The body is the same as for `POST /api/v1/links`: `product_id` (required), optional `ttl_h`,
`max_views` and `note`. For a `file` product, also pass `recipient_public_key` with the buyer's
ASCII-armored PGP public key; the hub creates a random passphrase, encrypts the selected source file
with it, then wraps that ciphertext to the buyer's key before saving the link. After claiming the link,
the buyer receives the ciphertext and passphrase. The API does not process payments: call it only after
the external payment is confirmed.
Answer **201**:

```json
{"id": 42, "product_id": 1, "status": "active", "expires_at": "2026-12-09T12:00:00+00:00",
 "max_views": 3, "url": "https://shop.example.com/d/<token>"}
```

Send `url` to the buyer.

**Retries.** Send a header `Idempotency-Key: <your order id>` (1–100 characters `A-Z a-z 0-9 . _ : -`).
A repeated request with the same key, token and body within 24 hours returns the link created the first
time (**200**, header `Idempotent-Replayed: true`, audited as `link.revealed`) instead of a second
link; a different body (including a different file recipient key) conflicts with **409**
`idempotency_conflict`; **409** `idempotency_in_progress` while the first matching request is still running,
`idempotency_link_gone` if that link was deleted, **400** `invalid_idempotency_key`. Without the
header every request creates a new link and takes a new item from a `pool` product. Errors use the usual `{"error": {"code", "message"}}` shape:
**401** `invalid_token` (missing, malformed, unknown or disabled token — always the same answer, with
`WWW-Authenticate: Bearer`), **403** `insufficient_scope`, **422** `validation_error` (e.g. unknown
product), **409** `out_of_stock` / `product_inactive` (no link is created), **429** `rate_limited`,
**503** `limiter_unavailable` (Redis down: the endpoint fails closed).

Limits per window (`API_TOKEN_WINDOW_SEC`, default 300 s): `API_TOKEN_IP_MAX_FAILURES` (default 20
failed token checks per client IP; requests with a valid token are not counted, so garbage traffic
cannot lock out the shop) and `API_TOKEN_MAX_REQUESTS` (default 60 per token). The audit log gets
`api_token.created` / `.enabled` / `.disabled` / `.deleted` from the panel and, per call,
`link.created` with the actor `api_token:<id>` — never the token. The token's *last used* time is
saved in the same transaction as the link.

It is a separate path from the panel's `POST /api/v1/links` on purpose: that one is authenticated by
the session cookie and protected by CSRF and a same-origin check, which the machine endpoint cannot
use. Keeping them apart leaves the cookie API fully protected, and lets the reverse proxy expose
exactly `/api/v1/external/` — do that **only** if a shop outside the VPN needs it, e.g. in the Caddy
example of section 3 add `/api/v1/external/*` to the `@public` paths. Everything else under `/api/`
should stay private.

## 6. Backups and restore

```bash
bash scripts/backup.sh            # backups/hub_<UTC time>.dump (pg_dump custom format, mode 600), keeps 14
bash scripts/restore_test.sh      # restores the newest dump into a scratch DB, counts rows, drops it
```

The **Back up now** button runs the same `pg_dump` inside the worker and writes to the `hub_backups`
volume. Copy backups off the server. They contain encrypted secrets, encrypted link addresses and
personal data (e-mails, IPs in the audit log). Keep `APP_ENCRYPTION_KEY` **out** of the backups and
off the server's disk: without it a dump decrypts to nothing. A real restore into the live database is
a destructive operation: stop the app, take a fresh backup first, then `pg_restore --clean`.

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
| "The form expired" | CSRF token missing/old: reload the page |
| Creating a link says "out of stock" | the product is a pool bundle with no *available* item: add or enable stock; reserved items return when their links expire or are revoked |
| Lost the address of a link | admin only: the link's page re-shows it (audited). No button means the token is not stored (created before `0006`, or revoked / expired / purged) — create a new link |
| Buyer sees "already claimed" | the link was claimed from another browser, the view limit is used up, or cookies are blocked; check the link's history, then reveal the item (admin) or create a new link |
| Buyer pages answer 429 / 503 | rate limit hit (wait 5 minutes) / Redis unreachable |
| Action failed | `/jobs/<id>` and the link's audit entries; the delivery itself stands |
| Manual Telegram login asks for nothing | the progress page needs the worker on the `telegram` queue and Redis; check `/jobs/<id>` |
| "Only files inside the server's sessions folder" | put the file in `SESSIONS_DIR` (no symlinks out of it) and use its file name |
| Backup files are not written | **Settings → Platform status**: sessions folder writable? In Docker run `bash scripts/prepare_sessions_dir.sh`; check `sessions.backup_files`; the log has a warning per failed file |
| Buyer of a Telegram account sees *timeout* | they logged in before pressing *Get code*, or took longer than `telegram.handoff_timeout_min`: *Get code* again (the account is kept) |
| Telegram buyer page never shows a code | the worker on the `telegram` queue must run; check the link's `tg_handoff` job in `/jobs` |
| Product delete says "confirmation required" / "only an administrator" | the product still has links or stock: sign in as admin and type the exact product name; a *claimed* link blocks it until the handover ends |
| 403 on a POST from a script | send `X-CSRFToken` and an `Origin`/`Referer` of the same host |
| Adding an endpoint answers 409 `provider_limit` | that provider already has 3 configurations: `flask integrations report-limits` lists them; retire or archive one, nothing is removed for you |
| Deleting a project answers 409 `project_in_use` | move its endpoints to another project first |
| The 5SIM generator uses the wrong key | an **active** `fivesim` endpoint wins over `FIVESIM_API_KEY`; pause or delete it to fall back to the variable |
| A notification never reaches Telegram | the channel's *Send from severity* may be above the event's severity; `info` never leaves the panel. Then check the bot is an administrator of the channel and press **Send a test notification** |
| The bell shows a count but the feed looks empty | the count is open items only, the feed defaults to every status: clear the status filter |

Logs are JSON on stdout (`LOG_FORMAT=text` for development). Tokens, `key=value` secrets and bearer
values are redacted; the gunicorn access log shows delivery links as `/d/<redacted>`.

## 9. History

Until December 2026 this repository was a 5SIM/Telethon account generator: it bought numbers, logged in
to Telegram accounts, stored StringSessions and 2FA data, and sold access through links. That code, the
`tgacc` and `panel_auth` tables, and the session files were removed. Migration `0002` kept only metadata
(masked phone, country, dates) as archived `telegram_account` rows in `resources`; migration `0007`
deleted that table with the rest of the Operations Hub, so the archive now lives only in the backup
taken before the migration. The old database dump
(`appdb_dump_*.sql`) is not part of the hub. The owner decides whether to keep it offline or delete it.
Telegram sessions created by the old tool remain valid on Telegram's side until they are terminated
from the account's own Telegram app (Settings → Devices).

Plan v2 (December 2026) turned the hub into the Delivery Hub (ADR-009). Telegram accounts
(the 5SIM generator, manual login, session import and the login-code hand-off, plan stage D) are now
**in scope** per ADR-011, which supersedes the earlier deferral: the owner authorised selling Telegram
accounts, with sessions kept only in `payload_enc` (and an optional Fernet-encrypted backup file in
`SESSIONS_DIR`), codes relayed only through the authenticated panel, and 2FA never shown in the clear.
Migration `0002`'s archived `telegram_account` rows were legacy metadata, never stock, and went away
with migration `0007`.

Stage 1 of the December 2026 production plan removed the rest of the Operations Hub (see section 5 and
`.docs/architecture/ADR.md`).
