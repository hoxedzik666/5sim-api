# Standard: WAF architecture

Status: **binding** for everything under `waf/`. Owner of this file: `waf-architect`.
The code in `waf/lua/waf/` is the source of truth; when this standard and the code disagree, report
the drift and fix one of them in the same change.

## 1. Goals and non-goals

- Detect and score hostile HTTP traffic in front of the project's Docker services (5sim-api first),
  log it in a stable, privacy-safe event format, and only then - after review - challenge or block.
- Availability first: the WAF **fails open** (passes the request and logs at ERR) when it cannot decide.
- Defensive only: no counter-attacks, no traffic to clients or third parties, honeypots are
  detection paths that score and log, nothing more.
- Non-goals: bot management, DDoS absorption (Cloudflare's job), body inspection by default.

## 2. Request path

```
client -> Cloudflare -> origin gateway -> WAF (OpenResty)
                                           realip.conf     set $remote_addr from trusted proxies only
                                           access_by_lua   ngx_adapter.access -> core.evaluate
                                           proxy_pass      upstream shop_backend (keepalive)
                                           log_by_lua      ngx_adapter.log -> waf_event (WARN)
                                        -> upstream (Delivery Hub)
```

## 3. Modules and dependency direction

`ngx_adapter -> core -> {rules, inspectors, normalize, detectors, scoring, ratelimit} ; core/adapter -> event`
Nothing points back to the adapter. Only `ngx_adapter.lua` may use `ngx.*`.

| Module | Responsibility | Interface |
|---|---|---|
| `core` | load a ruleset, evaluate one request | `load(decoded) -> compiled | nil, errs`; `evaluate(request, compiled, opts) -> decision` |
| `rules` | schema validation and compilation | `validate(rule) -> ok, errs`; `compile(ruleset)` |
| `inspectors` | extract target values (args, uri, path, method, headers, header:NAME, body) | `collect(request, target) -> {strings}` bounded by `MAX_VALUES` (200); sensitive headers (authorization, cookie, proxy-authorization) excluded from `headers` |
| `normalize` | pure transforms | `apply(value, transforms)`; inputs truncated to `MAX_LEN` (8192); `urldecode_multi` at most 3 rounds |
| `detectors` | operators | contains, contains_any, equals, starts_with, pattern (Lua pattern via pcall), regex (ngx.re only - reported as skipped elsewhere) |
| `scoring` | aggregation and the mode decision | `aggregate`, `recommend`, `action` |
| `ratelimit` | per-client counters and behaviour bonus | store with `incr(key, value, init, init_ttl)` and `get(key)`; nil from the store = allow (fail-open) |
| `event` | WAF event schemas 1 and 2 | `build(request, decision, ctx)`; see `waf-event-schema.md` |
| `ngx_adapter` | ngx glue: init, access, log | the only module with `ngx.*`; if `ngx.req.get_uri_args(100)` reports `truncated`, it also passes the raw query string as `args_overflow` for inspection |
| `json` | dependency-free JSON for tools/tests | `decode` never throws |

New modules follow `lua-modular-architecture`: one job, documented interface at the top of the file,
side effects injected, own test suite registered in `waf/tests/run.lua`.

## 4. Rules (schema 1)

A ruleset (`waf/rules/*.json`) has `schema`, `version`, `thresholds {challenge, block}`,
`category_caps`, `behavior {window, flagged, score}` and `rules`. Each rule:

| Field | Rule |
|---|---|
| `id` | `WAF-NNNN`, unique, never reused |
| `version` | integer, bump on every change |
| `stage` | `experimental` (score counts only in `score_total`), `validated` (can challenge/block), `disabled` |
| `category` | sqli, xss, traversal, rce, lfi, scanner, honeypot, protocol, ... |
| `targets`, `transforms`, `operator`, `values`/`value`, `score` (1-100), `description`, `tags` | validated by `rules.validate` and `aie waf rules-validate` |
| `reviewed_by` | required before a rule is `validated` |

Lifecycle (policy section 4): new or changed rules ship `experimental`; promotion needs attack and
benign fixtures, a clean `aie waf score-test` and `aie waf fp-report`, a monitor-mode soak and the
owner's approval recorded in `reviewed_by`.

## 5. Scoring and modes

- `score_total` = sum of all matched rules (analysis only).
- `score` = validated matches summed per category, each category capped by `category_caps`, plus the
  behaviour bonus (`behavior.score` once a client was flagged `behavior.flagged` times within
  `behavior.window` seconds).
- `recommend`: `score >= block` -> block; `>= challenge` -> challenge; else allow (current 20 / 10).
- Rate limit over `ratelimit.limit` per `window` turns allow into challenge.

| Mode (`WAF_MODE`) | Effect |
|---|---|
| `monitor` (default) | never interferes; a non-allow recommendation becomes action `log` |
| `challenge` | block is downgraded to challenge (currently HTTP 429 + Retry-After placeholder; a challenge provider needs an ADR) |
| `enforce` | the recommendation is applied (403 for block) |

Mode changes away from `monitor` are owner decisions (`operational-readiness`).

## 6. Failure behaviour

| Failure | Behaviour |
|---|---|
| Invalid ruleset at startup | `init_by_lua` raises; OpenResty does not start (loud failure, caught by healthcheck/CI `aie waf rules-validate`) |
| Ruleset missing at request time | pass, `waf: ruleset not loaded` at ERR |
| Lua error in evaluate | pass, `waf: evaluation error` at ERR |
| Shared dict full / nil | count treated as allowed; the decision carries `store_error` and the adapter logs it at ERR |
| Invalid `WAF_MODE` or a regex rule that does not compile | `init_by_lua` raises; OpenResty does not start |

### Inspection limits (known blind spots)

The adapter parses the first 100 query arguments and 60 headers (`ngx_adapter.lua`). If query parsing
reports truncation, the `args` target also inspects the raw query string as one bounded extra value
(`args_overflow`); its name and contents are never stored in payload excerpts. The inspector collects
at most 200 ordinary values per target (`inspectors.lua`), plus that overflow value, and splits bodies
into overlapping 8 KB windows up to the configured body limit. Other values are truncated to 8 KB
before transforms (`normalize.lua`). Inputs beyond the adapter's request-size limits remain the
upstream's responsibility. Raise limits only with a benchmark (`waf-performance-review`).

## 7. Performance budget

Target: the WAF adds at most 2 ms at p99 over the direct upstream on the local stack for typical
requests (verify with `aie bench`; record numbers in the change report). Body inspection is off by
default (`inspect_body=false`, `max_body` 64 KiB when on).

## 8. Verification for any WAF change

`aie test lua` - `aie lua check waf/lua --fail-on medium` - `aie waf rules-validate waf/rules/core.json`
- `aie waf score-test` - `aie nginx lint waf/conf/nginx.conf --fail-on medium`; build
`waf/docker/Dockerfile` where Docker is available (its test stage runs the Lua suite).
