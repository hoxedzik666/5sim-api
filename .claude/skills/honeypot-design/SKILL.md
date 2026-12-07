---
name: honeypot-design
description: Design defensive decoys - honeypot paths, parameters and tokens that legitimate users never touch - to detect scanners and probes with near-zero false positives, scored and logged by the WAF. Use when adding deception signals or reviewing honeypot hits.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Honeypot and deception design

Design defensive decoys - honeypot paths, parameters and tokens that legitimate users never touch - to detect scanners and probes with near-zero false positives, scored and logged by the WAF. Use when adding deception signals or reviewing honeypot hits.

## When to use
- Adding decoy paths for software the stack does not run.
- Deciding how honeypot hits affect scoring or rate limits.

## Required tools
- aie waf fixtures add
- aie waf fixtures validate
- aie waf score-test
- aie waf events

## Procedure
1. Pick decoys no real client requests: CMS or PHP paths on a Python stack (/wp-login.php, /xmlrpc.php), secret files (/.env, /.git/), unused admin consoles.
2. Confirm with access logs that legitimate traffic never hits them, then add them to the honeypot rule with normalize_path.
3. Score high (they are near-certain signals) but keep the rule experimental until logs confirm zero false positives.
4. Feed hits into behaviour scoring (flagged counter) so later requests from the same client carry a bonus.

## Best practices
- Respond like a normal 404 from the upstream; do not reveal the decoy.
- Review hits weekly in `aie waf events` and retire decoys that legitimate tools touch.

## Limits and boundaries
- Deception is for detection only - no counter-attacks, no tarpits that harm third parties, no traffic sent to sources.

## Checklist
- [ ] Decoys verified unused by legitimate traffic.
- [ ] Fixtures include obfuscated variants (dot segments, encoding).
- [ ] Hits visible in events.

## Done when
- Honeypot hits are detected in fixtures and produce events without touching real users.

## Examples

`/static/./..//.%65nv` normalises to `/.env` and hits WAF-1501 (and the traversal rule).

## Related skills
`attack-pattern-classification`, `risk-scoring`, `waf-rule-development`
