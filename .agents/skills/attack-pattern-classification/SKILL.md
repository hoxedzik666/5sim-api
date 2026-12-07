---
name: attack-pattern-classification
description: Classify suspicious requests and WAF events into categories (sqli, xss, traversal, rce, lfi, scanner, protocol, honeypot, bot, policy) and intents (opportunistic scan, targeted probe, false positive) with a confidence level. Use when analysing events or deciding a rule category.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Attack pattern classification

Classify suspicious requests and WAF events into categories (sqli, xss, traversal, rce, lfi, scanner, protocol, honeypot, bot, policy) and intents (opportunistic scan, targeted probe, false positive) with a confidence level. Use when analysing events or deciding a rule category.

## When to use
- Triaging WAF events or access-log anomalies.
- Choosing the category and score of a new rule.

## Required tools
- aie waf events
- aie logs analyze
- aie waf analyze

## Procedure
1. Summarise events by rule, category, path and client with `aie waf events FILE --show 20`.
2. Tell scans from targeted probes: scans hit many unrelated paths with known tool user agents; probes vary payloads against few paths.
3. Look for false-positive shapes - normal browsers, logged-in panel paths, values that read as natural language.
4. Assign category and confidence (low, medium, high) with the evidence for each group.

## Best practices
- Use the project's category list from waf/lua/waf/rules.lua; propose a new category only with an ADR.
- Keep client addresses inside the report; aggregate before sharing.

## Limits and boundaries
- Classification is defensive analysis only - no attribution claims, no contact with sources.

## Checklist
- [ ] Every group has category, intent, confidence and evidence.
- [ ] False positives separated from attacks.
- [ ] Source traffic was local or owner-authorized; no external probing.

## Done when
- Each group maps to a recommended action (rule, tuning, rate limit, none).

## Examples

120 events from one address hitting /wp-login.php, /.env, /phpmyadmin with a Go user agent: opportunistic scanner, honeypot category, high confidence, action: keep logging, consider rate limit.

## Related skills
`waf-event-schema`, `risk-scoring`, `honeypot-design`, `log-analysis`
