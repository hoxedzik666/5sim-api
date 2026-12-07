---
name: waf-rule-development
description: Write a WAF rule end to end - evidence, attack and benign fixtures, rule JSON (id, version, stage, category, targets, transforms, operator, score), validation, score test and false-positive report. Use for every new or changed rule in waf/rules.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# WAF rule development

Write a WAF rule end to end - evidence, attack and benign fixtures, rule JSON (id, version, stage, category, targets, transforms, operator, score), validation, score test and false-positive report. Use for every new or changed rule in waf/rules.

## When to use
- A new attack pattern needs coverage.
- A rule misses a variant (bypass) or fires on legitimate traffic.

## Required tools
- aie waf fixtures add
- aie waf fixtures validate
- aie waf rules-validate
- aie waf score-test
- aie waf fp-report
- aie waf analyze

## Procedure
1. Capture a sanitized sample as a request JSON and confirm the current behaviour with `aie waf analyze sample.json`.
2. Add it as an attack fixture (`aie waf fixtures add --name ... --request sample.json --expect WAF-NNNN`) and add the closest legitimate near-miss to benign.json.
3. Write the rule with a new id, version 1, stage experimental, narrow targets, transforms that undo encodings, contains_any or pattern before regex, a score matching confidence.
4. Run rules-validate, score-test and fp-report until all are clean.
5. For a logic change to an existing rule bump `version` and keep the old fixtures passing.

## Best practices
- Normalise first, match second - urldecode_multi, html_entity_decode, remove_nulls, lowercase, compress_ws as needed.
- Target choice matters: args for parameters, uri for paths, user_agent or header:name for headers; `headers` skips authorization and cookie.
- One idea per rule; several weak rules add up through scoring instead of one complex rule.

## Limits and boundaries
- `regex` rules run only in OpenResty and are skipped in unit tests - give them integration coverage.
- Never set stage validated yourself; promotion needs the owner's approval in reviewed_by.

## Checklist
- [ ] Attack fixture and benign near-miss added.
- [ ] rules-validate, score-test, fp-report clean.
- [ ] id new, version correct, stage experimental.

## Done when
- The rule catches every attack fixture variant and no benign case.

## Examples

```json
{"id": "WAF-1701", "version": 1, "stage": "experimental", "category": "lfi",
 "description": "Stream wrappers used for file inclusion", "targets": ["args"],
 "transforms": ["urldecode_multi", "lowercase"], "operator": "contains_any",
 "values": ["php://", "file://", "phar://"], "score": 10}
```

## Related skills
`http-request-inspection`, `false-positive-analysis`, `waf-regression-testing`, `risk-scoring`
