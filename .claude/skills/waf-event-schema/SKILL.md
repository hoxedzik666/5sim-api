---
name: waf-event-schema
description: Produce, consume and evolve WAF events (schema 1) - fields, types, privacy rules (no header values, cookies, query strings or bodies), log transport via waf_event lines, and validation with aie waf events. Use when emitting, parsing, storing or changing events.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# WAF event schema

Produce, consume and evolve WAF events (schema 1) - fields, types, privacy rules (no header values, cookies, query strings or bodies), log transport via waf_event lines, and validation with aie waf events. Use when emitting, parsing, storing or changing events.

## When to use
- Changing waf/lua/waf/event.lua or the log phase.
- Building dashboards, alerts or storage on events.

## Required tools
- aie waf events
- aie waf format-event

## Procedure
1. Read ai-engineering/canonical/standards/waf-event-schema.md (field list and types).
2. Emit through event.build; the adapter writes `waf_event {json}` at WARN for requests with matches or rate limiting.
3. Validate output with `aie waf events LOG --show 5` - it flags missing fields, wrong types, query strings in path and extra fields.
4. For a new field: add it to the standard, event.lua, the aie validator (EVENT_FIELDS) and tests together; bump schema only for breaking changes.

## Best practices
- Rule ids and scores identify what happened; payload values never leave the gateway.
- Empty arrays must encode as [] (array metatable) so consumers keep stable types.

## Limits and boundaries
- Client IP is personal data; retention and access for event storage need an owner decision.

## Checklist
- [ ] Standard, emitter, validator and tests changed together.
- [ ] No sensitive field added.
- [ ] Schema version bumped when a field changes meaning or is removed.

## Done when
- `aie waf events` reports zero invalid events on a sample log.

## Examples

```json
{"schema":1,"ts":1765101000.1,"request_id":"9f2c","client_ip":"198.51.100.10","host":"shop.example",
 "method":"GET","path":"/products","mode":"monitor","action":"log","recommended":"challenge",
 "score":10,"score_total":10,"ruleset_version":"2026.12.07-1","ratelimited":false,"skipped":[],
 "matches":[{"id":"WAF-1001","category":"sqli","score":10,"stage":"validated","target":"args"}],"status":200}
```

## Related skills
`log-analysis`, `prometheus-metrics`, `attack-pattern-classification`
