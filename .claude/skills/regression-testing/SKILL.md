---
name: regression-testing
description: Keep previously working behaviour working - one command per layer (Lua suite, WAF fixtures, agent evaluations, config audit, app pytest) run before every report, with failures triaged rather than skipped. Use at the end of any change.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Regression testing across the stack

Keep previously working behaviour working - one command per layer (Lua suite, WAF fixtures, agent evaluations, config audit, app pytest) run before every report, with failures triaged rather than skipped. Use at the end of any change.

## When to use
- Before reporting any change as done.
- Before merging a branch or promoting a rule.

## Required tools
- aie test
- aie waf score-test
- aie config audit

## Procedure
1. Pick the layers the change touches: WAF Lua (`aie test lua`), detection (`aie waf score-test`), agent system (`aie test evals`, `aie check`), infra (`aie config audit`), app (pytest per CLAUDE.md).
2. Run them and copy the summary lines into the report.
3. For any failure find the cause; fix the code or, if the test is wrong, fix the test with a reason in the report.
4. Add a regression test for every bug fixed.

## Best practices
- Never skip, disable or loosen a test to get green.
- Run the whole layer, not only the new test.

## Limits and boundaries
- Layers that need unavailable services (Docker, Postgres) are reported as not run, never as passed.

## Checklist
- [ ] Layers chosen with a reason.
- [ ] Outputs recorded.
- [ ] No test skipped or weakened.

## Done when
- Every chosen layer is green or its failure is explained and reported.

## Examples

Rule change: `aie test lua` 40/40, `aie waf score-test` 32/32, `aie config audit` no new findings; app pytest not affected and not run.

## Related skills
`waf-regression-testing`, `lua-unit-testing`, `integration-testing`
