# Standard: WAF event schema (versions 1 and 2)

Status: **binding**. Emitted by `waf/lua/waf/event.lua` (`ngx_adapter.log`), validated by
`aie waf events` (`ai-engineering/aie/tools/waf_cli.py`, `EVENT_FIELDS`). Owner: `observability-engineer`.
Change the standard, the emitter, the validator and their tests in the same change.

Schema 2 (infra v2: per-app modes, deception, reputation; `INFRA_V2.md` 6.10, contract
`INFRA_V2_CONTRACTS.md` section 8) is emitted for decisions made by `waf.pipeline`. Schema 1 is still
emitted for plain `waf.core.evaluate` decisions (the single-app adapter) and both are accepted by
every consumer during the transition.

## Transport

One event per inspected request that matched at least one rule or was rate limited, written in the
log phase to the nginx error log at WARN as:

```
... [warn] ... waf_event {"schema":2, ...}
```

The prefix `waf_event ` is stable; parsers search for it. Events are also accepted as plain JSON lines.
In infra v2 the same JSON goes to the Redis stream `waf:events` (field `e`); the error-log line stays
as the fallback.

## Fields

| Field | Type | Meaning |
|---|---|---|
| `schema` | int | `1` or `2` |
| `ts` | number | `ngx.now()` (seconds, ms fraction) |
| `request_id` | string | `$request_id`, also in the access log and forwarded upstream |
| `client_ip` | string | `$remote_addr` after real-IP resolution (personal data - see retention) |
| `host` | string | `$host` |
| `method` | string | request method |
| `path` | string | URI **without** query string or fragment, at most 512 characters |
| `mode` | string | schema 1: monitor, challenge, enforce; schema 2: monitor, deceive, challenge, enforce (the app's mode, or `WAF_MODE` for apps without one) |
| `action` | string | allow, log, challenge, block - what the WAF did (`log` = monitor mode would have acted); schema 2 adds `deceive` (a decoy or the 404 for unknown hosts and `deny_paths` was served) and uses `challenge` also for honest 429 answers (rate limit, `never_deceive` paths) |
| `recommended` | string | allow, challenge, block - what the score recommends |
| `score` | number | enforceable score (validated rules, caps, behaviour bonus) |
| `score_total` | number | all matched rules including experimental |
| `ruleset_version` | string | ruleset `version` |
| `ratelimited` | bool | rate limit exceeded |
| `skipped` | array of string | rule ids not evaluated (for example regex outside OpenResty) |
| `matches` | array of objects | `{id, category, score, stage, target}` per matched rule |
| `status` | int | response status (added by the adapter in the log phase) |

Schema 2 adds (all keep the rules below: identifiers and fixed vocabularies only):

| Field | Type | Meaning |
|---|---|---|
| `app` | string | app id from `apps.json`; `default` for an unknown `Host` |
| `reputation` | object | `{score, state}` of the client **before** this request; state clean, watch, suspicious, confirmed |
| `payload_ids` | array of string | payload-cache fingerprints (8 lowercase hex characters, at most 16) - never the payload |
| `country` | string | `CF-IPCountry`: two uppercase letters, `T1` (Tor) or `XX` for missing/other values |
| `signals` | array of string | unique values from honeypot, canary, scanner, 404-burst, ratelimit |
| `would` | string | optional, only in monitor mode: what deceive mode would have done (allow, deceive, challenge) |
| `deception_profile` | string | optional, only when `action` is `deceive`: decoy profile name |
| `cf_ray` | string | optional: `CF-Ray` when it is 1-64 characters of `[A-Za-z0-9-]` |

`host` is cut to 255 and `method` to 32 bytes by the emitter (both are attacker-controlled).

## Never in an event

Header values, cookies, Authorization, query strings, request or response bodies, matched values or
payload excerpts, tokens, session strings, argument or header names. `aie waf events` flags events
with a `?` in `path`, unknown fields, or schema 2 values outside the vocabularies above. Delivery Hub
one-time-link paths are redacted after checking the raw path and up to three percent-decoded readings,
so encoded route names or separators that Werkzeug resolves to `/d/<token>` cannot expose the token.

## Compatibility

- Adding an optional field: allowed in schema 1 after updating this table and `EVENT_FIELDS`.
- Removing, renaming or changing the meaning of a field: new `schema` number; consumers must accept
  both during the transition. Schema 2 exists because `action` gained `deceive`; consumers (event-sink,
  panels, `aie waf events`) accept 1 and 2 until the single-app adapter is retired.

## Retention

Events contain client IPs. Keep them only as long as the owner's log retention allows and never ship
them to third parties without the owner's decision. Infra v2 (decision D5): events 30 days in `waf-db`,
full client IPs 7 days (then IPv4 /24, IPv6 /48).

## Examples

Schema 2 (monitor mode, scanner signal):

```json
{"schema":2,"ts":1765090000.123,"request_id":"5f2c...","client_ip":"198.51.100.10","host":"shop.example",
 "method":"GET","path":"/products","mode":"monitor","action":"log","would":"deceive","recommended":"block",
 "score":20,"score_total":25,"ruleset_version":"2026.12.07-2","ratelimited":false,"skipped":[],
 "matches":[{"id":"WAF-1001","category":"sqli","score":20,"stage":"validated","target":"args"}],
 "app":"hub","reputation":{"score":40,"state":"watch"},"payload_ids":["91977be4"],"country":"PL",
 "cf_ray":"8c1f2e3d4a5b6c7d-WAW","signals":["scanner"],"status":200}
```

Schema 1:

```json
{"schema":1,"ts":1765090000.123,"request_id":"5f2c...","client_ip":"198.51.100.10","host":"shop.example",
 "method":"GET","path":"/products","mode":"monitor","action":"allow","recommended":"allow","score":0,
 "score_total":10,"ruleset_version":"2026.12.07-1","ratelimited":false,"skipped":[],
 "matches":[{"id":"WAF-1001","category":"sqli","score":10,"stage":"experimental","target":"args"}],"status":200}
```
