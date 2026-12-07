---
name: waf-architecture
description: Design and extend the central WAF - data plane modules (core, inspectors, rules, detectors, scoring, actions, logging, storage, admin API), the control plane, monitor/challenge/enforce modes and the rule lifecycle. Use before adding a module, changing contracts between modules or planning the control plane.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# WAF architecture

Design and extend the central WAF - data plane modules (core, inspectors, rules, detectors, scoring, actions, logging, storage, admin API), the control plane, monitor/challenge/enforce modes and the rule lifecycle. Use before adding a module, changing contracts between modules or planning the control plane.

## When to use
- A feature does not fit the current module split.
- Designing the control plane (rules manager, event storage, payload database, analytics, admin panel).
- Changing modes, decisions or the rule/event formats.

## Required tools
- aie list
- aie waf rules-validate
- aie waf score-test
- aie nginx lint

## Procedure
1. Read ai-engineering/canonical/standards/waf-architecture.md and waf/lua/waf/core.lua.
2. State the change as data flow: request table -> targets -> transforms -> detectors -> matches -> score -> recommendation -> mode -> action -> event.
3. Pick the module that owns each new step; keep ngx-only code in the adapter.
4. Define contracts (Lua table shapes, JSON schemas) with a version field and how old data is handled.
5. Write the ADR with options, decision, consequences, test plan and rollback; hand implementation tasks out.

## Best practices
- Start every new capability in monitor mode; blocking is a later, separate decision.
- Separate scores: score_total for analysis, enforceable score from validated rules only.
- Control plane writes, data plane reads: rules reach workers by file reload or versioned pull, never by request.

## Limits and boundaries
- The admin panel and control plane are not implemented yet; designs must say what exists versus what is proposed.

## Checklist
- [ ] Data flow and owning modules written down.
- [ ] Contracts versioned.
- [ ] Failure mode per module defined (fail-open default).
- [ ] Test and rollback plan in the ADR.

## Done when
- An ADR exists and implementers can start without guessing interfaces.

## Examples

Adding body inspection: new target `body` already exists in inspectors; decision = adapter reads body only when a loaded rule targets it, capped at max_body; ADR records memory cost and default off.

## Related skills
`request-lifecycle`, `risk-scoring`, `waf-event-schema`, `threat-modeling`
