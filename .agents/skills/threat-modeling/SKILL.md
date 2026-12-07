---
name: threat-modeling
description: Model threats for a WAF, gateway or container change - assets, entry points, trust boundaries, STRIDE per data flow, abuse cases and mitigations with owners - before the design is built. Use when a new module, service, route or integration is planned.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Threat modeling

Model threats for a WAF, gateway or container change - assets, entry points, trust boundaries, STRIDE per data flow, abuse cases and mitigations with owners - before the design is built. Use when a new module, service, route or integration is planned.

## When to use
- A new WAF module, service, exposed port or external integration is proposed.
- A design review asks what could go wrong.

## Required tools
- aie compose audit
- aie nginx lint
- aie config audit

## Procedure
1. List assets (stock payloads, tokens, sessions, admin panel, logs) and entry points (public /d/*, panel, gateway, webhooks).
2. Draw the data flow with trust boundaries (internet, Cloudflare, gateway, app, data tier, external APIs).
3. For each flow crossing a boundary walk STRIDE: spoofing, tampering, repudiation, information disclosure, denial of service, elevation of privilege.
4. Rate each threat (likelihood x impact), name the existing control with evidence (file and line) or the missing mitigation.
5. Write the result into the design document with owners and the tests that prove each mitigation.

## Best practices
- Prefer concrete abuse cases ("attacker replays a claim token") over generic categories.
- Revisit the model when a boundary moves (new port, new integration).

## Limits and boundaries
- A threat model is a plan, not evidence; mitigations count only when implemented and tested.

## Checklist
- [ ] Assets, entry points and boundaries listed.
- [ ] Every boundary-crossing flow has STRIDE notes.
- [ ] Each high threat has a mitigation and a test.

## Done when
- The design doc has a threat table with ratings, controls (with evidence) and open risks.

## Examples

Admin API for the WAF: spoofing (no auth) -> require mTLS or loopback only; tampering (rule upload) -> validate with the engine validator and stage experimental; DoS (huge ruleset) -> size limit.

## Related skills
`owasp-review`, `security-testing`, `waf-architecture`
