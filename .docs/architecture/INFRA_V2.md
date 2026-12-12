# Infrastructure v2 — several apps behind one Lua WAF

Status: **proposed design** (2026-12-07). Nothing here is deployed. Owner decisions are marked
**[owner]**. ADRs: ADR-014 to ADR-017 in `ADR.md`. Binding standards still apply:
`ai-engineering/canonical/standards/{docker-infrastructure,waf-architecture,waf-event-schema}.md`
and the agent security policy.

## 0. Requirements and how the design answers them

| Requirement (owner, 2026-12-07) | Design element | Section |
|---|---|---|
| Several apps on one platform under one WAF | One OpenResty gateway, one app registry (`apps.json`), one network per app | 2, 6.1 |
| WAF resists SQLi, XSS, RCE, LFI, prompt injection, open redirect, Exim/`${...}` expansion, fuzzing, nmap, sqlmap, dirb | Rule categories + behaviour detectors (404 rate, parameter fuzzing, scanner fingerprints) | 6.5 |
| Payloads kept in a WAF cache | Payload cache: redacted, truncated, fingerprinted excerpts, separate from events | 6.7 |
| Do not block attackers; give them fake responses | New action `deceive`: the request never reaches the app, the client gets a plausible decoy | 6.4, ADR-015 |
| Detect suspicious IPs | IP reputation with decay, states clean/watch/suspicious/confirmed | 6.6 |
| Work with Cloudflare | Cloudflare Tunnel (no public origin port), real IP from `CF-Connecting-IP` via the tunnel only, CF edge rules, optional CF list export | 5, ADR-016 |
| WAF written in Lua | Existing pure-Lua engine in `waf/lua/waf`, extended with new modules | 6 |
| WAF panel and admin panels for every app, inside the platform | `waf-panel`, `infra-admin` and each app's own admin UI, reachable only through the management gateway | 7 |
| Communication over WireGuard | Host WireGuard `wg0`; the management plane listens only on the WireGuard address | 8, ADR-017 |
| WAF panel shows information and settings, anti-DDoS settings | Panel pages: overview, apps, rules, events, suspicious IPs, payload cache, deception, anti-DDoS, Cloudflare | 7.1 |
| Admin panel manages the infrastructure | `infra-admin`: services, health, resources, restarts (allow-listed), backups, WireGuard peers, certificates | 7.2 |

Non-goals (policy): no counter-attacks, no traffic initiated towards clients or third parties, no
malicious or resource-exhausting content in decoys, no automatic blocking pushed to Cloudflare
without the owner, multi-host high availability (Compose is single-host; a later ADR).

## 1. Planes

| Plane | Purpose | Who reaches it |
|---|---|---|
| Public | Buyers and other app users | Internet -> Cloudflare -> tunnel -> `waf-gateway` |
| Application | App processes per app | `waf-gateway` (public routes), `mgmt-gateway` (admin routes) |
| Data | Postgres/Redis per app | that app only (`internal: true`) |
| WAF control | Reputation, payload cache, config snapshots, events | `waf-gateway`, `waf-panel`, `event-sink` |
| Management | Panels (WAF, infra admin, app admin UIs) | WireGuard peers only, through `mgmt-gateway` |
| Host | SSH, Docker, WireGuard | WireGuard peers only (SSH bound to `wg0`) |

## 2. Topology

```
                         Internet
                            |
                    Cloudflare edge  (DNS proxied, DDoS L3-L7, managed WAF rules, rate limiting,
                            |         Under Attack mode, TLS)
                            |  outbound-only tunnel (no inbound port on the origin)
 +--------------------------|--------------------------------------------------------------+
 | host (firewall: default deny inbound, allow UDP 51820 only)                             |
 |                          |                                                              |
 |  [edge 172.30.0.0/24]  cloudflared --http--> waf-gateway (OpenResty + Lua WAF)          |
 |                                                  |  host -> app   (apps.json)            |
 |              +-----------------------------------+-------------------+                  |
 |  [app-hub-public 172.30.10.0/24]                          [app-<n>-public]              |
 |        shop (public routes)        [admin-hub] web (admin UI)    <n>-web                 |
 |              \                 /                                   |                    |
 |  [data-hub internal]  db  redis  worker scheduler      [data-<n> internal] db ...       |
 |                                                                                          |
 |  [waf-control 172.30.2.0/24, internal]  waf-redis  waf-db  event-sink                   |
 |        ^ waf-gateway (reputation, payload cache, config, events)                         |
 |        ^ waf-panel, infra-admin, waf-publisher (signs config), panels-migrate            |
 |                                                                                          |
 |  wg0 10.66.0.1 (kernel WireGuard)                                                        |
 |    \-- publishes 10.66.0.1:443 --> mgmt-gateway (OpenResty, WAF in monitor)              |
 |  [mgmt 172.30.3.0/24]  mgmt-gateway (mTLS) -> waf-panel, infra-admin                     |
 |                        mgmt-gateway -> [admin-hub] web (admin UI), [admin-<n>]           |
 |                        infra-admin -> infra-status -> socket-proxy (filtered, read-only) |
 +------------------------------------------------------------------------------------------+
```

The compose skeleton is `infra/compose.yml` (one file per plane as overlays where useful); see
`infra/README.md`. It is statically audited with `aie compose audit`; it has not been started.

### 2.1 Services

| Service | Tier | Image | Networks | Published | State | Health |
|---|---|---|---|---|---|---|
| cloudflared | edge | `cloudflare/cloudflared:<pinned>` | edge | none | token via env_file | `cloudflared tunnel ready` endpoint (metrics port, internal) |
| waf-gateway | edge/WAF | `waf-gateway` (this repo, `waf/docker`) | edge, app-*-public, waf-gw | none | tmpfs only | `/waf-health` |
| shop (hub public) | app | `operations-hub` (this repo), `HUB_ROLE=shop` | app-hub-public, data-hub-shop | none | volumes in data tier | `/healthz` |
| web (hub admin UI), worker, worker-telegram, scheduler | app | `operations-hub` | web: admin-hub, data-hub, egress-hub (5SIM catalogue, test webhooks); workers: data-hub, egress-hub; scheduler: data-hub | none | volumes in data tier | `/healthz` / process |
| db, redis (hub) | data | postgres:16-alpine, redis:7-alpine | data-hub, data-hub-shop | none | volumes | pg_isready, redis-cli ping |
| waf-redis | WAF control | redis:7-alpine | waf-gw, waf-control | none | AOF volume (rebuildable) | ping |
| waf-db | WAF control | postgres:16-alpine | waf-control | none | volume, backed up | pg_isready |
| event-sink | WAF control | `waf-panel` image, `worker` command | waf-control | none | - | process check |
| waf-panel | management | `waf-panel` (new, Flask) | mgmt, waf-control | none | waf-db | `/healthz` |
| infra-admin | management | `infra-admin` (new, Flask) | mgmt, status, waf-control | none | own schema in waf-db | `/healthz` |
| infra-status | management | `infra-status` (new, tiny, this repo) | status, socket | none | - | `/healthz` |
| socket-proxy | management | `tecnativa/docker-socket-proxy:<pinned>` | socket (internal, only infra-status) | none | docker.sock read-only mount | TCP check |
| waf-publisher | WAF control | `platform-panels`, `python -m panels.waf_panel.publisher` | waf-control | none | - | heartbeat file |
| panels-migrate | WAF control | `platform-panels`, `python -m panels.migrate` (one-shot) | waf-control | none | - | completion |
| mgmt-gateway | management | waf-gateway image with `infra/mgmt/nginx.conf`: mTLS, then the Lua WAF on the management plane (ADR-018, monitor) | mgmt-ingress, mgmt, admin-*, waf-mgmt | `10.66.0.1:443` | tmpfs | TCP/HTTP check |

Docker access (threat model C1). `socket-proxy` alone is not enough: its `CONTAINERS` flag also
opens `GET /containers/{id}/json` (the `Env` of every container — every `env_file` secret),
`/logs`, `/archive` and `/export`, and `ALLOW_RESTARTS` permits stop/restart/kill of **any**
container. So `infra-admin` never talks to the proxy. A small `infra-status` sidecar (this repo,
reviewed code) is the only client of `socket-proxy` and exposes exactly: a container list with
name, plane, state, health, image tag, restart count, and `stats?stream=false` CPU/memory/pids — no
`Env`, no labels with values, no logs, no files. Logs shown in the panel come from the redacted log
pipeline, not from Docker. Restarts, if the owner enables them (`INFRA_ALLOW_RESTARTS=1`, default
`0`), go through an allow-listed service-name map in `infra-status` that never includes
`cloudflared`, `socket-proxy`, `infra-status`, any `db*`, `waf-redis` or `waf-db`. Pull, up and
rollback never go through the panels: they run as `infra/deploy/deploy.sh` / `rollback.sh` on the host,
started by the owner-approved `deploy.yml` workflow (D11) or by the owner over WireGuard
(`.docs/operations/deploy-and-rollback.md`). Secrets move from `env_file` to Compose `secrets:` (files under
`/run/secrets`, not in the container `Env`) where the image supports `*_FILE` variables.

### 2.2 Networks and reachability

Fixed subnets, so real-IP trust can be pinned to one container address instead of whole private ranges.

| Network | Subnet | internal | Members |
|---|---|---|---|
| edge | 172.30.0.0/24 | no (cloudflared needs egress) | cloudflared, waf-gateway |
| app-hub-public | 172.30.10.0/24 | yes | waf-gateway, shop |
| admin-hub | 172.30.13.0/24 | yes | mgmt-gateway, web |
| data-hub | 172.30.11.0/24 | yes | migrate, web, worker, worker-telegram, scheduler, db, redis |
| data-hub-shop | 172.30.14.0/24 | yes | shop, db, redis (live test 2026-12-09: a shared data-hub let the shop reach web:5000 directly) |
| egress-hub | 172.30.12.0/24 | no | web, worker, worker-telegram (outbound webhooks, Telegram, 5SIM) |
| waf-gw | 172.30.8.0/24 | yes | waf-gateway, waf-redis (the public gateway never shares a network with waf-db, panels or infra-admin) |
| waf-mgmt | 172.30.9.0/24 | yes | mgmt-gateway, waf-redis (ADR-018: WAF events of the management plane; separate from waf-gw so the two gateways never share a network) |
| waf-control | 172.30.2.0/24 | yes | waf-redis, waf-db, panels-migrate, event-sink, waf-publisher, waf-panel, infra-admin |
| mgmt-ingress | 172.30.7.0/24 | no (egress dropped by nftables) | mgmt-gateway only — Docker cannot publish a port from a container on internal networks only |
| mgmt | 172.30.3.0/24 | yes | mgmt-gateway, waf-panel, infra-admin |
| status | 172.30.5.0/24 | yes | infra-admin, infra-status |
| socket | 172.30.4.0/24 | yes | infra-status, socket-proxy |

Each new app adds `app-<n>-public`, `admin-<n>` and `data-<n>` (and `egress-<n>` only if it calls
out). The public gateway and the admin UI never share a network (threat model C2: otherwise
`waf-gateway` could reach `web:5000`, and `deny_paths` alone does not cover every panel route).
Reachability that must **not** exist: edge -> data-*, waf-gateway -> admin-* / mgmt / web,
app-<a> -> app-<b>, anything public -> mgmt, any app -> status/socket, waf-panel -> internet
(nothing in the stack reaches the Cloudflare API: export is a manual CSV, D6). Docker networks are not a firewall against the host; host rules (section 8) close
the rest.

## 3. Per-app routing

`waf/apps/apps.json` (validated by `waf.apps`, section 6.1; example: `waf/apps/apps.example.json`) is the single registry. Unknown fields are rejected so a typo cannot drop a guard:

```json
{"schema": 1, "version": "2026.12.07-1",
 "apps": [
  {"id": "hub", "hosts": ["shop.example.com"], "upstream": "hub_shop", "mode": "monitor",
   "public_paths": ["/", "/d/", "/static/", "/healthz", "/contact", "/pgp.asc", "/lang/"],
   "deny_paths": ["/admin", "/api/v1"],
   "never_deceive": ["/d/"],
   "deception_profile": "soft-200", "llm": false,
   "limits": {"rps": 20, "burst": 40, "conn": 30, "body_kb": 64},
   "allowlist": []}
 ]}
```

- The public gateway serves only hosts in the registry; an unknown `Host` gets the `default` decoy
  (no upstream). The public `server` set is not a default for the management names.
- `deny_paths` are never proxied from the public plane (admin UIs live only behind `mgmt-gateway`
  and are not even reachable from the gateway's networks).
- `never_deceive` paths (transactional, e.g. `POST /d/<token>/claim`) never get a decoy: a request
  judged hostile there gets an honest `429`/`503` with `Retry-After`, so a paying buyer on a shared IP
  is never shown a fake success (threat model H4).
- Admin UIs: `mgmt-gateway` maps `hub-admin.internal` -> `web:5000`, `waf.internal` -> `waf-panel`,
  `infra.internal` -> `infra-admin` (names from the WireGuard clients' hosts file or a resolver on
  `wg0`). After mTLS the same Lua WAF inspects these three in monitor mode (ADR-018): registry entries
  with `"plane": "management"`, which the public gateway never compiles, so a management host sent to
  the public gateway is an unknown host there (decoy, never proxied). TLS from a private CA whose root carries `nameConstraints=critical,permitted;DNS:.internal`
  and whose key is kept offline, so a leaked CA can never intercept the owner's other traffic
  (threat model H5); `ssl_reject_handshake on` on the default server, no port 80. Panel cookies are
  `__Host-` prefixed, one per panel, `SameSite=Strict`, with an exact `Origin` check.

## 4. Request flow in the public gateway

```
access phase (per request, budget p99 <= 2 ms excluding tarpit)
  1. app = apps.match(host)                     unknown host -> decoy "default"
  2. ip  = real client IP (CF-Connecting-IP, only from cloudflared's fixed address); if the header
     is missing or `$realip_remote_addr == $remote_addr` (real-IP did not apply): no scoring, no
     reputation, ERR + alert — never let every client collapse onto cloudflared's address
  3. allowlist (app + global)                    -> proxy, no scoring
  4. rep = reputation.get(ip)                    confirmed + mode deceive -> decoy (shadow mode)
  5. anti-DDoS: limit_req/limit_conn (nginx) + ratelimit per ip/app (Lua)
                                                 over limit -> cheap decoy or 429 (per app setting)
  6. core.evaluate(request, ruleset, app)       score, matches, recommendation
  7. decision by app mode (6.3)                  deceive -> deception.respond(...); never proxy
  8. proxy_pass to the app upstream
log phase (no blocking I/O)
  9. event.build -> waf_event line + queue (shared dict) for the Redis stream
 10. reputation.observe(ip, signals)             score += signal weights (validated signals only)
 11. payload_cache.record(matches)              redacted excerpts, queued
init_worker timer (every 1-5 s, one worker)
 12. flush queues to waf-redis (events stream, payloads, reputation deltas)
 13. pull config snapshot (apps, rules, settings); verify the Ed25519 signature; validate; swap atomically (`waf.config`, contracts section 5)
```

## 5. Cloudflare

| Topic | Decision |
|---|---|
| Origin exposure | **Cloudflare Tunnel** (`cloudflared` in `edge`): outbound-only, no published 80/443. Fallback if a tunnel is not wanted **[owner]**: publish 443 with the host firewall allowing only Cloudflare ranges + Authenticated Origin Pulls (mTLS) |
| Real client IP | `real_ip_header CF-Connecting-IP; set_real_ip_from 172.30.0.10/32; real_ip_recursive off;` (cloudflared gets `ipv4_address: 172.30.0.10`). Nothing else trusted, from phase 1 on: the current `waf/conf/realip.conf` (10/8 + 172.16/12, recursive XFF) is replaced before the tunnel goes live (threat model C3). `X-Forwarded-For` from clients is ignored. Cloudflare Pseudo-IPv4 stays off; IPv6 clients are keyed by their /64 |
| Headers used | `CF-Connecting-IP` (client), `CF-IPCountry` (event field, rule input), `CF-Ray` (event correlation), `CF-Visitor` (scheme) |
| Tunnel token | Docker secret (`/run/secrets/tunnel_token`), never in `Env`; the read-only API watches the connector count and origin IPs and alerts on a second, unknown connector (a stolen token would receive part of the traffic — threat model H6) |
| Edge configuration (owner, in the CF dashboard) | SSL/TLS mode Full (strict) for the zone (it does not govern tunnel traffic, which reaches `cloudflared` over its own authenticated connection; it still protects any proxied record outside the tunnel), managed WAF ruleset on, rate-limiting rule per app, Bot Fight Mode, Under Attack mode as the DDoS runbook switch, cache rules only for `/static/` |
| API integration | None (owner decision D6): no Cloudflare API token in the stack. The WAF panel exports `confirmed` + exportable IPs as CSV (owner + step-up) for a manual import into a Cloudflare IP List; checklist in `infra/CLOUDFLARE.md` (ADR-016) |
| Deception vs Cloudflare | A CF block would reveal detection; the default stays origin deception. Volumetric attacks are Cloudflare's job, not the WAF's |

## 6. WAF v2

### 6.1 Per-app configuration (`waf.apps`)

New pure module: `validate(registry) -> ok, errs`, `compile(registry, plane?) -> compiled`,
`match(compiled, host) -> app | nil`. Validation: unique ids `^[a-z][a-z0-9-]{1,30}$`, hosts lowercase
without port or wildcard (a single leading `*.` allowed), mode in `monitor|deceive|enforce`, `plane` in
`public|management` (absent = public), limits positive and bounded (rps <= 10000, conn <= 10000,
body_kb <= 10240), paths start with `/`, profile must exist. The global `WAF_MODE` stays the default
for apps without `mode`. Planes (ADR-018): the whole registry is validated (ids and hosts unique across
planes), then each gateway keeps only its own plane's apps (`waf-gateway` public, `mgmt-gateway`
management).

### 6.2 Rule engine

Unchanged schema 1 (`waf-architecture.md` section 4). Rules gain an optional `apps` list (default:
all apps) and the category list gains `prompt-injection`, `open-redirect`, `expansion` (Exim/`${...}`,
log4shell-style lookups) and `fuzzing`. All new rules ship `experimental`.

### 6.3 Modes and actions

| App mode | allow | challenge recommended | block recommended | reputation `confirmed` |
|---|---|---|---|---|
| `monitor` (default) | proxy | proxy, action `log` (`would: deceive`) | proxy, action `log` | proxy, logged |
| `deceive` | proxy | decoy (action `deceive`) | decoy | decoy for every request (shadow), TTL |
| `enforce` | proxy | 429 placeholder | 403 | 403 |

`deceive` is the target mode for this platform (no blocking). Experimental rules never change the
action and never raise reputation (same guarantee as today, extended). Mode changes are owner
decisions through the panel (MFA step-up, audited).

### 6.4 Deception (`waf.deception`)

Pure module: `profiles`, `validate_profile(p)`, `respond(ctx) -> {status, headers, body, delay_ms}`
where `ctx = {app, category, path, method, seed, reputation_state}`; the adapter writes the response
and sleeps `delay_ms` with `ngx.sleep` (non-blocking).

Principles:

1. The request **never reaches the app** once `deceive` is chosen; the decoy is served by the gateway.
2. Decoys are static templates with placeholders filled deterministically from `seed =
   hash(app, path, client_ip, day)`: the same probe gets the same answer, so differential scanners
   (boolean/time-based sqlmap, dirb soft-404 detection) learn nothing stable.
3. No real data, no secrets, no executable content, no compression bombs, no redirects to third
   parties, no scripts. Content type is `text/html`, `text/plain` or `application/json`.
4. Responses look like the app: same `Server` header policy, same error page shape, same
   security headers as the upstream.
5. Tarpit is bounded: `delay_ms` 0-3000 with jitter; concurrency is counted in shared-dict keys
   with TTL = delay + 1 s (so aborted clients cannot leak the counter), `lua_check_client_abort on`
   with an `ngx.on_abort` decrement, at most 2 tarpits per IP and a global cap (default 50 per
   worker); over a cap the decoy is sent immediately. The tarpit never consumes the gateway's own
   capacity.
6. Canary values (fake `.env` keys, fake DB passwords in decoys) are random per decoy family and
   recorded as hashes; if one is ever seen in a later request (including the Authorization header,
   compared by hash and never logged), the client becomes `confirmed`. Canaries are obviously fake
   (`FAKE-...` prefixes), never in a real provider's token format, and decoys name only reserved
   hosts and addresses (`.invalid`, `192.0.2.0/24`). Honeypot login forms never store submitted
   bodies — they may hold a third party's real credentials (threat model M5).
7. `never_deceive` paths get an honest `429`/`503` instead of a decoy (section 3).

| Category / signal | Decoy profile | Shape |
|---|---|---|
| sqli | `sql-stable` | the page the app would return for the clean path (cached template), constant length class, no DB errors |
| xss | `echo-escaped` | normal-looking page with the input HTML-escaped |
| lfi / traversal | `file-not-found` or `fake-passwd` **[owner]** | 404 page, or a static fake `/etc/passwd` with canary users |
| rce / expansion | `generic-200` | empty 200 or a generic page; never command-looking output by default |
| honeypot paths (`/.env`, `/.git/config`, `/wp-login.php`, `/phpmyadmin/`) | `honeypot-*` | fake file or login page with canaries |
| scanner / fuzzing (dirb, gobuster, ffuf, nikto, nmap NSE) | `soft-200` | every unknown path returns a plausible 200 page (seeded), so wordlist results are noise |
| open redirect | `no-redirect` | 200 page instead of a redirect |
| prompt injection (apps with `llm: true`) | `llm-canned` | fixed polite refusal-shaped JSON; the model is never called |
| rate limit (anti-DDoS) | `cheap-429` or `soft-200` (per app) | tiny static body, no tarpit |

### 6.5 Detection coverage

| Class | Signals (rules are `experimental` until reviewed) | Notes / limits |
|---|---|---|
| SQLi | existing WAF-1xxx + boolean/union/stacked/time-based shapes, comment tricks, `information_schema` | args, path, selected headers; body when enabled |
| XSS | tags, event handlers, `javascript:` URLs, SVG/MathML vectors after multi-decode | |
| RCE | shell metacharacters with commands, `$(...)`, backticks, PHP wrappers | |
| Expansion | Exim `${run{`, `${readsocket`, `${...}` in headers; log4shell `${jndi:`, `${env:` | Exim CVE-2019-10149 style strings in any target |
| LFI / traversal | `../` after decoding, `/etc/passwd`, `php://filter`, `file://`, null bytes | |
| Open redirect | redirect-like params (`next`, `url`, `redirect`, `return`, `continue`, `dest`) holding `//host`, `http(s)://`, `\\`, `%2f%2f` | apps can allow their own hosts |
| Prompt injection | "ignore (all) previous instructions", "system prompt", role-play jailbreak phrases, `</system>`-style delimiters | heuristic only, for `llm: true` apps; the app must still enforce its own boundaries |
| Scanners | User-Agent markers: sqlmap, Nmap Scripting Engine, nikto, dirb, dirbuster, gobuster, ffuf, wfuzz, masscan, zgrab, nuclei; nmap HTTP probes (`/nice%20ports%2C/Tri%6Eity.txt%2ebak`, odd methods) | UA is trivially spoofed; behaviour signals carry more weight |
| Fuzzing (behaviour) | distinct-404 rate per IP (from the log phase status), parameter-name churn, many methods, request-rate bursts | `reputation` signals, not rules |
| Honeypots | decoy paths no legitimate user touches | near-zero false positives; strongest reputation signal |

### 6.6 IP reputation (`waf.reputation`)

Pure module over an injected store (`incr`, `get`, `set` with TTL): `observe(store, ip, signals,
now)`, `get(store, ip, now) -> {score, state}`, `state(score, cfg)`. Score is the sum of signal
weights with exponential decay (half-life default 30 min), capped at 1000.

| State | Score (default) | Effect in `deceive` mode |
|---|---|---|
| clean | < 20 | normal |
| watch | 20-59 | normal, extra logging |
| suspicious | 60-149 | any request with a match -> decoy |
| confirmed | canary reuse, or >= 150 with signals from >= 2 classes (one class alone stays `suspicious`) | every request -> decoy for the TTL (default 1 h after the last signal) |

Signal weights (defaults, tunable in the panel): honeypot hit 150, canary reuse 200, validated rule
match = rule score, scanner fingerprint 40, 404 burst (>= 20 distinct 404 paths / 60 s) 60,
rate-limit hit 10. Experimental matches weigh 0. Poisoning guard (threat model H3): any site can
embed `<img src="https://shop/.env">` and make visitors "hit a honeypot", so the honeypot weight
counts only when `Sec-Fetch-Site` is `none`, `same-origin` or absent (cross-site embeds score 10),
and `confirmed` needs either canary reuse or signals from two different classes (honeypot +
scanner, scanner + 404-burst, ...). Only `confirmed` IPs can ever be exported to Cloudflare. IPv6
clients are keyed by their /64. Allowlisted IPs (owner, WireGuard range,
monitoring) are never scored. CGNAT and corporate proxies mean one IP can be many users: decay and
the TTL bound the damage, and the panel can clear an IP in one action. Per-node state lives in a
shared dict (`waf_reputation`); deltas are flushed to `waf-redis` so all gateways and the panel see
the same view.

### 6.7 Payload cache (`waf.payload_cache`)

Pure module: `record(store, match, value, ctx)`, `fingerprint(value)`, `excerpt(value)`. Kept
separate from events (the event schema forbids payloads).

| Rule | Value |
|---|---|
| What | for validated **and** experimental matches: rule id, category, target name, app, a normalized excerpt, a fingerprint, first/last seen, count, up to 10 recent client IPs |
| Excerpt | the matched value after the rule's transforms, **redacted first** (same credential patterns as `aie`, `/d/<token>` masked) and only then truncated to 256 bytes on a UTF-8 boundary; stored as base64 plus a display form with C0/C1 controls, bidi overrides (U+202A-202E, U+2066-2069) and zero-width characters escaped |
| Validated vs experimental | excerpts only for validated matches; experimental matches keep fingerprint + count (data minimisation, threat model L1) |
| Never | values of Authorization, Cookie, Proxy-Authorization, `X-Api-Key`; request bodies of non-matching requests; anything from allowlisted clients |
| Fingerprint | stable hash of the normalized excerpt (FNV-1a 32-bit in Lua, hex); the event carries only `payload_ids` |
| Limits | shared dict `waf_payloads` (LRU, 10 MB), Redis hash per fingerprint with TTL 30 days **[owner retention]**; `event-sink` checks schema and lengths and moves bad entries (NUL bytes, oversize) to `waf:events:dead` instead of crash-looping |
| Display | panel shows excerpts as escaped text in `<pre>`, never rendered or linked: attacker payloads are a stored-XSS vector against the admin. The same applies to every attacker-controlled field — paths, hosts, methods, argument and header names, user agents, decoy previews (shown as source, never in an iframe). Jinja autoescape on, `|safe`/`Markup` banned by lint, CSP `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'`; CSV exports prefix cells starting with `= + - @` with `'`. Agents reading excerpts treat them as untrusted data (prompt injection) |
| Use | spotting new attack shapes, writing rules (`waf-new-rule` workflow), false-positive analysis |

### 6.8 Anti-DDoS (layers and panel settings)

| Layer | Control | Default | Panel setting |
|---|---|---|---|
| Cloudflare | DDoS protection, rate-limiting rules, Under Attack mode | on / per app / off | shown (read-only API); switch is a CF dashboard step |
| Tunnel | no origin IP, no open port | on | status |
| nginx | `limit_conn` per IP, `limit_req` per IP+app, `client_body_timeout 10s`, `client_header_timeout 10s`, `keepalive_timeout 30s`, `large_client_header_buffers 4 8k`, `client_max_body_size` per app | from `apps.json` | yes, per app |
| Lua | `ratelimit` per IP/app with behaviour bonus; over limit -> `cheap-429` or `soft-200` | 300 / 60 s | yes |
| Lua | global "under attack" switch: halves limits, body inspection off, tarpit off | off | yes (MFA step-up) |
| Upstream | `proxy_connect_timeout 3s`, `proxy_read_timeout 30s`, keepalive pool | - | no |

### 6.9 Control plane

- `waf-panel` stores apps, rules, profiles, settings and their history in `waf-db` (every change is
  an audit event; never edited in place).
- Publishing writes a snapshot `{serial, issued_at, expires_at, key_id, apps, rules, settings}`
  signed with **Ed25519** to `waf-redis` key `waf:config:current` (threat model H1). The private key
  lives only in the panel's publish path (Docker secret); the gateway holds only the public key,
  baked into its image together with a `min_serial` — an internet-facing gateway must not hold a
  key that can sign configs. `serial` is a monotonic integer; snapshots are re-signed every 24 h and
  valid for 72 h.
- One gateway worker polls every 5 s; on a new snapshot it verifies the signature over the stored
  bytes, rejects `serial <= last accepted` or `< min_serial` or an expired snapshot (no downgrade by
  replaying an older valid config), validates (`rules.validate`, `apps.validate`,
  `deception.validate_profile`, plus floors: no public allowlist wider than /24 or /48, none covering
  RFC1918, ULA or `10.66.0.0/24`), compiles, and swaps the compiled config in a shared-dict
  generation counter. Redis ACLs: the gateway may only read `waf:config:*` and write
  `waf:events`/`waf:payload:*`/`waf:rep:*`; the panel is the only writer of `waf:config:*`. Needs
  an Ed25519 verifier in the image (`lua-resty-openssl`; to be confirmed for the pinned OpenResty). Invalid -> keep the previous config, log ERR, report
  `config_rejected` to the panel. Rules on disk remain the bootstrap if Redis is down.
- Events: the log phase queues events in a shared dict; the timer `XADD`s them to the Redis stream
  `waf:events` (`MAXLEN ~ 120000`, trimmed by `event-sink` below its oldest pending entry); `event-sink` moves them into `waf-db` (partitioned by day,
  retention **[owner]**, default 30 days, client IPs truncated after 7 days). The `waf_event`
  error-log line stays as the fallback. Sink lag and stream trimming are alerted on, and repeated
  identical events are aggregated, so a flood cannot quietly evict the evidence (threat model M7).

### 6.10 Event schema 2 (proposal)

`action` gains `deceive`, which changes the field's meaning, so this is **schema 2**; consumers accept
1 and 2 during the transition (`waf-event-schema.md` compatibility rule). New fields:

| Field | Type | Meaning |
|---|---|---|
| `app` | string | app id from `apps.json` (`default` for unknown hosts) |
| `would` | string | in monitor mode: what `deceive` mode would have done (`deceive` or `allow`) |
| `deception_profile` | string | profile used, when `action` is `deceive` |
| `reputation` | object | `{score, state}` before this request |
| `payload_ids` | array of string | payload-cache fingerprints for the matches (never the payload) |
| `country` | string | `CF-IPCountry` (two letters or `XX`) |
| `cf_ray` | string | `CF-Ray` for correlation with Cloudflare logs |
| `signals` | array of string | behaviour signals raised (`honeypot`, `canary`, `scanner`, `404-burst`, `ratelimit`) |

Still never in an event: header values, cookies, query strings, bodies, payload excerpts, tokens.
Standard, emitter (`event.lua`), validator (`EVENT_FIELDS`) and tests change together when this is
implemented (not in this change).

### 6.11 Failure behaviour

| Failure | Behaviour |
|---|---|
| waf-redis down | config: keep last good; reputation/payloads: node-local only; events: error-log line only |
| Shared dict full | reputation treated as clean, payload not cached, `store_error` logged (fail open) |
| Deception template error | fall back to `generic-200`; never proxy a request already judged `deceive` |
| Invalid config snapshot | rejected, previous kept, ERR + panel alert |
| Lua error in evaluate | pass (fail open), ERR, as today |

### 6.12 Performance budget

p99 added latency <= 2 ms at the access phase (excluding deliberate tarpit), one shared-dict read
for reputation, no Redis call in the request path, regexes compiled at load. Measure with
`aie bench` against a local stack only.

## 7. Panels

All panels: Flask + Jinja like the Delivery Hub (TOTP login, RBAC, CSRF + same-origin, CSP
`default-src 'self'`, audit log append-only, Fernet for secrets), reachable only through
`mgmt-gateway` on WireGuard. Design system: `infra/panels/design-system.md` (built on the Delivery
Hub tokens); mockup: `infra/panels/mockup/index.html`.

### 7.1 WAF panel (`waf-panel`)

| Page | Shows | Actions (MFA step-up = re-enter TOTP) |
|---|---|---|
| Overview | requests, actions by mode (allow/log/deceive), top rules, top suspicious IPs, decoys served, p99 WAF time, config version, fail-open count | - |
| Apps | per app: hosts, mode, limits, profile, upstream health | change mode **[step-up]**, edit limits |
| Rules | rule list, stage, hits, FP rate from benign fixtures | promote (needs reviewed_by) **[step-up]**, disable |
| Events | search by app, IP, rule, action, time; event detail | export CSV (redacted) |
| Suspicious IPs | reputation, state, signals timeline, country, decoys served | clear, allowlist **[step-up]**, export to Cloudflare list **[step-up, proposed]** |
| Payload cache | fingerprints, excerpts (escaped), count, rules, first/last seen | "start a rule from this" (opens a draft) |
| Deception | profiles, preview of each decoy, canaries issued and hits | edit profile (draft -> publish **[step-up]**) |
| Anti-DDoS | per-app limits, global under-attack switch, Cloudflare status | change **[step-up]** |
| Cloudflare | tunnel status, CF ranges/version, token scope, last export | rotate token **[step-up]** |
| Audit | every change with user, before/after | - |

Roles: `owner` (all), `operator` (read everything, draft changes, clear an IP), `viewer` (read),
and app-scoped variants (`viewer:hub`). Every change that **weakens** protection — mode down,
disabling or demoting a rule, raising limits, allowlisting, turning tarpit or inspection off,
Cloudflare actions — needs the owner role and a fresh step-up (TOTP within 5 minutes, the step
consumed as in ADR-013); tightening changes may be made by an operator (threat model M4). The
payload cache is owner-only by default.

### 7.2 Infrastructure admin (`infra-admin`)

| Page | Shows | Actions |
|---|---|---|
| Services | containers per plane, status, health, restarts, uptime, image tag (from `infra-status`) | restart an allow-listed service **[step-up, off by default]** |
| Resources | CPU, memory, pids per container vs limits | - |
| Networks | networks, members, published ports, drift from the design table | - |
| Deployments | running image tags vs repository tags, last deploy, rollback tag | none (owner runbook) |
| Backups | last backup per database, size, last restore test result | - |
| WireGuard | peers, last handshake, transfer (exporter runs only `wg show wg0 latest-handshakes` and `transfer` — never `dump` or `showconf`, which print the private key) | none (peer changes are an owner runbook) |
| Certificates | private CA and tunnel certificate expiry | - |
| Logs | recent logs per service, redacted, capped | - |
| Apps | onboarding requests for new containers (draft -> approved -> applied / cancelled) | create and approve **[owner + step-up]**; download the frozen bundle; mark applied/cancelled **[owner]** |

Implemented now: Services, Resources, Networks (published ports are not shown: `/v1/networks` does not
report them), Backups, WireGuard, Certificates, Apps. Deployments are covered by `infra/deploy/status.sh`
and Logs by Grafana/Loki (D9); neither has a panel page yet.

**App onboarding** ("attach new containers from the admin panel"). The panel never applies anything
(D1): it validates the request, renders a bundle at approval, freezes it in the database with its
SHA-256 and serves it as a deterministic zip. The owner applies it on the host through the deploy
runbook. Rules: app id `[a-z][a-z0-9]{1,7}` (Linux bridge names are capped at 15 characters), image
pinned by tag or digest (`latest` refused), port 1024-65535, at most 10 hosts (no `.internal`, no
wildcards), CPU 0.10-4.00, memory 64-4096 MiB, pids 32-1024, a required `public_paths` list (1-100
entries; clearing it later is a weakening change in the WAF panel). Subnets: slot n (1-59) uses
`172.30.(16+4n).0/24` for `app-<id>-public`, then +1 `data-<id>`, +2 `egress-<id>`, +3 `admin-<id>`.
Bundle: `infra/apps/<id>.override.yml` (hardened service, networks, limits, healthcheck, optional
`<id>-db`, no ports), `waf/apps/<id>.app.json` (mode `monitor`), `infra/gateway/upstreams.<id>.conf`,
`CHECKLIST.md`, `MANIFEST.txt`.

### 7.3 App admin panels

Each app keeps its own admin UI (the Delivery Hub panel on `web`). The public gateway never routes
admin paths; `mgmt-gateway` routes `<app>-admin.internal` to it. App admins log in to their own app as today.

## 8. WireGuard and host

| Item | Decision |
|---|---|
| Where | kernel WireGuard on the host (`wg-quick@wg0`), not in a container (no `NET_ADMIN` in Docker) |
| Addressing | `10.66.0.0/24`; server `10.66.0.1`; peers `10.66.0.10+` (owner laptop, phone, ops) |
| Client AllowedIPs | `10.66.0.1/32` (split tunnel: only the management plane goes through WireGuard) |
| Keys | generated on each client device; the server never holds a client private key; a peer added = owner runbook step with the public key and a per-peer PresharedKey |
| Host firewall (nftables, `inet` family so IPv6 is covered) | input: default drop; allow UDP 51820; allow `wg0` -> 22 and 443. Forward (threat model M1: Docker's DNAT to 10.66.0.1 goes through FORWARD, not INPUT): `chain fwd { type filter hook forward priority -10; ct direction original iifname != "wg0" ct original ip daddr 10.66.0.1 drop; }` (`ct direction original`, or replies leaving through the Docker bridge would be dropped); `rp_filter=1`; Docker `"userland-proxy": false` so `mgmt-gateway` sees the peer's 10.66.0.x address, then per-peer `allow` lines for `infra.internal` |
| Lost device | owner runbook: `wg set wg0 peer <pubkey> remove` and remove it from the config, bump that user's `session_version`, reset their authenticator (a phone holds both the WireGuard key and TOTP). Peers without a handshake for 30 days are reviewed; each peer has a PresharedKey |
| WireGuard endpoint | not published in DNS (a UDP flood there bypasses Cloudflare) |
| SSH | `ListenAddress 10.66.0.1`, keys only |
| Docker start order | `wg0` up before Docker so the `10.66.0.1:443` bind succeeds (`After=wg-quick@wg0` drop-in) |
| More hosts later | WireGuard mesh between nodes for the WAF control plane (ADR needed) |

## 9. Rollout (owner executes; agents prepare and verify locally)

| Phase | Steps | Gate to continue | Rollback |
|---|---|---|---|
| 0 Host | backup (`scripts/backup.sh`), nftables, WireGuard, SSH on wg0 | owner reaches SSH over WireGuard only | console access, restore firewall file |
| 1 Edge | cloudflared tunnel -> current WAF overlay (monitor), remove public ports | site works through CF, `CF-Connecting-IP` logged correctly | DNS back to previous origin |
| 2 Networks | apply segmented networks for hub | `aie compose audit` clean, smoke checks green | previous compose file |
| 3 WAF control | waf-redis, waf-db, event-sink; gateway pushes events | events visible, no added p99 > 2 ms | disable the push timer (env flag) |
| 4 Panels | mgmt-gateway (mTLS), waf-panel, waf-publisher, infra-admin (restarts with step-up, D2) | panels reachable only over WireGuard (tested from outside: closed) | stop management services |
| 5 Deception shadow | apps stay `monitor`; events carry `would` | 7-day soak: `would=deceive` reviewed, false positives fixed | - |
| 6 Deceive scanners | honeypot/scanner/canary signals deceive (validated rules only) | no legitimate user hit in 7 days | app mode back to `monitor` (one click) |
| 7 Deceive per app | app mode `deceive` per app, one at a time **[owner]** | KPIs: decoys served, FP reports = 0 | mode back to `monitor` |
| 8 Next app | add `app-<n>` + registry entry using `docker-service-onboarding` | same gates | remove the registry entry |

Every phase: `aie compose audit --validate`, `aie config audit --fail-on high`, `aie test all`,
smoke checks (`/healthz`, `/readyz`, `/waf-health`, login page), and the `infrastructure-deployment-review`
workflow before the owner runs it.

## 10. Who builds what (agents and skills)

| Work | Agent | Skills |
|---|---|---|
| Orchestration, this document, ADRs, event schema 2 | main session (PM role) | `waf-architecture`, `waf-event-schema`, `docker-architecture`, `docker-deployment` |
| Compose skeleton, networks, WireGuard, Cloudflare tunnel, mgmt gateway config | `infrastructure-architect` | `docker-architecture`, `docker-compose`, `docker-hardening`, `network-segmentation`, `cloudflare-origin-security`, `trusted-proxy-configuration` |
| Lua modules apps, deception, reputation, payload_cache + tests | `lua-engineer` | `lua-development`, `lua-security`, `lua-unit-testing`, `honeypot-design`, `risk-scoring` |
| Rules and fixtures for the new categories | `waf-rules-engineer` | `waf-rule-development`, `attack-pattern-classification`, `false-positive-analysis`, `honeypot-design` |
| Threat model of the design | `security-architect` | `threat-modeling`, `access-control`, `secrets-management`, `network-security` |
| Panel design system and mockup | main session | `design-system`, `design`, `ui-ux-pro-max` |
| Final review | `infra-security-reviewer` | `waf-security-review`, `docker-security-audit`, `owasp-review` |
| Later: panels implementation | `backend-engineer` + `frontend-engineer` (new `panels/` scope) | Delivery Hub conventions |
| Later: wiring modules into `core`/`ngx_adapter`, event schema 2 | `openresty-engineer`, `lua-engineer`, `observability-engineer` | `openresty-lua-phases`, `shared-dictionaries`, `waf-event-schema` |

## 11. Risks and owner decisions

**Owner decisions taken 2026-12-07** (binding; details and interfaces in `INFRA_V2_CONTRACTS.md` section 0):
socket-proxy exception granted for `infra-status` (D1); restarts allowed with owner + step-up from an
allow-list (D2); panels behind WireGuard + mTLS client certificates + TOTP (D3); Ed25519-signed config
with a separate `waf-publisher` service as the only holder of the signing key (D4); retention 30 days
events / 7 days payloads and full IPs (D5); Cloudflare export manual CSV only, `cf-exporter` removed
(D6); charts in the WAF panel, no Grafana (D7, replaced by D9); LFI decoy is a plain 404 (D8).

**Owner decisions taken 2026-12-08:** Prometheus + Alertmanager + Loki + Grafana on the management
plane, reachable only as `grafana.internal` through `mgmt-gateway` mTLS, with no Docker socket for
monitoring (container metrics from `infra-status` `/metrics`, host metrics from node-exporter, logs
from the host journal) and alerts to the owner's Telegram (D9, replaces D7; WAF panel charts stay);
restic to S3-compatible storage (D10); push deployments from GitHub Actions with a manually approved
`production` environment and automatic rollback (D11); domain placeholder `PUBLIC_HOST` (D12). The
table below keeps the original defaults for reference.

| # | Item | Default in this design |
|---|---|---|
| 1 | Deception instead of blocking: an exploit for a bug the WAF misses still reaches the app; deception only helps for what is detected | keep fixing apps; deception is not a patch |
| 2 | Shadow decoys for shared IPs (CGNAT) can hit real users | decay + TTL + one-click clear; `confirmed` only from strong signals |
| 3 | Payload cache stores attacker-controlled text and possibly victim data from false positives | redaction, 256 B, 30-day TTL, escaped display, owner-only by default |
| 4 | Panel restarts through the socket proxy | off by default |
| 5 | Cloudflare list export | proposed, per-push owner action |
| 6 | Tunnel vs published 443 with CF ranges | tunnel |
| 7 | `fake-passwd` decoy for LFI | off (404 decoy) until the owner opts in |
| 8 | Event and payload retention | 30 days |
| 9 | Single host | accepted; HA needs a new ADR |

## 12. Threat model (security-architect, 2026-12-07)

Findings folded into the sections above: C1 socket proxy -> `infra-status` sidecar (2.1); C2 public
gateway reaching admin UIs -> `app-<n>-public` / `admin-<n>` split (2.2); C3 real-IP collapse ->
pinned `/32`, missing-header guard, IPv6 /64 (4, 5); H1 config downgrade -> Ed25519, monotonic
serial, expiry, Redis ACLs (6.9); H2 stored XSS/log injection -> escaping rules for every attacker
field, CSP, CSV, dead-letter (6.7); H3 reputation poisoning -> `Sec-Fetch-Site`, two signal classes
(6.6); H4 decoys on transactions -> `never_deceive` (3); H5 private CA -> name-constrained offline
CA, `.internal` (3); H6 tunnel token -> Docker secret, connector alert (5); M1 FORWARD-chain rule,
userland proxy (8); M2 WireGuard key lifecycle (8); M3 tarpit counters (6.4); M4 step-up for
weakening changes (7.1); M5 canaries (6.4); M6 topology (cf-exporter, infra-admin on waf-control,
Grafana read-only role on aggregate views, no Redis access); M7 evidence eviction (6.9); L1 data
minimisation (6.7, 6.9). Accepted: L2 — a determined attacker can tell decoys apart (random paths
answering 200); deception raises cost, it does not hide the WAF from everyone.

Additional owner decisions from the threat model: whether panel restarts exist at all; Ed25519
instead of HMAC; `never_deceive` paths per app; the two-class rule for `confirmed`; `.internal` names
and an offline name-constrained CA; IP retention (7 days) vs events (30 days); `cf-exporter`;
Grafana in or out. `waf-architecture.md` (non-goal "honeypots only score and log") and the
`honeypot-design` skill ("respond like a normal 404") change only when ADR-015 is implemented.

### 12.1 Final security review (infra-security-reviewer, 2026-12-07)

No critical or high findings. Fixed in this change: payload-cache excerpts of secret-named
arguments/headers are no longer stored and redaction is case-insensitive (excerpts are lowercased);
a canary in a URL no longer confirms a client (only credential positions do); `limit_req`/`limit_conn`
log at `info` so throttled `/d/<token>` request lines stay out of the error log; low-severity
redaction gaps, IPv4-mapped IPv6 keys, decoy template escaping, dot-segment paths and cfg validation.
Still open: the gateway's stderr can contain request lines on upstream errors (treat it as sensitive,
never ship it unfiltered); one database role per service instead of the shared `waf-db` superuser
(TODO in `infra/compose.yml`); WAF-1901 matches parameters ending in `url` and the prompt-injection
rules run for every app until the engine gets `arg:NAME` and a per-rule `apps` filter (all are
experimental, so monitor-only).

### 12.2 Exception requested: Docker socket mount

`docker-infrastructure.md` §2.4 says the Docker socket is **never** mounted. `socket-proxy` mounts it
read-only so that `infra-status` can show container state; `aie compose audit infra/compose.yml`
reports this as its one critical finding. **[owner]** either grants a written exception (scope:
`socket-proxy` only, read-only mount, reachable only from `infra-status` on the internal `socket`
network) or drops live container state from `infra-admin` (it then shows only what the event and
health pipeline reports). Until then the infra compose file is not part of the CI audit set.

## 13. What exists after this change

| Item | Status |
|---|---|
| This design, ADR-014..017 | written |
| `infra/` compose skeleton, WireGuard/Cloudflare/mgmt-gateway examples | see `infra/README.md` for status |
| `waf.apps`, `waf.deception`, `waf.reputation`, `waf.payload_cache` | see `waf/README.md` status table; **not wired** into `core`/`ngx_adapter` |
| New rules and fixtures | `experimental`, scored in tests only |
| Panel design system and mockup | written; panels themselves not implemented |
| Event schema 2 | proposed only |
