# WAF panel and infra admin — design system

Status: **proposed** (2026-12-07). Extends the Delivery Hub design system (`.docs/design-system.md`,
`app/static/css/tokens.css`) instead of starting a second one: same primitives, same semantic layer,
same components. This file adds only what the WAF panel and the infra admin need. Mockup:
`infra/panels/mockup/index.html` (static, example data).

## 1. Principles

1. **Evidence first.** Every number links to the events behind it; every setting shows its current
   value, who changed it and when.
2. **State is never colour alone.** Action, reputation and health always pair a colour with a word
   (badge text) and, where space allows, an icon.
3. **Dangerous changes look different.** Anything that needs MFA step-up uses the `.stepup` pattern
   (lock icon, "Requires authenticator code" note, confirm dialog with the diff).
4. **Attacker text is inert.** Payload excerpts, paths and user agents render as escaped text in
   `.payload` blocks: monospace, no links, no markup, wrapped, never interpreted.
5. **Management plane is visible.** The header shows the WireGuard badge (`.plane-badge`) so an
   operator always knows they are on the private plane.

## 2. Tokens added (component and semantic layer)

All new tokens reference existing semantic tokens or the validated chart palette below; no raw values
in components.

### 2.1 WAF action (badges, chart series)

| Token | Dark | Light | Use |
|---|---|---|---|
| `--waf-allow` | `#338ced` | `#257de0` | action `allow` (chart slot 1, blue) |
| `--waf-log` | `#e76624` | `#f47230` | action `log` / `would: deceive` in monitor (slot 2, orange) |
| `--waf-deceive` | `#9887ef` | `#6a4ce2` | action `deceive` (slot 7, violet — the brand accent family) |
| `--waf-block` | `var(--color-danger)` | `var(--color-danger)` | action `block` (enforce mode only; status colour, not a series) |

Validated with the dataviz palette validator (`validate_palette.js`, dark surface `#14161c`): all
checks pass — lightness band, chroma floor, CVD worst adjacent ΔE 27.2, normal-vision ΔE 27.6,
contrast ≥ 3:1. Light values are the reference palette's light steps (validated as a set there).
Stacked order is fixed: allow, log, deceive — never re-ordered by size, never repainted by a filter.

### 2.2 Reputation state (status, not series)

| State | Badge | Token |
|---|---|---|
| clean | `badge-success` "clean" | `--color-success` |
| watch | `badge-info` "watch" | `--color-info` |
| suspicious | `badge-warning` "suspicious" | `--color-warning` |
| confirmed | `badge-danger` "confirmed" | `--color-danger` |

`--rep-meter-track: var(--color-neutral-soft)`, `--rep-meter-fill-{watch,suspicious,confirmed}`
map to the state tokens; the meter (`.rep-meter`) always shows the numeric score next to it.

### 2.3 Mode and plane

| Token / class | Value | Use |
|---|---|---|
| `--mode-monitor` | `var(--color-info)` | app mode badge |
| `--mode-deceive` | `var(--waf-deceive)` | app mode badge |
| `--mode-enforce` | `var(--color-danger)` | app mode badge |
| `--plane-badge-bg` | `var(--color-success-soft)` | WireGuard badge in the header |
| `--payload-bg` | `var(--color-surface-sunken)` | `.payload` block |
| `--payload-border` | `var(--color-warning-border)` | marks attacker-controlled text |
| `--stepup-border` | `var(--color-warning-border)` | settings that need MFA step-up |

## 3. Components added

| Component | Markup | Notes |
|---|---|---|
| Plane badge | `.plane-badge` "WireGuard · 10.66.0.10" | in `.app-header-right`; hidden text "connected over WireGuard" |
| Action badge | `.badge.badge-action.is-{allow,log,deceive,block}` | dot + word |
| Mode badge | `.badge.badge-mode.is-{monitor,deceive,enforce}` | on app rows and app pages |
| Reputation meter | `.rep-meter` > `.rep-meter-fill[style=--v]` + `.rep-score` | width from a CSS variable set server-side as an attribute-free class step (`.v-10` … `.v-100`) to stay CSP-clean |
| Payload block | `pre.payload` | escaped text only, `white-space: pre-wrap`, `overflow-wrap: anywhere`, max 6 lines with `<details>` for the rest |
| Signal chips | `.chip` (`honeypot`, `canary`, `scanner`, `404-burst`, `ratelimit`) | neutral, text only |
| Step-up setting | `.setting.stepup` + `.stepup-note` | lock icon, warning border; submit opens a confirm dialog showing before → after and a TOTP field |
| Settings diff | `.diff` with `.diff-old` / `.diff-new` | used in confirm dialogs and the audit page |
| Health dot | `.health.is-{healthy,starting,unhealthy,stopped}` + text | infra admin service rows |
| Plane group | `.plane-group` > `h3` + service list | infra admin groups services by plane (edge, app, data, WAF control, management) |
| Stacked bar chart | `.chart` > `svg.chart-plot` + `.chart-legend` + `details.chart-data` | see section 4 |

## 4. Chart rules (traffic by action)

- Form: stacked bars per hour, one axis (requests). Series: allow, log, deceive (fixed order, fixed
  colours from 2.1). A second measure (e.g. p99 latency) is a separate chart, never a second axis.
- Marks: 2 px surface gap between stacked segments and between bars, 4 px rounded top on the top
  segment only, anchored to the baseline; grid lines `--color-border`, axis text `--color-text-subtle`.
- Identity: legend always present (three series) plus a direct label on the last bar; values in text
  tokens, never in the series colour.
- Hover: every segment has a hit target the full bar width with a tooltip (series, hour, count, share);
  in the CSP-clean implementation the tooltip is an SVG `<title>` plus a server-rendered table.
- Accessibility: `<details class="chart-data">` with the exact numbers in `table.data`.
- Example data in mockups is labelled "example data".

## 5. Screens

| Panel | Screens (mockup sections) |
|---|---|
| WAF panel | Overview (KPIs, traffic by action, apps, top rules), Suspicious IPs, Payload cache, Anti-DDoS & Cloudflare settings |
| Infra admin | Services by plane, WireGuard peers, backups |

Responsive: tables scroll horizontally inside `.table-wrap` below 720 px; KPI strip wraps to two
columns; the chart keeps all hours but labels every other hour below 520 px.
