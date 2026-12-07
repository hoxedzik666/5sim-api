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
