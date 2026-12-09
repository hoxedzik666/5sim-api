---
name: waf-event-schema
description: Produce, consume and evolve WAF events (schema 1 and schema 2) - fields, types, privacy rules (no header values, cookies, query strings, bodies or payloads), transport through the Redis stream waf:events with the waf_event error-log line as fallback, and validation with aie waf events. Use when emitting, parsing, storing or changing events.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# WAF event schema

Produce, consume and evolve WAF events (schema 1 and schema 2) - fields, types, privacy rules (no header values, cookies, query strings, bodies or payloads), transport through the Redis stream waf:events with the waf_event error-log line as fallback, and validation with aie waf events. Use when emitting, parsing, storing or changing events.

## When to use
- Changing waf/lua/waf/event.lua, waf/lua/waf/pipeline.lua decisions or the adapter's log phase.
- Building panels, alerts or storage on events (event-sink, waf-db).

## Required tools
- aie waf events
- aie waf format-event

## Procedure
1. Read ai-engineering/canonical/standards/waf-event-schema.md (field list, types, schema 1 vs 2) and contract section 8 in .docs/architecture/INFRA_V2_CONTRACTS.md.
2. Emit through pipeline.event (waf.event.build): schema 2 for pipeline decisions (they carry `app`), schema 1 only for plain core.evaluate decisions.
3. Transport (waf.ngx_adapter): the log phase queues the JSON in the waf_queue shared dict (bounded); worker 0 XADDs it to `waf:events` (field `e`, MAXLEN ~ 1000000) every second. When Redis is not configured, down or the queue is full, the same JSON is written as `waf_event {json}` at WARN (rate-limited per worker).
4. An event is emitted when the request matched a rule, was rate limited, got an action other than allow (decoy, deny, honest 429), raised a signal, or went through pipeline.fallback.
5. Validate with `aie waf events LOG --show 5` (accepts schema 1 and 2, the error-log form and plain JSON lines) - it flags missing fields, wrong types, `?` in path, unknown fields and values outside the schema 2 vocabularies.
6. For a new field: change the standard, event.lua, the aie validator (EVENT_FIELDS), the event-sink parser (panels/waf_panel/eventschema.py) and their tests together; bump schema only for breaking changes.

## Best practices
- Rule ids, scores, payload fingerprints (payload_ids) and fixed vocabularies identify what happened; payload values never leave the gateway in an event (excerpts go only to waf:payloads).
- Empty arrays must encode as [] - the adapter uses cjson only when cjson.empty_array_mt exists (OpenResty's fork) and falls back to waf.json otherwise; a stock lua-cjson turns empty matches/signals into {}.
- Request-phase error-log lines (waf_event fallback, store_error, ip_untrusted) are written from a zero-delay timer: in access/log phase nginx appends the request line (query string, /d/<token>) to every error-log line.
- `client_ip` is the address after real-IP; requests marked ip_untrusted still produce events but carry the connecting address and no reputation.

## Limits and boundaries
- Client IP is personal data: events 30 days, full IPs 7 days, then /24 or /48 (decision D5, done by event-sink).
- {'The fallback error-log line is rate-limited; while Redis is down the stream copy is kept in the bounded queue and delivered later, dropped beyond the queue size (`waf': 'events_dropped N`).'}

## Checklist
- [ ] Standard, emitter, validator, event-sink parser and tests changed together.
- [ ] No sensitive field added; empty arrays encode as [].
- [ ] Schema version bumped when a field changes meaning or is removed.

## Done when
- `aie waf events` reports zero invalid events on a sample from the stream and from the error log.

## Examples

```json
{"schema":2,"ts":1765101000.1,"request_id":"9f2c","client_ip":"198.51.100.10","host":"shop.example",
 "method":"GET","path":"/","mode":"monitor","action":"log","would":"deceive","recommended":"challenge",
 "score":10,"score_total":10,"ruleset_version":"2026.12.07-2","ratelimited":false,"skipped":[],
 "matches":[{"id":"WAF-1001","category":"sqli","score":10,"stage":"validated","target":"args"}],
 "app":"hub","reputation":{"score":0,"state":"clean"},"payload_ids":["64332637"],"country":"PL",
 "signals":[],"status":200}
```

## Related skills
`log-analysis`, `prometheus-metrics`, `attack-pattern-classification`
