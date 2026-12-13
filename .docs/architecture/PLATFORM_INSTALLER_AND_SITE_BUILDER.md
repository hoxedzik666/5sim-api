# Platform installer, first-run onboarding and site builder (ADR-019)

Status: **ACCEPTED 2026-12-12**. Owner update: the sitebuilder editor must use React, Bootstrap 5,
JavaScript and same-origin AJAX. Keep jQuery for existing non-React UI behavior; do not let it manipulate
DOM owned by React. A locked local build step is required for the isolated editor bundle.
Binding contract for the agents implementing it. Code wins over this file once merged; update both.

## 0. Goals and non-goals

| # | Goal |
|---|---|
| G1 | One owner-run command on a clean Debian 13 (trixie) host installs packages and Docker, prepares host configuration, secrets, keys and the WAF app registry, runs isolated tests, then leaves production startup to the manually approved D11 GitHub Actions workflow |
| G2 | The installer asks in the terminal only for what it cannot generate (domain, owner e-mail, exposure mode, Cloudflare tunnel token, PKI passphrases); everything else happens in the browser |
| G3 | After the first admin exists, the hub panel forces an onboarding checklist (shop identity, site, infrastructure/WAF) before normal use |
| G4 | A block-based site builder: the owner composes the business landing page and the shop front from typed blocks; the shop process renders them server-side |
| G5 | Everything public goes through the WAF (`hub` app, public plane); everything administrative stays on the management plane (`hub-admin.internal`, mTLS + WireGuard) |

Non-goals: arbitrary HTML/CSS/JS from the owner (CSP `script-src 'self'`/`style-src 'self'` stays); image
uploads (v1 uses icons and text only); automatic WireGuard/nftables/sshd changes (they stay explicit,
reverting steps of `bootstrap-debian13.sh`, printed as next steps); automatic first WAF publish (the owner
publishes the imported baseline in the WAF panel with step-up, as today).

## 1. Installer (step 1) — owner: devops-engineer

**Amended 2026-12-12 (owner decision: D11 host + test, then manually approved GitHub Actions).**
`--mode tunnel` (production) never builds images or starts the production Compose project. It creates
the WAF signing key, prepares the host and configuration, runs `infra/test/run.sh all` in an isolated
test project, then records `pending-d11`. Production starts only after the owner runs the Deploy
workflow and approves its `production` environment. The installer rejects manifest-based production
deploy arguments and has no direct call to `infra/deploy/deploy.sh`. `--mode lab` remains a non-production
local build/start path for development and isolated validation. Owner guide: `.docs/operations/install.md`.

```
install.sh  (repo root, thin wrapper)  ->  infra/installer/install.sh  (+ lib.sh, checks.sh)
  phase  preflight   root, Debian 13, amd64/arm64, >=4 GiB RAM, >=20 GiB free, HTTPS egress, repo checkout
  phase  answers     interactive prompts (or --answers FILE / flags); stored in /etc/platform/install.answers (0600, no secrets)
  phase  host        infra/host/bootstrap-debian13.sh --apply (default steps only)
  phase  secrets     infra/secrets/* (0700 dir, 0444 files, no newline, never printed); ../.env via scripts/setup_env.py;
                     hub_db_password / hub_redis_password copied from .env values by a script (never echoed)
  phase  images      tunnel: create the signing key with openssl (private -> infra/secrets/waf_config_signing_key,
                     public -> waf/keys/<id>.pub); lab only: build local test images
  phase  registry    infra/gateway/apps.json from waf/apps/apps.example.json with PUBLIC_HOST (+ www.<host> if asked)
  phase  pki         infra/pki/pki.sh steps (owner types passphrases) -> infra/mgmt/tls/, server.key uid 65534 0400
  phase  platform    /etc/platform/platform.env (lab image tags, POSTGRES_DB, POSTGRES_USER, WAF_KEY_ID,
                     WAF_MODE=monitor, WG_ADDR, PUBLIC_HOST, JOURNAL_GID, HUB_PG_VOLUME, HUB_BACKUPS_VOLUME);
                     create the external hub volume names; do not start production containers
  phase  deploy      lab only: compose up in order data -> migrations -> apps -> gateways; tunnel: mark pending-d11
  phase  seed        waf panel `import-config` of the registry as a DRAFT (publish stays an owner step in the panel)
  phase  test        run isolated `infra/test/run.sh all`; when a lab stack is running, also run checks.sh
                     for container health and WAF/mTLS probes; non-zero exit on any FAIL
  phase  owners      hub: `flask setup code` (browser wizard); waf-panel: `setup-code`; infra-admin: `create-owner`
                     on the TTY (it has no Redis, so its browser wizard cannot issue codes)
  phase  summary     URLs, hosts line, CA + client certificate paths, the explicit next steps (wireguard,
                     ssh-harden, ssh-listen-wg, nftables via bootstrap --only ..., cloudflared tunnel check)
```

Rules: `set -Eeuo pipefail`; idempotent (every phase records completion in `/var/lib/platform/install.state`
and can be re-run with `--from <phase>` / `--only <phase>`); `--dry-run` prints actions; log to
`/var/log/platform-install.log` without secret values; exposure modes `tunnel` (production: Cloudflare
token required, `WG_ADDR=10.66.0.1`) and `lab` (no tunnel, `WG_ADDR=127.0.0.1`, panels reached with
`ssh -L`); the Cloudflare token is read with `read -rs` straight into the secret file. Production
volumes and existing secret/`.env` values are preserved. The installer test phase removes only resources
under its unique `v2test-*` Compose project and its unique temporary image tags. Tests:
`shellcheck`, a bash test suite in `infra/installer/tests/` (answers parsing, dry-run output, state file,
registry rendering) runnable without root or Docker.

## 2. First-run onboarding (step 2) — owner: backend-engineer (routes) + frontend-engineer (templates)

- Setting `platform.onboarding` (JSONB in `app_settings`): `{"shop": iso|null, "site": iso|null, "infra": iso|null, "completed_at": iso|null}`.
- `before_request` on the panel: a signed-in user with `settings.manage` and `completed_at is null` is
  redirected to `/onboarding/` for HTML GET pages, except `/onboarding/*`, `/auth/*`, `/setup/*`, `/static/*`,
  `/healthz`, `/readyz`, `/api/*`, `/lang/*`. Users without `settings.manage` see a banner only (`onboarding_pending` in the context).
- Routes (all `require("settings.manage")`, CSRF, audit `onboarding.step_completed` / `onboarding.completed`):
  - `GET /onboarding/` checklist (`onboarding/index.html`; context `state`, `steps`, `checks`).
  - `GET|POST /onboarding/shop` — `shop.title`, `shop.intro`, `shop.contact_links`, `shop.pgp_public_key`,
    `ui.default_currency` through `save_settings` (`onboarding/shop.html`).
  - `GET|POST /onboarding/site` — choose a starter template (`landing`, `shop_only`, `minimal`) that creates
    draft pages if none exist. Redirect to the home (or first) page editor; the owner reviews a separate-tab
    preview and publishes explicitly from page details. Mark the site step complete only after at least one
    page is published. The editor, preview, theme settings, and page details remain reachable while the
    other onboarding steps are pending (`onboarding/site.html`).
  - `GET|POST /onboarding/infra` — read-only environment checks (`run_checks` from the setup wizard) plus the
    manual confirmations "WAF baseline published", "panels owners created", "backups configured"
    (checkboxes, all required) (`onboarding/infra.html`).
  - `POST /onboarding/finish` — requires the three steps; sets `completed_at`.
- API: `GET /api/v1/onboarding` returns the state (`settings.manage`).

## 3. Site builder (steps 3-4) — owner: backend-engineer (model, API, render) + frontend-engineer (React UI)

### 3.1 Data model (migration `0012_site_builder`)

`site_pages`: `id` PK, `slug` String(60) unique (`^[a-z0-9](?:[a-z0-9-]{0,58}[a-z0-9])?$`, reserved:
`d, static, healthz, readyz, contact, pgp.asc, lang, shop, admin, api, setup, auth`), `title` String(120),
`kind` String(20) (`landing|shop|custom`), `is_home` bool (partial unique index: at most one true),
`show_in_nav` bool, `nav_order` int, `seo_title` String(70), `seo_description` String(160),
`draft_blocks` JSONB (list), `published_blocks` JSONB nullable, `published_at` timestamptz nullable,
`created_by`/`updated_by` FK users nullable `ON DELETE SET NULL`, `created_at`, `updated_at`.
Theme: setting `site.theme` = one of the presets `obsidian` (default), `light`, `ocean`, `forest`, `sunset`
(CSS classes only — no inline styles, CSP), `site.brand_name` String(60), `site.footer_text` text(500).

### 3.2 Block schema (allow-list; `app/services/site.py: validate_blocks(list) -> list`)

At most 40 blocks per page, 64 KiB JSON. Every block: `{"type": str, "id": "b-<8 hex>", "data": {...}}`.
Text fields are plain text (rendered escaped; `\n\n` -> paragraphs). Links: `https://...` or a path
starting with `/` (no `//`, no `javascript:`), max 300 chars. Icons: Bootstrap Icons name `^[a-z0-9-]{1,40}$`.

| type | data |
|---|---|
| `hero` | `heading`(120) `subheading`(300) `cta_label`(40) `cta_href` `secondary_label`(40) `secondary_href` `align` (`start|center`) |
| `text` | `heading`(120) `body`(5000) |
| `features` | `heading`(120) `items` 1..12 of `{icon, title(80), body(400)}` |
| `products` | `heading`(120) `limit` 1..48 `show_prices` bool — live catalogue from `services/shop.py` |
| `cta` | `heading`(120) `body`(400) `button_label`(40) `button_href` |
| `faq` | `heading`(120) `items` 1..30 of `{q(200), a(2000)}` |
| `steps` | `heading`(120) `items` 1..8 of `{title(80), body(400)}` |
| `contact` | `heading`(120) `body`(1000) — links from `shop.contact_links`, PGP link if a key exists |
| `divider` | `{}` |

### 3.3 Panel and API (permissions: new `site.manage` for operator+admin; `site.publish` admin only)

- CRUD engine resource `site_pages` (list/new/edit/delete of page metadata) at `/site/pages/`.
- `GET /site/pages/<id>/builder` editor page (`site/builder.html`; context: `page`, `blocks`, `block_types`
  (schema metadata for the form generator), `theme`, `presets`). React owns the editor root; Bootstrap 5
  classes use existing local styles. A Jinja no-JS fallback remains available. jQuery must not mutate
  descendants of the React root.
- `POST /site/pages/<id>/builder` no-JS fallback: actions `add`, `update`, `move_up`, `move_down`, `delete`
  for one block (form fields `action`, `block_id`, `type`, `data-*`).
- `GET /site/pages/<id>/preview` renders the shop template with the DRAFT blocks inside the panel
  (`X-Frame-Options` stays DENY: preview opens in a new tab, not an iframe).
- `POST /site/pages/<id>/publish` (`site.publish`) copies draft -> published; `POST .../unpublish`.
- `GET|POST /site/theme` theme + brand settings (`site/theme.html`).
- API (JSON, same permissions, CSRF header `X-CSRFToken`, same-origin fetch/AJAX):
  `GET /api/v1/site/pages`, `GET /api/v1/site/pages/<id>`, `PUT /api/v1/site/pages/<id>/blocks`
  (body `{"blocks": [...]}` -> 200 `{"blocks": normalized, "updated_at"}` or 400
  `{"error": "validation", "fields": {"<index>.<field>": "i18n.key"}}`), `POST /api/v1/site/pages/<id>/publish`,
  `GET /api/v1/site/block-types`.
- Audit: `site_page.created/updated/deleted` (CRUD engine), `site_page.blocks_saved`, `site_page.published`,
  `site_page.unpublished`, `settings.updated` (theme).

### 3.4 Shop rendering (HUB_ROLE=shop)

- `GET /` — published home page if one exists, else the existing catalogue (backwards compatible).
- `GET /shop` — the catalogue (always). `GET /p/<slug>` — any other published page (404 otherwise).
- Navigation from published pages with `show_in_nav` ordered by `nav_order`, plus Contact.
- Indexable: published site pages and `/shop` drop `X-Robots-Tag: noindex` and send
  `Cache-Control: public, max-age=60`; `/d/*`, `/contact`, errors keep the current headers. `<title>`/meta
  description from `seo_title`/`seo_description`.
- Shop layout adds `vendor/bootstrap` CSS (inside the existing CSS layer) and Bootstrap Icons; no new JS.

### 3.5 WAF (G5)

`waf/apps/apps.example.json` (and `apps.json`) app `hub`: `public_paths` gains `/shop` and `/p/`; benign
WAF fixtures for `GET /`, `/shop`, `/p/about`; `aie test all` stays green. Panel routes `/site/*`,
`/onboarding/*` are only on `hub_admin` (management plane) because the shop role does not register them
(test: shop returns 404 for them).
