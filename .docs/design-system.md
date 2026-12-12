# 5sim · Delivery Hub — design system

Source of truth: `app/static/css/tokens.css` (tokens) and `app/static/css/app.css` (components).
Templates: `app/templates/base.html` (panel shell), `app/templates/_macros.html` (form and page
macros), `app/templates/public/*` (buyer pages). Audited 2026-12-06 with the `design-system` skill
(`validate-tokens.cjs`).

## 0. Third-party CSS/JS (panel shell only)

`base.html` (panel, auth and admin pages — anything that extends it) loads, all vendored under
`app/static/vendor/` and served same-origin (CSP is `script-src 'self'; style-src 'self'`, so no
CDN links):

- **Bootstrap 5** (`bootstrap.min.css`, `bootstrap.bundle.min.js`, which includes Popper). The CSS
  is imported inside `@layer bootstrap` from `app/static/css/vendor.css`, so any unlayered rule in
  `app.css` — i.e. every existing component class — always wins the cascade regardless of
  specificity or order. Several of our class names coincide with Bootstrap's own
  (`.btn`, `.badge`, `.nav-link`, `.pagination`, `.check`), so this keeps the Delivery Hub look
  intact while leaving Bootstrap's grid, utility classes (`.d-flex`, `.row`/`.col-*`, `.gap-*`, …)
  and JS components (modal, tooltip, dropdown, accordion, offcanvas, toast — only the modal is
  wired up today) usable. `vendor.css` also remaps Bootstrap's own `--bs-*` variables onto the
  semantic tokens (`--bs-body-bg: var(--color-bg)`, `--bs-border-radius: var(--radius-md)`, …) so
  anything built from Bootstrap tracks the active theme automatically; `.modal-content` and
  `.btn-close` are themed explicitly since their Bootstrap variables don't all fall back to the
  root ones.
- **Bootstrap Icons** (`bootstrap-icons.min.css` + `fonts/*.woff2`), loaded unlayered (`bi bi-*`
  classes don't collide with anything in `app.css`). Used today in the top-bar tabs
  (`NAV_ICONS`/`NAV_ICON_DEFAULT` in `app/common/ui_helpers.py`, one `bi-*` class per endpoint) and
  the header's right side (language, theme, account, sign-out).
- **jQuery**, used only by `app/static/js/animations.js` (see §7). `app.js` stays vanilla; the two
  files don't depend on each other.

Buyer pages (`public/_layout.html`) intentionally do **not** extend `base.html` and load none of
this (§3: "no external fonts or scripts") — don't add it there.

## 1. Token architecture

```
Primitive (raw values)  →  Semantic (purpose, per theme)  →  Component (per component)
--sea-700: #17675f         --color-primary-bg: var(--sea-700)   --button-primary-bg: var(--color-primary-bg)
```

Rule: components use semantic or component tokens only, never primitives or raw values. Themes
switch by `data-theme` on `<html>`: `dark` (default), `light`, `auto` (follows the OS).

### Primitive

| Group | Tokens |
|---|---|
| Neutral | `--gray-0 … --gray-950` (13 steps) |
| Brand (sea green) | `--sea-300 … --sea-700` |
| Status | `--green-*`, `--amber-*`, `--red-*`, `--blue-*` (300 / 500 / 700) |
| Space | `--space-1` 0.25rem → `--space-12` 3rem (4 px grid) |
| Radius | `--radius-sm` 6px, `--radius-md` 9px, `--radius-lg` 12px, `--radius-full` |
| Type | `--font-sans` (Inter, system), `--font-mono`; `--text-xs` 12px → `--text-2xl` 28px; leading tight 1.25 / normal 1.55; weights 400–700 |
| Motion | `--duration-fast` 120ms, `--duration-base` 180ms, `--ease-standard` |

### Semantic (defined for dark and light)

| Purpose | Tokens |
|---|---|
| Surfaces | `--color-bg`, `--color-surface`, `--color-surface-raised`, `--color-surface-sunken` |
| Lines | `--color-border`, `--color-border-strong` |
| Text | `--color-text`, `--color-text-muted`, `--color-text-subtle` |
| Brand | `--color-primary`, `--color-primary-strong`, `--color-primary-bg(-hover)`, `--color-on-primary`, `--color-primary-soft`, `--color-focus` |
| Status | `--color-{success,warning,danger,info}` + `-soft` backgrounds, `--color-danger-bg`, `--color-neutral-soft` |
| Elevation | `--shadow-sm`, `--shadow-md` |

### Component

| Component | Tokens |
|---|---|
| Shell | `--shell-header-height`, `--shell-subnav-height`, `--shell-scroll-offset`, `--header-bg`, `--content-max`, `--accent-gradient`, `--logo-gradient`, `--nav-item-color`, `--nav-item-active-bg`, `--nav-item-active-color` |
| Button | `--button-height`, `--button-radius`, `--button-primary-bg(-hover)`, `--button-primary-text`, `--button-secondary-bg`, `--button-secondary-border`, `--button-danger-bg` |
| Input | `--input-height`, `--input-bg`, `--input-border`, `--input-border-focus`, `--input-radius` |
| Card / panel | `--card-bg`, `--card-border`, `--card-radius`, `--card-padding` |
| Table | `--table-header-color`, `--table-row-border`, `--table-row-hover` |
| Badge, focus | `--badge-radius`, `--focus-ring` |

## 2. Components

| Component | Classes / macro | Notes |
|---|---|---|
| App shell | `.shell`, `.app-header` (+ `.app-header-inner`, `.app-header-right`, `.brand`, `.brand-mark`), `.subnav` (+ `.subnav-wrap`, `.subnav-link`), `.mobile-menu` (+ `.mobile-menu-panel`), `.content`, `.skip-link` | sticky 64px top bar of tabs built from `NAV` in `app/common/ui_helpers.py`; the active tab with more than one item shows a second-level `.subnav`; on narrow screens the tabs collapse into a `<details>` `.mobile-menu` (no JS). `.skip-link` sits above the header (z-index 200) |
| Page header | `page_head(title, subtitle, crumb)` → `.page-head`, `.breadcrumb`, `.page-actions` | one `h1` per page |
| Button | `.btn` + `.btn-primary` / `.btn-danger` / `.btn-ghost`, sizes `.btn-sm`, `.btn-large`; `post_button(action, label, confirm)` | POST actions are forms with CSRF; `confirm` adds a native confirm dialog via `app.js` |
| Form | `field()`, `select()`, `checkbox()`, `form_error()` → `.form`, `.field`, `.input`, `.check`, `.form-actions` | errors are i18n keys under the field; `aria-describedby` links help and error |
| Panel / card | `.panel`, `.panel-head`, `.panel-body` | |
| Stats | `.stats`, `.stat`, `.stat-label`, `.stat-value`, `.stat-note` | overview stock per product |
| Table | `.table-wrap`, `.data`, `.nowrap`, `pagination()` | horizontal scroll wrapper on small screens |
| Badge | `.badge` + `-success` / `-warning` / `-danger` / `-info`; helper `badge(status)` | link and stock statuses map to these |
| Key–value | `kv(rows)` → `.kv` | detail pages |
| Flash | `.flash` + `-success` / `-warning` / `-error` / `-info` | messages are i18n keys |
| Empty state | `empty(title, text, action)` → `.empty` | every list has one |
| Secret display | `.secret-field` (panel, one-time link and reveal), `.copy-row` (input + copy button), `.onetime-*` (one-time view wrappers), `.timeline` (delivery steps), `.progress-note` | `user-select: all`, monospace |
| Buyer page | `public/_layout.html`; `.public-page`, `.public-card` (`.public-card-wide`), `.public-brand`, `.public-kicker`, `.public-copy`, `.public-section`, `.public-actions`, `.public-result`, `.public-meta`; macros `secret_field()`, `copy_button()` | standalone, no panel shell or links |
| Auth | `.auth`, `.auth-card`, `.auth-tools`, `.qr`, `.code-input`, `.steps` | login, TOTP setup |
| Setup wizard | `setup/_layout.html` (extends `auth/_layout.html`, `.auth-card.setup-card`), macros `setup/_macros.html` `stepper(n)` → `.setup-stepper`/`.setup-step` (`is-done`/`is-current`/`is-todo`, `aria-current="step"`), `check_list()` → `.setup-checks`/`.setup-check` (`is-ok`/`-warning`/`-error`/`-info`, icon + visually-hidden state); `.setup-plan`, `.setup-summary`, `.setup-command`, `.setup-help`, `.setup-actions` | first run only (`/setup/`); tokens `--layout-setup-card`, `--setup-step-*`. On ≤520px only the current step shows its label |
| API tokens screen | `api_tokens/list.html` (`.panel` + `table_wrap()` + `table.data`, `.tag` per scope, `badge(…, "api_tokens.status")`, `post_button()` toggle/delete with confirm, `empty()`, usage `pre.json` curl sample), `api_tokens/form.html` (`field()`, hand-written `select` with a "none" option, `.inline-hint.is-info` shown-once note), `api_tokens/created.html` (same `.onetime-panel` / `.onetime-warning` / `.copy-row.onetime-row` + `copy_button()` + `#copy-status` as `delivery/link_created.html`) | Settings → API tokens (`api_tokens.manage`); the raw `dhk_…` token renders only on `created.html`, the list shows the masked `hint`. No new CSS |
| Overview | `dashboard/overview.html`: `.attention` (`.inline-hint` per problem: stuck deliveries, failed actions, empty stock, failed 5SIM check), `.stats.kpi-strip` + `.kpi-delta` (`is-good` / `is-bad` / `is-flat`: arrow + signed change + "week before", better/worse as visually hidden text, no percentage when the previous week is 0), `.trend` chart (`.trend-legend`/`.trend-swatch`, `.trend-plot` inline SVG with `preserveAspectRatio="none"`, bars `.trend-bar.is-created` outlined / `.is-delivered` solid and narrower, HTML `.trend-axis`, `<details class="trend-data">` with the exact numbers in `table.data`), in-progress `.list` (`li.is-stuck` + `badge-warning`, `.panel-foot` "+N more"), `.balance-card` (5SIM) | the chart is the one distinctive element; tokens `--chart-*` (height, created fill/stroke, delivered fill, grid, baseline, hover); no inline styles or script (CSP). Day labels show every other day at ≤520px, always including today |
| Utilities | `.muted`, `.subtle`, `.visually-hidden`, `.preserve-lines`, `.prose`, `.grid-2`, `.grid-3`, `.spinner` | |

### State spec

| Property | Default | Hover | Focus-visible | Disabled |
|---|---|---|---|---|
| Primary button bg | `--button-primary-bg` | `--button-primary-bg-hover` | `--focus-ring` | reduced opacity, no pointer |
| Secondary button | `--button-secondary-bg` + border | `--table-row-hover` tint | `--focus-ring` | same |
| Input border | `--input-border` | — | `--input-border-focus` + `--focus-ring` | — |
| Nav link | `--nav-item-color` | `--color-text` | `--focus-ring` | — |
| Nav link (current) | `--nav-item-active-bg`, `aria-current="page"` | — | — | — |

### Status → badge

Mapping in `app/common/ui_helpers.py` (`badge_class`):

| Badge | Link statuses | Stock statuses |
|---|---|---|
| success | `active`, `delivered` | `available`, `delivered` |
| info | `claimed` | `reserved` |
| warning | `expired`, `revoked` | `disabled` |
| danger | `failed` | `failed` |

## 3. Buyer pages

`landing` (title, instructions, **Claim**), `content` (key download, passphrase, files link, action
results, views left), `claimed` ("already claimed" + date), `unavailable` (missing, expired, revoked,
rate limited, busy). Theme follows the OS (`data-theme="auto"`), one centred card, full-width
primary button, no external fonts or scripts, PL/EN from the same catalogue.

## 4. Audit findings and gaps

| # | Finding | Fix |
|---|---|---|
| G1 | 24 hardcoded sizes in `app.css` (e.g. `.auth-card` 26rem, `.qr` 13rem, `.copy-row` 54rem, `.public-card h1` clamp, breakpoints 960px / 520px) | add `--layout-*` component tokens (auth card, QR, content width) and document breakpoints as constants (CSS variables do not work in media queries) |
| G2 | The light semantic block is duplicated inside `@media (prefers-color-scheme: light) [data-theme="auto"]` | keep one source: generate both from `design-tokens.json` with `generate-tokens.cjs`, or accept and note "edit both" |
| G3 | Buyer content page showed the passphrase as plain text | **Fixed** — `secret_field()` macro: readable without JS, masked by `app.js` with **Show**/**Copy** |
| G4 | `public/content.html` phone/login-code section | **Fixed** — removed (Stage D Telegram delivery handled separately via tg_handoff job and polling) |
| G5 | Buyer pages were always light (`data-theme="light"`) | **Fixed** — changed to `data-theme="auto"` |
| G6 | No action-progress polling on the buyer page | **Fixed** — `app.js` polls `/d/<token>/status` every 3 s (×1.5 backoff, ≤30 s, cap 40 polls) |
| G7 | `--font-sans` names Inter, which is not bundled | intended: falls back to the system font; keep it that way (no external font requests on buyer pages) |

## 5. Figma

File: https://www.figma.com/design/6tXSvnBYsRrDgLTqghpTIQ (team "Magiczny's team", Starter plan).

- **Design system** page: variables `Primitives`, `Color` (dark), `Color Light`, `Spacing` (space + radius),
  code syntax = the CSS variable; text styles (Inter / JetBrains Mono) and effect styles; components
  Button, Badge, Flash, Field, Nav item, Stat, Secret field, Timeline step, Sidebar, Topbar,
  Table row / Stock, Table row / Link, List item. Each component description names its CSS class/macro.
- **Screens — Panel**: overview, link created, link detail (dark). **Screens — Buyer**: landing, content,
  claimed, unavailable (desktop dark), landing + content mobile, landing + content light.
- Starter plan limits: 3 pages and one mode per variable collection, so Dark and Light are two collections
  with identical names; light frames are clones rebound to `Color Light`. On a paid plan merge them into one
  `Color` collection with Dark/Light modes.
- Source of truth stays `tokens.css`: change a token in code first, then in Figma (or the other way round
  in one change), and keep the names identical.

## 6. Rules for new UI

1. Only `var(--…)` semantic/component tokens in components; new raw values go into `tokens.css` first.
2. New text goes through `t("key")` in both `pl.json` and `en.json`.
3. No inline `<script>` or `style` attributes (CSP); behaviour lives in `app/static/js/app.js`.
4. Every list has an empty state; every form shows field errors; every destructive action confirms.
5. Check both themes and a 360px-wide screen before reporting.
6. Reuse a Delivery Hub class before reaching for a Bootstrap one of the same name (§0); Bootstrap
   is for grid/utilities and JS components that don't already have one.
7. A new `bi-*` icon goes next to text, never as the only label — `aria-hidden="true"` on the
   `<i>`, same as `NAV_ICONS` in `app/common/ui_helpers.py`.

## 7. Confirm dialog and motion

- Destructive `post_button(confirm=...)` / `data-confirm` forms (`_macros.html`) open the shared
  `#confirm-modal` (Bootstrap modal, markup in `base.html`, wired in `app.js`) instead of
  `window.confirm()`; it falls back to `window.confirm()` if Bootstrap's JS failed to load. No
  template changes needed to opt in — any form with `data-confirm="<message>"` gets it.
- `app/static/js/animations.js` (jQuery) holds the project's few deliberate motion effects: the
  flash message eases in once on load and can be clicked to dismiss; a copy button pulses
  (`.is-pulse`, `app.css`) when clicked; a secret value fades when shown/hidden. No blanket
  hover or entrance effects — add a new one only when it answers a specific user action.
  `prefers-reduced-motion` is honoured (own check for the jQuery `.animate()` calls; the existing
  global CSS rule in `app.css` already zeroes transitions/CSS animations, which covers `.is-pulse`
  and the Bootstrap modal fade).

## 8. Public site: theme presets and blocks (ADR-019)

Files: `app/static/css/site.css` (CSS only, loaded by `shop/_layout.html` after `app.css`; the
panel's draft preview uses the same layout), `app/templates/shop/page.html`,
`app/templates/shop/blocks/<type>.html`, `app/templates/shop/_product_card.html`. The shop process
loads no new JavaScript (only `app.js`, as before) and no external fonts (CSP `font-src 'self'`): type
stays on `--font-sans`.

### Presets

The setting `site.theme` puts one class on `<body>`: `site-theme-obsidian` (default), `-light`,
`-ocean`, `-forest`, `-sunset`. The class redefines the semantic tokens of §1 (`--color-*`,
`--shadow-*`, `--bg-glow-*`), all opaque except the `-soft`/`-border` tints. `<html data-theme>` is
`light` for `light`/`sunset` and `dark` otherwise, so the canvas colour scheme matches.

Component tokens on `:root` (`--button-primary-bg: var(--color-primary-bg)`, `--focus-ring`, …) are
resolved on `:root` and inherited as finished values, so redefining a semantic token lower in the
tree does not reach them. `.shop-body` therefore re-declares every component token the shop uses
(buttons, inputs, cards, tables, focus ring, logo/accent gradients, the few `--bs-*` ones); a new
component token used on the shop must be added there too.

Contrast (WCAG 2.x relative luminance, computed from the hex values in `site.css`; body text needs
4.5:1, the field border 3:1):

| Preset | bg / surface | text on bg | text on surface | muted on bg | muted on surface | subtle on bg | link on bg | button text on accent | field border on bg |
|---|---|---|---|---|---|---|---|---|---|
| `obsidian` | `#0d0f14` / `#161922` | 15.9 | 14.6 | 8.2 | 7.5 | 7.0 | 8.0 | 5.2 | 4.0 |
| `light` | `#f7f7fb` / `#ffffff` | 16.4 | 17.5 | 6.9 | 7.4 | 5.8 | 6.7 | 6.6 | 3.5 |
| `ocean` | `#071a2b` / `#0c2438` | 15.4 | 13.8 | 9.4 | 8.4 | 7.7 | 10.0 | 8.8 | 4.6 |
| `forest` | `#0c1a14` / `#11241b` | 15.6 | 14.2 | 9.6 | 8.7 | 8.0 | 11.0 | 8.3 | 4.7 |
| `sunset` | `#fff7f0` / `#ffffff` | 16.3 | 17.2 | 7.4 | 7.9 | 6.1 | 5.3 | 5.2 | 3.7 |

"Button text on accent" is `--color-on-primary` on `--color-primary-bg`; the hover end of the
gradient (`--color-primary-bg-hover`) has a higher ratio in every preset. Ocean and forest use dark
text on a light accent, the other three white text. Status colours: the light presets reuse the
panel's light values (§1), the dark presets the panel's dark ones (ocean/forest use lighter
`--color-danger`/`--color-info`).

The panel theme picker (`site/theme.html`) loads `site.css` for its `.site-theme-swatch` spans, which
carry the preset class and show its background, text and accent colour next to the name.

### Blocks

| Block | Markup | Layout |
|---|---|---|
| hero | `.site-hero.site-align-{start,center}`; `h1` when it is the first block, else `h2`; `.site-lead`; `.site-actions` with `.btn-primary` + `.btn` | heading `text-wrap: balance`, at most `--site-hero-measure` (20ch), size `--site-hero-title` (clamp 2–3.5rem) |
| text | `h2` + `<p class="preserve-lines">` per paragraph | line length `--site-measure` (65ch) |
| features | `ul.site-features[role=list]` > `li.site-feature` (icon in a tinted box, title, body) | 1 column, 2 from 768px, 3 from 1024px |
| products | the catalogue's `.shop-grid` + `card(item, show_prices, level)` from `_product_card.html` | card titles are `h3` under the block heading, `h2` without one |
| steps | `ol.site-steps[role=list]` > `li.site-step`, number from a CSS counter in `--color-primary-bg` | 1 column, 2 from 768px, auto-fit 16rem from 1024px |
| faq | `<details class="site-faq-item"><summary>` (no JS), +/− marker in CSS | max 48rem |
| cta | `.site-cta` band (surface + accent tint), centred | |
| contact | `h2`, text, `.kv` of the shop's contact links, Contact / PGP buttons | |
| divider | `hr.site-divider` | |

Rules: exactly one `h1` per page (the first block's hero heading, otherwise a visually hidden page
title); headings sequential (item titles drop to `h2` when the block has no heading); every owner
text is plain text, autoescaped, never `|safe`; no inline `style`. Breakpoints 375 / 768 (48rem) /
1024 (64rem) / 1440; `.shop-body { overflow-x: clip }` and `overflow-wrap: anywhere` on headings
keep long words from causing horizontal scroll. Nothing in `site.css` animates; the global
`prefers-reduced-motion` rule of `app.css` still applies. Focus uses the theme's `--focus-ring`.
Section spacing `--site-section-gap`, card padding `--site-card-pad` (component tokens declared on
`.shop-body` in `site.css`).
