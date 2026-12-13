# Architecture Decision Records — Delivery Hub (formerly Operations Hub)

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

**Extension 2026-12-13 — file products.** Add product kind `file` with stock and a 5 MiB upload cap.
After the external payment is confirmed, the panel or an authorized API client creates the delivery link
with the buyer's PGP public key. The Hub encrypts each file twice: first with a random per-link PGP
passphrase, then to that recipient. It releases the `.asc` file and passphrase through the existing
claim-cookie flow; the buyer decrypts with the matching private key and then the passphrase. The raw
recipient key is used only for encryption, and stock, per-link ciphertext and passphrase remain
Fernet-encrypted at rest. This adds no payment integration.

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

## ADR-012: Client Hub — one image, two processes (`HUB_ROLE`) (2026-12-07)

**Status:** Accepted (production plan stage 7).

**Context.** Buyers need a public catalogue, a contact page and the owner's public PGP key. The panel
(login, `/api/v1`, settings, stock) must stay behind the VPN or an allowlist. Orders and escrow are
handled on XMRBazaar (`.docs/xmrbazaar-integration-assessment.md` §3); the hub never calls it.

**Decision.**
- The same image and code run as a second process with `HUB_ROLE=shop` (compose service `shop`,
  `127.0.0.1:${SHOP_PORT:-5001}`). `register_all` then registers **only** `health`, `public` (`/d/*`)
  and `shop`; the panel blueprints, `/api/v1`, login and `/setup` do not exist in that process, so
  they cannot be reached through the public hostname even if the proxy is misconfigured.
  `Config.validate()` refuses any other role value.
- The shop process uses its own session cookie (`hub_shop_session`), has no `hub_backups` or session
  volumes, trusts one proxy hop (`SHOP_TRUSTED_PROXIES`, default 1, its port bound to 127.0.0.1) and
  answers errors with `shop/error.html` (no panel navigation). It shares `.env` with the panel because
  `/d/*` needs `APP_ENCRYPTION_KEY`; a least-privilege database role for it is a possible follow-up.
- Read-only by design: products the owner marks `shop_visible` (and active) are listed with an
  *available* flag only (never a count), the USD price with ≈XMR, and a link to the product's
  XMRBazaar offer. All three product kinds can be listed: the stage 7 security review flagged public
  listing of `telegram_account` products; the owner kept them listable (2026-12-07, ADR-011 risk
  accepted). `offer_url` must be an absolute
  `https://` URL without credentials; contact lines
  become links only for https/http/mailto/xmpp or a Telegram `@handle`. The PGP key setting accepts
  one armoured **public** key (a secret-key or secret-subkey packet anywhere in the block is refused)
  and shows its v4/v6 fingerprint.
- Both roles import the job handlers: a claim on `/d/*` enqueues `delivery.action` from the shop
  process too.
- Shop pages are rate-limited per client IP (`SHOP_IP_MAX_REQUESTS` per 5 minutes, fail-closed like
  the other limits) and send `X-Robots-Tag: noindex` and `Cache-Control: no-cache`.

**Alternatives rejected.** A separate code base or a static site generator (two deploys, drift in
prices and availability); exposing the panel process with path-based proxy rules (one proxy mistake
exposes `/login` and `/api/v1`).

**Schema.** Migration `0011_client_hub` adds `products.shop_visible`, `offer_url`, `shop_description`
(plan text said `0008`; numbers 0008–0010 were already used).

## ADR-013: Platform reset — backup first, one transaction, one account left (2026-12-07)

**Status:** Accepted (production plan stage 8, decision R2).

**Decision.** `/settings/reset` (`settings.manage`) wipes the hub's data so the owner can start from
zero without reinstalling.
- Proof required, all at once: the account password, a fresh TOTP code (replay-protected: the step
  is consumed only when every other check passed), the installation name typed exactly (the database
  name) and an explicit checkbox, plus the confirmation dialog. Five attempts per user (counted before
  checking, so parallel posts cannot exceed it) lock the form for 15 minutes (fail-closed when Redis is
  down); refused attempts are audited as `platform.reset_denied` (field names only).
- Refused (409) while a job is `running` or a delivery link is `claimed`/`handoff`.
- `backup.create` runs first, synchronously in the request; if it does not succeed nothing is deleted
  (`platform.reset_aborted` in the audit log).
- The reset transaction then takes `LOCK TABLE … IN EXCLUSIVE MODE` on every affected table
  (`lock_timeout` 5 s), checks the busy conditions again and compares the row counts with those taken
  before the backup (jobs excluded): a job or handoff that started during `pg_dump`, or rows the backup
  does not contain, abort with 409 and nothing deleted.
- One transaction deletes product actions, links, stock, products, jobs, schedules, channels, alerts,
  API tokens, integrations, `secret_refs`, non-default projects, every `app_settings` row and every
  other user. The acting user keeps their password **and authenticator** (removing it would let anyone
  who knows the password enrol their own first — security review of stage 8), must change the password
  and every session ends (`session_version + 1`). `platform.last_reset` records when, by whom
  and which backup.
- Kept on purpose: `audit_events` (append-only trigger; the reset is recorded as `platform.reset`
  with one flat count per table — `api_tokens` and `secret_refs` are recorded as `api_access` and
  `stored_credentials` because the audit scrubber drops secret-looking keys; deleted users' events keep
  `actor_label`), `roles`, the default project and files on disk (backups, encrypted session files).

**Deviation from the plan.** No `setup.required` flag: forcing a new password on the remaining account
gives the same "first run" without a second wizard path.

**Accepted risk.** The backup runs inside the web request. gunicorn's gthread workers (`threads = 2`)
keep heartbeating from their main loop, so the 60 s `timeout` does not cut the request: one web thread
is held for the whole `pg_dump`, and a reverse proxy with a shorter read timeout shows the owner an error
while the reset still completes (the audit log tells which). If the process dies mid-dump the backup
job stays `running` and blocks the next reset until the owner cancels it on the Jobs page. Follow-up
if this matters: run backup and reset as one worker job and poll it.

## ADR-014: Infrastructure v2 — several apps behind one gateway and one Lua WAF (2026-12-07)

**Status:** Proposed (design: `.docs/architecture/INFRA_V2.md`; not deployed).

**Decision.** One OpenResty `waf-gateway` serves every public app. An app registry (`waf/apps/apps.json`,
validated by `waf.apps`) maps hosts to upstreams, per-app mode, limits, deny paths and decoy profile.
Each app gets its own `app-<n>` and `data-<n>` networks with fixed subnets; data networks are
`internal`. WAF state (reputation, payload cache, config snapshots, events) lives in a separate
`waf-control` plane (`waf-redis`, `waf-db`, `event-sink`). Admin UIs are never routed by the public
gateway.

**Why.** One place to detect, score and log; one rule set and one event format for all apps; adding an
app is a registry entry plus two networks. Fixed subnets let real-IP trust be pinned to one address.

**Rejected.** A WAF per app (rules and events drift apart, N gateways to patch); Kubernetes (single
host, more moving parts than the project needs); path-based multi-app routing on one host name.

**Consequences.** The gateway is a single point of failure on a single host (accepted; HA needs a new
ADR). Unknown hosts get a decoy, never an upstream.

## ADR-015: Deception instead of blocking (2026-12-07)

**Status:** Proposed. Replaces the non-goal "honeypots only score and log" in `waf-architecture.md`
once implemented; until then the engine behaves as today.

**Decision.** A new per-app mode `deceive`: when the score recommends challenge or block, or the client's
reputation is `confirmed`, the gateway answers with a decoy from `waf.deception` and the request never
reaches the app. Decoys are static, seeded per (app, path, client, day) so repeated probes see stable
answers, contain no real data, no scripts, no redirects and no harmful or resource-exhausting content,
and look like the app's own pages. Tarpit delays are bounded (0–3 s) and capped per worker. Canary
values in decoys are obviously fake and only used to recognise the same client later. `monitor` stays
the default; apps move to `deceive` one at a time after a shadow soak (`would` field in events).
Experimental rules never change the action and never raise reputation. Transactional paths listed
in an app's `never_deceive` (e.g. the Delivery Hub's `/d/` claim) get an honest 429/503 instead of a
decoy, and `confirmed` needs canary reuse or two independent signal classes (a cross-site embed of a
honeypot URL must not poison a visitor's reputation).

**Why.** The owner asked not to block attackers. A decoy hides what was detected, makes scanner and
sqlmap output useless, and keeps the payload away from the app just like a block would.

**Limits (accepted).** Deception only covers what is detected; a missed exploit still reaches the app.
Shared IPs (CGNAT) can catch real users in shadow mode — bounded by decay, TTL and a one-click clear.
No counter-attack of any kind: answering the request is the only traffic to the client.

## ADR-016: Cloudflare in front through a tunnel (2026-12-07)

**Status:** Proposed.

**Decision.** Public traffic arrives only through Cloudflare Tunnel (`cloudflared` in the `edge`
network); the origin publishes no HTTP port. The gateway trusts `CF-Connecting-IP` only from
cloudflared's fixed address (`set_real_ip_from 172.30.0.10/32`, `real_ip_recursive off`); a request
without the header, or where real-IP did not apply, is never scored, so clients cannot collapse onto
one address. The tunnel token is a Docker secret, and a second unknown connector raises an alert. Cloudflare handles volumetric DDoS,
managed rules and edge rate limits; the origin WAF handles detection, deception and per-app limits.
The Cloudflare API is used read-only by default; exporting confirmed IPs to a Cloudflare list is a
per-push owner action (MFA step-up, scoped token, audited), never automatic.

**Rejected.** Published 443 restricted to Cloudflare ranges as the default (kept as the fallback with
Authenticated Origin Pulls): more exposure and firewall upkeep. Automatic blocking at Cloudflare:
contradicts ADR-015 and reveals detection.

## ADR-017: Management plane only over WireGuard (2026-12-07)

**Status:** Proposed.

**Decision.** Kernel WireGuard on the host (`wg0`, `10.66.0.0/24`, UDP 51820 is the only inbound port).
`mgmt-gateway` publishes `10.66.0.1:443` and routes to `waf-panel`, `infra-admin`, Grafana and each
app's admin UI (each on its own `admin-<n>` network, never shared with the public gateway). SSH
listens on `10.66.0.1`. Clients use a split tunnel (`AllowedIPs 10.66.0.1/32`), generate their own
keys and get a per-peer PresharedKey. The infra admin panel reaches Docker only through a reviewed
`infra-status` sidecar, the sole client of `docker-socket-proxy`, which returns container state and
stats without `Env`, logs or files (the proxy's own flags would expose every secret); restarts go
through an allow-list that excludes the edge, data stores and the proxy, behind a flag that defaults
to off; pulls, deploys and rollbacks stay owner runbook steps. Panel names are `.internal`, served
with a name-constrained private CA whose key is kept offline. Panels use TOTP, RBAC, CSRF, CSP, an append-only audit log and MFA step-up for mode
changes, rule promotion, allowlists, anti-DDoS changes and Cloudflare actions.

**Why.** Admin surfaces never touch the internet; WireGuard is small, fast and has no listening TCP
service to probe. Host WireGuard avoids giving a container `NET_ADMIN`.

**Rejected.** Cloudflare Access for the panels (puts the management plane behind the same provider
as the public plane — kept as an option); a WireGuard container with `network_mode: host` (forbidden
by the Docker standard).

## ADR-018: The Lua WAF on the management plane (2026-12-12)

**Status:** Accepted by the owner (2026-12-12, chosen over a test-only hack); implemented and run in the
local `v2test` stack; not deployed.

**Context.** Until now `mgmt-gateway` was plain nginx: the admin UIs (`waf.internal`,
`infra.internal`, `hub-admin.internal`) were protected by WireGuard, the address allow list, mTLS and
the panel logins, but no WAF saw their traffic. INFRA_V2 already drew the management gateway as
"OpenResty, WAF in monitor". Two constraints shaped the design: `waf-gateway` must never reach the
admin networks (threat model C2), and both gateways read one signed config (`waf:config:current`)
whose apps the adapter checks against the nginx upstreams of the gateway reading it.

**Decision.**
- Registry field `plane` per app: `public` (default, absent) or `management`. `waf.apps.compile(reg,
  plane)` validates the whole registry (ids and hosts unique across planes) and keeps only that
  plane's apps; `waf.config.parse` / `from_image` pass the plane through. One snapshot serves both
  gateways; a management host is never matched by the public gateway (unknown host there: decoy, never
  proxied).
- `mgmt-gateway` runs the same image and Lua engine with `init({ plane = "management", mode =
  "monitor" })` in the `access`/`log` phases of the three admin servers, after mTLS and the allow list.
  On this plane the adapter (a) treats the TCP peer as the client (no Cloudflare in front, `CF-*`
  headers ignored), (b) does not check or use upstream names: each server block keeps its fixed,
  lazily resolved target (OpenResty 1.27.1 has no `resolve` in upstream blocks, and a missing panel
  must not stop the gateway), (c) never records payload excerpts (admin forms carry passwords, PGP
  private keys and sessions; `key_asc` is not in the credential-name list). Events stay schema 2.
- Redis: new ACL user `mgmtgw` (`GET` the config, `XADD waf:events`, `PING`; no `waf:payloads`) with its
  own secret `waf_redis_mgmtgw_password`, reached over a new internal network `waf-mgmt`
  (172.30.9.0/24, mgmt-gateway and waf-redis only), so the two gateways never share a network.
- The three management apps start in `monitor` with `limits` but no `body_kb` (hub imports up to
  10 MB; nginx' `client_max_body_size` bounds the body). The WAF panel shows `plane` and lets the owner
  set it; any `plane` change is classified weakening (owner + step-up), in both directions.
- `grafana.internal` stays uninspected: its server block does not call the WAF.
- No self-lockout (security review, 2026-12-12): the management plane must never hide the panel that
  publishes a fix. `waf.config.parse` rejects a snapshot that has no management app for the management
  gateway (`config_rejected plane_empty`, the current config stays), and on this plane a host that is
  not in the registry passes **uninspected** (`waf: mgmt_host_unregistered`, fail open) instead of the
  public plane's unknown-host decoy. nginx (server_name, client certificate, address allow-list) is what
  decides which hosts exist there. An image registry without management apps starts with an error-log
  line and inspects nothing on this plane until a snapshot with them is published.

**Consequences.** Attacks that reach an admin UI through a stolen device certificate become visible
in the WAF panel (app ids `waf-panel`, `infra-admin`, `hub-admin`) without blocking the owner. The
management gateway now depends on the WAF code path (fail-open as on the public plane: evaluation
errors proxy, Redis down sends events to the error log) and gets 192 MB instead of 128 MB.
`mgmt-gateway` -> `waf-redis` is a new allowed path. A compromised mgmt-gateway could write fake events
(as the public gateway can) but cannot read streams or write the config.

**Rejected.** Adding the admin apps to `waf-gateway` (would put the public gateway on the admin
networks and around mTLS); a separate config key per gateway (two publishers, two signatures to keep in
step); skipping apps whose upstream is unknown (silently drops a typo'd public app instead of rejecting
the snapshot).

**Migration.** The production `infra/gateway/apps.json` (not in git) predates `plane`: add the three
management apps from `waf/apps/apps.example.json` to it, import it into the WAF panel and publish once
both gateways run this version. Until then the management hosts pass uninspected (above), not blocked.

**Tests and rollback.** Lua: `test_apps`/`test_config` plane cases, `plane_empty`, and the
example-registry check (254/0); a throwaway OpenResty with `plane = "management"` and a public-only
registry proxied all three admin hosts (fail open), and with the full registry inspected them; panels:
plane validation, classification and form; `infra/test/run.sh` checks 3.4,
3.8, 6.6 and section 9 (SQLi through mTLS inspected per app and still proxied, stored event with no
payload ids, no management payload rows, management Host refused by the public gateway, no snapshot
rejected by mgmt-gateway). Rollback: restore the previous `infra/mgmt/nginx.conf` (plain servers)
and remove `waf-mgmt`/`mgmtgw`; apps with `plane` are ignored by a gateway that predates the field
only after removing them (older gateways reject the unknown field, so publish such a registry only
after both gateways run this version).

## ADR-019: One installer, a first-run onboarding and a block-based site builder (2026-12-12)

**Status:** Accepted by the owner (2026-12-12); in implementation. Contract:
[`PLATFORM_INSTALLER_AND_SITE_BUILDER.md`](PLATFORM_INSTALLER_AND_SITE_BUILDER.md).

**Context.** Bringing the platform up on a VPS meant following the owner runbook in `infra/README.md`
by hand (bootstrap, secrets, signing key, PKI, registry, phased `compose up`), and the hub had no
place to compose a business landing page: the shop showed a fixed catalogue with four text settings.

**Decision.**
- `install.sh` (repo root) orchestrates the existing pieces (`bootstrap-debian13.sh`, `setup_env.py`,
  `panels.waf_panel.keys`, `pki.sh`, `infra/compose.yml`) in resumable phases, asks in the terminal only
  for values it cannot generate, runs post-install checks and hands over to the browser. It does not
  run the reverting host steps (WireGuard, sshd, nftables) or publish the WAF config: those stay explicit
  owner steps and are printed as next steps.
- After the first admin, the hub panel requires an onboarding checklist (shop, site, infrastructure).
- Site pages are typed JSON blocks validated against an allow-list and rendered server-side by the shop
  process. No owner-supplied HTML, CSS or JS: CSP stays `'self'`, stored XSS has no input. The editor uses
  an isolated React root, bundled locally and styled with the vendored Bootstrap 5 design system. Existing
  jQuery remains outside the React-owned DOM; the Jinja form is a no-JavaScript fallback.
- New public paths `/shop` and `/p/<slug>` are added to the WAF `hub` app; builder and onboarding routes
  exist only in the panel role (management plane).

**Consequences.** One command plus the browser replaces most of the runbook; the PKI passphrases and
the Cloudflare token are still typed by the owner. Pages cannot embed images or custom scripts in v1.
Published pages are indexable and cached for 60 s, unlike the rest of the shop.

---

## ADR-020: Monero payments and a Telegram merchant bot (2026-12-13)

**Status:** Accepted (design rev 3); implementation in progress per
`docs/superpowers/plans/2026-12-13-xmr-payment-gateway.md`.

**Context.** The hub could deliver and price goods but not take payment: an operator or a script
called `create_link` after checking a payment by hand. The owner asked for automatic XMR payments,
sold through a Telegram merchant bot (and later the web shop), without running an own Monero node for
now. XMRBazaar publishes no API (changelog 2026-05-15: "not launched yet").
Design: `docs/superpowers/specs/2026-12-12-xmr-payment-gateway-design.md` (§21 overrides earlier
sections) and `docs/superpowers/specs/xmr/01…06`.

**Decision.**
- A `payments` module inside the monolith plus a third process role `HUB_ROLE=bot` (Telegram long
  polling, private chats only, no public endpoint). The bot never calls the payment provider.
- MoneroPay (SQLite) in front of `monero-wallet-rpc` with a **view-only** wallet: the server holds no
  spend key. Refunds are sent by hand from a separate wallet, approved by a second admin with step-up MFA.
- No own node yet: the wallet uses public `.onion` nodes over Tor with `--untrusted-daemon`. Every counted
  transaction is confirmed on an independent witness node of another operator before delivery; without a
  witness there is no automatic delivery. An own `monerod` later is a compose profile plus a node-file entry.
- Only jobs on the `payments` queue (`worker-payments`, no direct egress, Tor only) talk to MoneroPay and
  nodes. `web`, `shop`, `bot`, `worker` and `scheduler` are not on the payment networks.
- Amounts in piconero (`BIGINT`), rate and amount frozen on the invoice; 10 confirmations; append-only
  double-entry ledger with idempotency keys enforced by the database; the `jobs` table is the outbox for
  fulfilment, with a sweeper. Lock order: `orders` before `payment_invoices`.
- Rejected: block-explorer view-key APIs and XMR Checkout SaaS (the private view key would leave the
  server), BTCPay (duplicates the panel), aiogram (async inside a sync app).
- XMRBazaar stays a manual channel: a disabled connector and manually entered orders; no scraping.

**Consequences.** New tables (migration `0014`), a Tor client and three new containers on the payment
host, one new dependency (`PySocks`). Before the web checkout the WAF must mask `/o/<token>` and open
`/checkout/` and `/o/` in `waf/apps/apps.json`. The limiter fix (fixed window, commit `67bdccc`) was a
prerequisite found during design. Open item V-1 (does `wallet2` verify tx hashes itself?) decides whether
a second view-only wallet is required as the witness before mainnet.
