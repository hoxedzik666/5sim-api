---
name: waf-testing
description: Prove WAF detection quality - attack fixtures hit exactly their expected rules, benign fixtures hit nothing, scores and actions match the mode, false-positive rate is measured - with the offline engine. Use when rules, transforms, scoring or modes change.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# WAF detection testing

Prove WAF detection quality - attack fixtures hit exactly their expected rules, benign fixtures hit nothing, scores and actions match the mode, false-positive rate is measured - with the offline engine. Use when rules, transforms, scoring or modes change.

## When to use
- A rule is added, changed, promoted or disabled.
- Scoring thresholds, caps or modes change.

## Required tools
- aie waf score-test
- aie waf fp-report
- aie waf rules-validate
- aie waf fixtures add
- aie waf fixtures validate

## Procedure
1. Run `aie waf rules-validate waf/rules/core.json --fail-on medium`.
2. Run `aie waf score-test` - every attack case must match its expect list exactly, every benign case must match nothing.
3. Run `aie waf fp-report` on benign fixtures and on any authorized sample set; note rules with hits.
4. Repeat score-test with `--mode enforce` to check actions for validated rules.
5. Add fixtures for any new behaviour with `aie waf fixtures add` (it validates before writing).

## Best practices
- An attack fixture per rule and per evasion (encoding, case, whitespace).
- Benign fixtures that look close to attacks (search for "select shoes", apostrophes in names).

## Limits and boundaries
- Fixtures are synthetic; they show coverage, not real-world precision. Real samples need the owner's authorization.

## Checklist
- [ ] Validator clean.
- [ ] score-test exact for attack and benign sets.
- [ ] FP report reviewed.

## Done when
- All three commands pass and new behaviour has fixtures.

## Examples

Benign case `q=O'Brien` hit WAF-1001 after a change - the rule's needle list was too broad; narrowed it and added the case permanently.

## Related skills
`waf-regression-testing`, `false-positive-analysis`, `waf-rule-development`
