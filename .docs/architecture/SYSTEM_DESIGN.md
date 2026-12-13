# 5sim · Delivery Hub — system design

Status: Accepted (2026-12-06), replaces the "Operations & Integrations Hub" design. Decisions:
ADR-009 (Delivery Hub), ADR-010 (hardening) and ADR-011 (Telegram accounts) in `ADR.md`. Plan:
`5sim-api-plan-rozwoju-i-audyt.md` v2. The `telegram_account` product type, the 5SIM generator,
manual login, session import and the login-code hand-off (plan stage D) are **in scope** per
ADR-011, which supersedes the earlier deferral in ADR-009. Sessions live only in
`stock_items.payload_enc` (Fernet) plus an optional encrypted backup file in `SESSIONS_DIR`; Telegram
jobs run on a dedicated `telegram` queue and worker.

## 1. Requirements

**Functional**
- The owner defines **products**: `secret_bundle` (a PGP key + passphrase, optional files URL and
  instructions), `file` (a bounded uploaded file encrypted to each buyer's PGP public key and a
  random per-link PGP passphrase), or
  `action_only` (the goods are the actions themselves).
- Bundles are **stock items**: `pool` (one bundle per buyer) or `shared` (the newest available
  bundle for every buyer of that product).
- The owner creates a **one-time delivery link** per sale (`/d/<token>`, expiry, view limit, note)
  and sends it to the buyer. The buyer opens it, presses "Claim" and sees or downloads the goods.
- **Product actions** run after each delivery: signed `webhook` (its reply can be shown to the
  buyer, e.g. a licence key) and `telegram_message` from the owner's own bot.
- Panel: overview, links, products, stock, actions, endpoints (integrations), jobs, schedules,
  audit, users, settings. PL/EN.

**Non-functional**
- 1–5 operators, hundreds of links per day at most; one host, one Postgres, one Redis.
- Secrets (bundle payloads, action results, integration secrets, TOTP seeds) are encrypted at rest
  and never appear in lists, API JSON, logs, job rows or the audit log.
- A link never delivers twice; previews fetched by chat apps never consume a link.
- The public surface (`/d/*`) is the only part reachable from the internet; it fails closed when
  rate limiting is unavailable.
- Runs in Docker (prod) or Hybrid mode (DB + Redis in Docker, app on the host).

## 2. High-level design

```
 Buyer ──HTTPS──> reverse proxy ──/d/*, /static/*──┐
 Owner ──VPN / IP allowlist──> reverse proxy ──────┤
                                                   ▼
                                gunicorn: Flask app (web)
                                 │ public blueprint /d/*      panel pages (Jinja) + /api/v1
                                 │ services/delivery.py  ── claim, reserve, views, purge
                                 ├────────────> PostgreSQL 16 (products, stock, links, jobs, audit)
                                 └──enqueue───> Redis 7 ──> RQ worker ──> webhook / Telegram Bot API
                                                  ▲          (delivery.action, retries)
                     scheduler (advisory lock) ───┘ links.expire 5 min, stock.purge 1 h,
                                                    maintenance.prune 1 d
```

- **web**: pages, `/api/v1`, public `/d/*`. Never calls external services inline.
- **shop** (ADR-012): the same image with `HUB_ROLE=shop` — Client Hub catalogue, contact page,
  public PGP key, `/d/*` and health only (no panel, no `/api/v1`, no login). The public domain points
  here; the web (panel) stays behind the VPN or an allowlist.
- **worker**: runs job handlers (`app/jobs/handlers.py`) inside `create_app()` context.
- **scheduler**: enqueues system jobs and user schedules; a Postgres advisory lock prevents doubles.
- Redis holds the queue and rate-limit counters only; Postgres is the source of truth.

## 3. Code layout

```
app/
  __init__.py        create_app(), blueprint registration, CLI
  config.py          settings from env (PUBLIC_BASE_URL, DELIVERY_* limits, keys)
  models.py          SQLAlchemy models
  common/            auth + RBAC, security headers, crypto (Fernet), audit, ratelimit, CRUD engine, i18n
  services/
    delivery.py      stock, links, claim, buyer views, revoke/extend, expire, purge
    outbound.py      HTTP with destination checks, signed webhooks
  modules/
    public.py        /d/<token> buyer pages (no panel session, no links to the panel)
    delivery.py      products, product actions (CRUD specs), stock, links (pages + API)
    dashboard.py, integrations.py, operations.py, admin.py, auth_routes.py, health.py
    catalog.py, finance.py   Operations Hub leftovers, hidden from navigation (plan stage E)
  jobs/              core (enqueue, run, retry), handlers, scheduler
  templates/ static/ i18n/{pl,en}.json
migrations/          Alembic: 0001 schema, 0002 legacy data, 0003 delivery tables
```

## 4. Data model (delivery part)

| Table | Key columns | Notes |
|---|---|---|
| `products` | name, kind (`secret_bundle`/`action_only`/`telegram_account`/`file`), bundle_mode (`pool`/`shared`), buyer_title, buyer_instructions, default_ttl_h (72), default_max_views (3), is_active, price_usd, shop_visible, offer_url, shop_description | `shop_*`/`offer_url` from migration 0011 (Client Hub); file products may use either stock mode |
| `stock_items` | product_id, label, status (`available`/`reserved`/`delivered`/`disabled`/`failed`), payload_enc, meta jsonb, reserved_link_id, delivered_at, purge_after | `payload_enc` = Fernet(JSON bundle payload or file `{file_b64, file_name, file_size}`), emptied after retention; index (product_id, status) |
| `delivery_links` | product_id, stock_item_id, token_hash (unique), claim_hash, note, status, expires_at, max_views, views, claimed_at, delivered_at, result_enc, file_enc | only SHA-256 of the 32-byte link token and of the claim token; `result_enc` = Fernet(JSON list of action results); `file_enc` = Fernet(JSON PGP ciphertext plus per-link passphrase), purged after retention |
| `product_actions` | product_id, kind (`webhook`/`telegram_message`), integration_id, config jsonb (path, chat_id, text), position, enabled, show_result | secrets (HMAC key, bot token) live in the integration's `secret_ref` |

Reused: `users`, `roles`, `secret_refs`, `integrations`, `jobs`, `schedules`, `audit_events`
(append-only trigger), `app_settings` (`retention.delivered_secret_days`, default 14; `shop.*` texts
and public PGP key; `platform.last_reset` after a platform reset, ADR-013).

Link states: `active → claimed → delivered`; terminal `expired`, `revoked`, `failed`.
Stock states: `available → reserved (pool link created) → delivered (claimed)`; `reserved →
available` when the link expires or is revoked; `available ↔ disabled` by the owner.

## 5. Flows

**Create link** (`create_link`): checks the product is active; for a pool bundle selects one
`available` item `FOR UPDATE SKIP LOCKED` and marks it `reserved` for this link, in the same
transaction. A `file` link also needs the buyer's PGP public key: the source file is encrypted first
with a random PGP passphrase, then to that recipient during link creation. The ciphertext and
passphrase are stored together in `file_enc`. Shared file stock is reused, while every buyer receives
ciphertext and passphrase for their own link. No stock →
`409 out_of_stock`, no link row. The raw token is shown once.

**Buyer** (`app/modules/public.py`):

| Request | Effect |
|---|---|
| `GET /d/<token>` (active) | landing page, audit `link.opened`, nothing consumed |
| `POST /d/<token>/claim` | compare-and-set `active → claimed` (and not expired); stock `delivered`; link `delivered`; one `delivery.action` job per enabled action (idempotency key `delivery:<link>:action:<action>`); sets an HttpOnly, SameSite=Strict claim cookie scoped to `/d/<token>`; 303 to the landing |
| `GET /d/<token>` (delivered, cookie) | content page, `views += 1` while `views < max_views` |
| `GET /d/<token>` (delivered, no cookie or views used) | "already claimed" page only |
| `GET /d/<token>/key.asc` | key download, cookie required |
| `GET /d/<token>/file` | buyer-specific, doubly encrypted PGP ciphertext download; claim cookie and valid delivered link required |
| `GET /d/<token>/status` | JSON progress of actions, cookie required |

Expired, revoked or failed links answer 410; unknown tokens 404.

## 6. API (`/api/v1`, panel session + CSRF)

`products`, `product-actions` (CRUD engine), `stock` (list, create, get, `POST /{id}/status`),
`links` (list, create → returns the URL once, get, `POST /{id}/revoke`, `POST /{id}/extend`),
`overview`, plus `integrations`, `jobs`, `schedules`, `audit`, `users`, `me`. Errors:
`{"error": {"code", "message", "fields"}}`. Serializers are allow-lists: stock and links expose
metadata only; an admin sees one item's secret through `POST /stock/{id}/reveal` (audited).

## 7. Jobs

| Job | Trigger | Behaviour |
|---|---|---|
| `delivery.action` | claim | webhook: JSON body signed with HMAC-SHA256 (`X-Hub-Signature: sha256=…`, `X-Hub-Timestamp`), destination checked by `outbound`; Telegram: Bot API `sendMessage` with placeholders `{product}`, `{delivery_id}`, `{note}`, `{claimed_at}`. Up to 5 attempts with backoff; a failure never undoes the delivery and is shown in Jobs, the overview and the audit log |
| `links.expire` | every 5 min | `active` links past expiry → `expired`, reserved stock released |
| `stock.purge` | hourly | empties `payload_enc` of delivered items after retention, and old `result_enc` |
| `maintenance.prune` | daily | finished jobs and old check rows |

## 8. Security model

- Panel: users + roles (admin/operator/viewer), password + mandatory TOTP, CSRF and same-origin on
  every mutation, CSP without inline script, HSTS with TLS, rate-limited login (fails closed).
- Public `/d/*`: per-IP (`DELIVERY_IP_MAX_REQUESTS`, default 60) and per-link
  (`DELIVERY_TOKEN_MAX_REQUESTS`, default 30) limits per 5 minutes, 503 without Redis;
  `Cache-Control: no-store`, `Referrer-Policy: no-referrer`, `X-Robots-Tag: noindex`; tokens are
  never logged; the claim needs a CSRF token from the landing page.
- Exposure: only `/d/` and `/static/` public at the proxy; the panel behind VPN or an IP allowlist.
- Keys: `APP_ENCRYPTION_KEY` encrypts all stock. Losing it loses the stock; keep a copy off the
  server, separate from database backups.

## 9. Reliability and operations

`/healthz` (liveness) and `/readyz` (DB + Redis). Backups: `scripts/backup.sh`, restore check
`scripts/restore_test.sh`. A worker outage delays actions only; deliveries still happen in the web
process and their jobs run when the worker returns.

## 10. Trade-offs and what to revisit

- **Delivery in the request, actions in jobs**: the buyer gets the goods even when a webhook is
  down; the cost is that action results can appear a few seconds after the page loads (polling).
- **Reserve at link creation (pool)**: a link never exists without stock, but unclaimed links hold
  stock until they expire or are revoked. Short default TTL (72 h) keeps this bounded.
- **Cookie-bound claim**: a forwarded link cannot be re-read by a third party after the claim; a
  buyer who loses the cookie sees "already claimed" and must contact the owner (admin reveal).
- **`shared` bundles**: simple for one key per release, but one leak exposes every buyer.
- **Single Postgres + Redis**: enough for the scale; backups are the main resilience.
- Revisit: API tokens for creating links from a shop or bot (plan stage F), removal of the hidden
  Operations Hub modules (stage E), server-side sessions if cookie theft becomes a concern.
