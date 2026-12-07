---
name: waf-regression-testing
description: Keep the WAF from regressing - every rule and engine change runs the Lua unit suite, the attack/benign fixture score test and the false-positive report; every bug becomes a fixture or unit test. Use on every change under waf/.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# WAF regression testing

Keep the WAF from regressing - every rule and engine change runs the Lua unit suite, the attack/benign fixture score test and the false-positive report; every bug becomes a fixture or unit test. Use on every change under waf/.

## When to use
- Any change to rules, transforms, detectors, scoring or the adapter.
- A bypass or false positive was reported.

## Required tools
- aie test lua
- aie waf score-test
- aie waf fp-report
- aie waf rules-validate

## Procedure
1. Turn the report into a test first - attack fixture for a bypass, benign fixture for a false positive, unit test for engine bugs.
2. Run `aie test lua`, `aie waf rules-validate`, `aie waf score-test`, `aie waf fp-report`.
3. Run score-test in each mode where decisions matter (`--mode enforce`).
4. Record results (cases, failures, fp_rate) in the report.

## Best practices
- Fixtures are synthetic and named after the behaviour (`xss-entity-encoded`).
- Expected rule ids are exact - extra matches are regressions too.

## Limits and boundaries
- Regex rules are skipped outside OpenResty; cover them in the image's integration test.

## Checklist
- [ ] New fixture or unit test for the change.
- [ ] All four commands green.
- [ ] Results reported with the exact commands that ran.

## Done when
- The suite fails without the change and passes with it.

## Examples

A double-encoded SQLi bypass becomes fixture `sqli-tautology-double-encoded` expecting WAF-1001 and WAF-1002.

## Related skills
`waf-testing`, `regression-testing`, `false-positive-analysis`
