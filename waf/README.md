# WAF gateway (OpenResty + Lua)

A small, dependency-free Lua WAF that runs in OpenResty in front of the public apps (WAF v2: one
generic public server, routing by app from `apps.json` or a signed config snapshot). It **starts in
monitor mode**: it scores and logs, it does not block. Design: `.docs/architecture/INFRA_V2.md`,
interfaces: `.docs/architecture/INFRA_V2_CONTRACTS.md`. Design and rules: 
`ai-engineering/canonical/standards/waf-architecture.md`; event format:
`ai-engineering/canonical/standards/waf-event-schema.md`.

```
lua/waf/       engine (pure Lua 5.1/LuaJIT): pipeline, config, apps, deception, reputation, ...
               ngx_adapter.lua (the only ngx code), ngx_redis.lua + adapter_util.lua (adapter helpers)
rules/         core.json - ruleset schema 1 (all rules ship as stage: experimental)
apps/          apps.example.json - app registry; the image default /etc/openresty/waf/apps/apps.json
keys/          Ed25519 PUBLIC keys (<key_id>.pub) + min_serial for signed snapshots (keys/README.md)
fixtures/      attacks.json / benign.json - synthetic, harmless regression cases
tests/         run.lua + test_*.lua (luajit waf/tests/run.lua)
tools/         validate.lua, score.lua (used by `aie waf ...`)
conf/          nginx.conf (http, shared dicts, init), waf.conf (limits, upstreams, health server),
               public.conf (the generic public server), realip.conf (CF-Connecting-IP from cloudflared)
docker/        Dockerfile (test stage: Lua suite, Ed25519 check, openresty -t + start), check_ed25519.lua,
               compose.waf.yml (v1 overlay)
```

## Work on it

```bash
luajit waf/tests/run.lua                                   # or: python3 ai-engineering/bin/aie test lua
python3 ai-engineering/bin/aie waf rules-validate waf/rules/core.json
python3 ai-engineering/bin/aie waf score-test              # attack fixtures hit exactly their rules, benign none
python3 ai-engineering/bin/aie waf analyze sample.json     # explain one request
python3 ai-engineering/bin/aie nginx lint waf/conf/nginx.conf --fail-on medium
luajit waf/docker/check_ed25519.lua                        # libcrypto with Ed25519 usable here?
```

## How a request is handled (waf.ngx_adapter)

| Phase | What happens |
|---|---|
| init (master) | ruleset, `apps.json`, `keys/keys.list` + `<key_id>.pub`, `min_serial`, `WAF_MODE` and the Redis password file are read once; the bootstrap config is compiled and every regex checked. Any error stops startup (`waf: invalid ...`) |
| init_worker | config sync timer (1 s) in every worker; worker 0 also runs the Redis timer (1 s): flush the event and payload queues, every 5 s `GET waf:config:current`, verify Ed25519, check serial/expiry/upstreams, swap (`waf: config_accepted serial=N` / `waf: config_rejected <reason>`) |
| access | request table (lowercase headers, `cf` country/ray only from the trusted proxy), `ip_untrusted` when real-IP did not apply, `pipeline.decide` (on error `pipeline.fallback`: fail open, unknown host and deny paths still decoyed). Proxy -> `$waf_upstream`; otherwise the decoy, 403 or honest 429 is written by Lua after a bounded tarpit (global 50, 2 per client). Per-app `body_kb` from Content-Length -> 413 |
| log | tarpit slot released (also on client abort), 404-burst observation, schema 2 event -> `waf_queue` -> `waf:events`; payload fingerprints -> `waf:payloads` (at most once a minute per id). Without Redis (or while it is down, or the queue is full) the event is written as `waf_event {json}` at WARN, rate-limited |

Shared dicts (all declared in `nginx.conf`): `waf_ratelimit`, `waf_behavior`, `waf_reputation`,
`waf_payloads`, `waf_canaries`, `waf_tarpit`, `waf_config` (accepted envelope, generation, Redis
state), `waf_queue` (event and payload queues). Error-log signatures to search for: `waf: invalid`,
`waf: config_rejected`, `waf: config_accepted`, `waf: redis_error`, `waf: store_error`,
`waf: ip_untrusted`, `waf: evaluation_error`, `waf: events_dropped`, `waf_event `.

Environment (contract section 2): `WAF_MODE` (monitor, deceive, challenge, enforce; default monitor),
`WAF_REDIS_HOST` (empty = no Redis: events only in the error log), `WAF_REDIS_PORT` (6379),
`WAF_REDIS_USER` (gateway), `WAF_REDIS_PASSWORD_FILE` (read once at start, must be readable by uid 65534).

New or changed rules follow the `waf-new-rule` workflow: `stage: experimental` first, fixtures,
score test, false-positive report, review, and promotion to `validated` only with the owner's
approval (`reviewed_by`).

## Run it locally (needs Docker)

The main stack (root `docker-compose.yml`, infrastructure v2, see `infra/README.md` "Local install")
runs this image as `waf-gateway` in front of the shop and as `mgmt-gateway` in front of the panels:

```bash
docker compose config --quiet                             # validate (after bash infra/local/bootstrap.sh)
docker compose build waf-gateway && docker compose up -d waf-gateway mgmt-gateway
docker compose ps waf-gateway mgmt-gateway                # healthy = /waf-health answers inside
docker compose logs waf-gateway | grep waf_event          # or: aie docker logs <container> | aie waf events
```

`waf/docker/compose.waf.yml` is the overlay for the legacy v1 stack only
(`docker compose --project-directory . -f infra/legacy/docker-compose.v1.yml -f waf/docker/compose.waf.yml ...`).

`WAF_MODE` is `monitor` (default), `deceive` (decoys instead of blocks, INFRA_V2 6.3), `challenge`
(block becomes HTTP 429 + Retry-After - a placeholder until a challenge provider is chosen in an ADR)
or `enforce` (403 for block); an app's `mode` in `apps.json` overrides it. An app's `plane`
(`public` default, or `management`) says which gateway serves it: this public gateway compiles only
public apps, `mgmt-gateway` (`infra/mgmt/nginx.conf`, behind mTLS) only management apps (ADR-018). Only `validated` rules
change the route or action in any mode. Switching away from monitor is an owner decision
(`operational-readiness` skill).

## Status

| Part | Status |
|---|---|
| Engine, rules, fixtures, Lua unit tests (LuaJIT and Lua 5.1) | implemented and tested |
| nginx config | `aie nginx lint` clean; `nginx -t` and a local smoke test run on Ubuntu nginx 1.24 + lua-nginx-module 0.10.26 (not the pinned OpenResty 1.27.1.2: openresty.org was not reachable); the image's test stage runs `openresty -t` and a real start |
| Docker image and overlay | written and audited statically; not built here (no Docker daemon); base image tag unverified |
| Regex operator | works only in OpenResty (`ngx.re`); reported as skipped offline |
| Challenge provider, admin API, control plane, metrics exporter | proposed, not implemented |
| WAF v2 pipeline (`waf.pipeline`, `apps`, `deception`, `reputation`, `payload_cache`, `config`, `ed25519`) | pure modules with unit tests; **wired** through `ngx_adapter` (signed snapshots from waf-redis, events to `waf:events`) |
| `public_paths` | **enforced** allow-list (`waf.apps.path_public`): on a known host, a path outside a non-empty list gets the 404 decoy in every mode (entry `/` = root only, trailing `/` = prefix, otherwise exact); an empty list means no restriction. `/readyz` stays internal. A new public Hub route must be added to the list |
| Rules for scanners, expansion (Exim/Log4j), open redirect, prompt injection (WAF-1003..2002) | `experimental`, covered by attack and benign fixtures; engine gaps: no `arg:NAME` target, no per-rule `apps` filter, non-standard methods rejected by fixture validation |

## Residual risks (open, for the owner)

- `upstream hub_shop { server shop:5000; }` resolves `shop` once at startup; if the container's
  address changes, reload the gateway.
- `realip.conf` trusts only cloudflared (172.30.0.10, `CF-Connecting-IP`). The v1 overlay
  (`compose.waf.yml`, an origin gateway sending `X-Forwarded-For`) therefore sees every client as
  `ip_untrusted` (rules still run; no reputation or per-client rate limit).
- The Compose network is still flat and the shop port is still published directly; until the shop is
  reachable only through the WAF, the WAF can be bypassed (see `docker-infrastructure.md`).
- Inspection limits: first 100 parsed query args plus the raw query string if nginx reports truncation,
  60 headers, 200 ordinary values per target, 8 KB per value, and overlapping body windows up to the
  per-app body limit (`waf-architecture.md` section 6). Overflow query text is inspected but never
  retained as a payload excerpt.
- `aie` resolves external binaries (`docker`, `luajit`, `openresty`) through `PATH`; run it from a
  trusted shell environment.

