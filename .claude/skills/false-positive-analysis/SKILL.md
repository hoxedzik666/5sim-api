---
name: false-positive-analysis
description: Find and fix rules that fire on legitimate traffic - fp-report over benign fixtures and authorized samples, root cause per match (target, transform, value), and the narrowest fix with a regression fixture. Use before promoting a rule and whenever users report blocks.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# False-positive analysis

Find and fix rules that fire on legitimate traffic - fp-report over benign fixtures and authorized samples, root cause per match (target, transform, value), and the narrowest fix with a regression fixture. Use before promoting a rule and whenever users report blocks.

## When to use
- Before a rule moves from experimental to validated.
- A legitimate request was logged, challenged or blocked.

## Required tools
- aie waf fp-report
- aie waf analyze
- aie waf fixtures add
- aie waf fixtures validate

## Procedure
1. Run `aie waf fp-report` (benign fixtures) and, with the owner's data, `--samples FILE --allow-outside`.
2. For each matching rule open the cases and find the exact value and transform that matched with `aie waf analyze`.
3. Choose the narrowest fix: tighter value, different target, extra transform, lower score, or keep experimental.
4. Add the legitimate request to benign.json so the false positive cannot return.
5. Re-run fp-report and score-test.

## Best practices
- Prefer precision fixes over global allowlists.
- Record the false-positive rate (fp_rate) before and after in the report.

## Limits and boundaries
- Real traffic samples stay outside the repository; commit only synthetic equivalents.

## Checklist
- [ ] Every false positive has a cause and a fix or an accepted-risk note.
- [ ] Benign fixture added.
- [ ] fp-report clean.

## Done when
- fp_rate is zero on fixtures and acceptable on authorized samples.

## Examples

"price <= 10" matched an XSS rule with value "<" - fix: match `<script` and event-handler markers, not bare angle brackets; add the price filter to benign.json.

## Related skills
`risk-scoring`, `waf-rule-development`, `waf-regression-testing`
