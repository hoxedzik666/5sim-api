# WAF gateway (OpenResty + Lua)

A small, dependency-free Lua WAF that runs in OpenResty in front of the public shop. It **starts in
monitor mode**: it scores and logs, it does not block. Design and rules: 
`ai-engineering/canonical/standards/waf-architecture.md`; event format:
`ai-engineering/canonical/standards/waf-event-schema.md`.

```
lua/waf/       engine (pure Lua 5.1/LuaJIT) + ngx_adapter.lua (the only ngx code)
rules/         core.json - ruleset schema 1 (all rules ship as stage: experimental)
fixtures/      attacks.json / benign.json - synthetic, harmless regression cases
tests/         run.lua + test_*.lua (luajit waf/tests/run.lua)
tools/         validate.lua, score.lua (used by `aie waf ...`)
conf/          nginx.conf, waf.conf (server + proxy), realip.conf (trusted proxies)
docker/        Dockerfile (test stage runs the suite), compose.waf.yml (hardened overlay)
```

## Work on it

```bash
luajit waf/tests/run.lua                                   # or: python3 ai-engineering/bin/aie test lua
python3 ai-engineering/bin/aie waf rules-validate waf/rules/core.json
python3 ai-engineering/bin/aie waf score-test              # attack fixtures hit exactly their rules, benign none
python3 ai-engineering/bin/aie waf analyze sample.json     # explain one request
python3 ai-engineering/bin/aie nginx lint waf/conf/nginx.conf
```

New or changed rules follow the `waf-new-rule` workflow: `stage: experimental` first, fixtures,
score test, false-positive report, review, and promotion to `validated` only with the owner's
approval (`reviewed_by`).

## Run it locally (needs Docker)

```bash
docker compose -f docker-compose.yml -f waf/docker/compose.waf.yml config --quiet   # validate
docker compose -f docker-compose.yml -f waf/docker/compose.waf.yml up -d --build waf
curl -s 127.0.0.1:8080/waf-health
docker compose logs waf | grep waf_event                  # or: aie docker logs <container> | aie waf events
```

`WAF_MODE` is `monitor` (default), `challenge` (block becomes HTTP 429 + Retry-After - a placeholder
until a challenge provider is chosen in an ADR) or `enforce` (403 for block). Only `validated` rules
count toward challenge or block in any mode. Switching away from monitor is an owner decision
(`operational-readiness` skill).

## Status

| Part | Status |
|---|---|
| Engine, rules, fixtures, Lua unit tests (LuaJIT and Lua 5.1) | implemented and tested |
| nginx config | statically linted (`aie nginx lint`); `openresty -t` not run here (no OpenResty) |
| Docker image and overlay | written and audited statically; not built here (no Docker daemon); base image tag unverified |
| Regex operator | works only in OpenResty (`ngx.re`); reported as skipped offline |
| Challenge provider, admin API, control plane, metrics exporter | proposed, not implemented |
| `waf.apps`, `waf.deception`, `waf.reputation`, `waf.payload_cache` (infra v2) | implemented as pure modules with unit tests (LuaJIT and Lua 5.1); **not wired** into `core`/`ngx_adapter` yet - integration points in `.docs/architecture/INFRA_V2.md` |
| Rules for scanners, expansion (Exim/Log4j), open redirect, prompt injection (WAF-1003..2002) | `experimental`, covered by attack and benign fixtures; engine gaps: no `arg:NAME` target, no per-rule `apps` filter, non-standard methods rejected by fixture validation |

## Residual risks (open, for the owner)

- `upstream shop_backend { server shop:5000; }` resolves `shop` once at startup; if the container's
  address changes, reload the gateway (or add a `resolver 127.0.0.11` with a variable upstream).
- `realip.conf` trusts all of `172.16.0.0/12` and `10.0.0.0/8`; pin it to the gateway's actual Docker
  subnet so another container on a wide range cannot spoof `X-Forwarded-For`.
- The Compose network is still flat and the shop port is still published directly; until the shop is
  reachable only through the WAF, the WAF can be bypassed (see `docker-infrastructure.md`).
- Inspection limits: 100 query args, 60 headers, 200 values per target, 8 KB per value
  (`waf-architecture.md` section 6).
- `aie` resolves external binaries (`docker`, `luajit`, `openresty`) through `PATH`; run it from a
  trusted shell environment.

