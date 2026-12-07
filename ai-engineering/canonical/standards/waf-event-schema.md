# Standard: WAF event schema (version 1)

Status: **binding**. Emitted by `waf/lua/waf/event.lua` (`ngx_adapter.log`), validated by
`aie waf events` (`ai-engineering/aie/tools/waf_cli.py`, `EVENT_FIELDS`). Owner: `observability-engineer`.
Change the standard, the emitter, the validator and their tests in the same change.

## Transport

One event per inspected request that matched at least one rule or was rate limited, written in the
log phase to the nginx error log at WARN as:

```
... [warn] ... waf_event {"schema":1, ...}
```

The prefix `waf_event ` is stable; parsers search for it. Events are also accepted as plain JSON lines.

## Fields

| Field | Type | Meaning |
|---|---|---|
| `schema` | int | always `1` for this version |
| `ts` | number | `ngx.now()` (seconds, ms fraction) |
| `request_id` | string | `$request_id`, also in the access log and forwarded upstream |
| `client_ip` | string | `$remote_addr` after real-IP resolution (personal data - see retention) |
| `host` | string | `$host` |
| `method` | string | request method |
| `path` | string | URI **without** query string or fragment, at most 512 characters |
| `mode` | string | monitor, challenge, enforce |
| `action` | string | allow, log, challenge, block - what the WAF did (`log` = monitor mode would have challenged or blocked) |
| `recommended` | string | allow, challenge, block - what the score recommends |
| `score` | number | enforceable score (validated rules, caps, behaviour bonus) |
| `score_total` | number | all matched rules including experimental |
| `ruleset_version` | string | ruleset `version` |
| `ratelimited` | bool | rate limit exceeded |
| `skipped` | array of string | rule ids not evaluated (for example regex outside OpenResty) |
| `matches` | array of objects | `{id, category, score, stage, target}` per matched rule |
| `status` | int | response status (added by the adapter in the log phase) |

## Never in an event

Header values, cookies, Authorization, query strings, request or response bodies, matched values or
payload excerpts, tokens, session strings. `aie waf events` flags events with a `?` in `path` or with
unknown fields.

## Compatibility

- Adding an optional field: allowed in schema 1 after updating this table and `EVENT_FIELDS`.
- Removing, renaming or changing the meaning of a field: new `schema` number; consumers must accept
  both during the transition.

## Retention

Events contain client IPs. Keep them only as long as the owner's log retention allows and never ship
them to third parties without the owner's decision.

## Example

```json
{"schema":1,"ts":1765090000.123,"request_id":"5f2c...","client_ip":"198.51.100.10","host":"shop.example",
 "method":"GET","path":"/products","mode":"monitor","action":"allow","recommended":"allow","score":0,
 "score_total":10,"ruleset_version":"2026.12.07-1","ratelimited":false,"skipped":[],
 "matches":[{"id":"WAF-1001","category":"sqli","score":10,"stage":"experimental","target":"args"}],"status":200}
```
