---
name: http-request-inspection
description: Choose what part of an HTTP request to inspect and how to normalise it - method, path, query args and names, headers, user agent, body - including encodings, duplicates and parser differentials between the WAF and the upstream. Use when designing targets or transforms, or analysing a bypass.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# HTTP request inspection

Choose what part of an HTTP request to inspect and how to normalise it - method, path, query args and names, headers, user agent, body - including encodings, duplicates and parser differentials between the WAF and the upstream. Use when designing targets or transforms, or analysing a bypass.

## When to use
- Deciding targets for a rule.
- A payload got past the WAF through encoding, duplication or an unusual location.

## Required tools
- aie waf analyze
- aie waf score-test

## Procedure
1. Identify where the upstream reads the value (query, path segment, header, JSON body) - inspect the same place.
2. List encodings the upstream undoes: percent (single and double), plus as space, HTML entities, Unicode, case, null bytes, path dot-segments and backslashes.
3. Map them to transforms (urldecode_multi, html_entity_decode, lowercase, remove_nulls, normalize_path).
4. Check duplicates - repeated args arrive as arrays and every value is inspected; header values likewise.
5. Prove with fixtures that each encoding variant is caught.

## Best practices
- Inspect decoded values but log only rule ids, never the values.
- Bound work - values over normalize.MAX_LEN are truncated; very long payloads past that limit are a known blind spot to cover with size limits in nginx.

## Limits and boundaries
- Bodies are not inspected by default (inspect_body off); JSON body parsing is not implemented.

## Checklist
- [ ] Target matches the upstream's read location.
- [ ] Every relevant encoding has a transform and a fixture.
- [ ] Inspection bounds (MAX_VALUES, MAX_LEN) respected and sensitive headers excluded.

## Done when
- Variant fixtures pass and the remaining blind spots are written down.

## Examples

`/static/..%2f..%2fetc%2fpasswd` - nginx $uri decodes differently from request_uri; the adapter inspects request_uri with urldecode_multi so the traversal rule sees ../.

## Related skills
`waf-rule-development`, `attack-pattern-classification`, `request-lifecycle`
