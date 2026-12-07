---
name: openresty-debugging
description: Diagnose OpenResty and Lua failures - error log signatures, Lua runtime errors, phase API errors, shared dict exhaustion, upstream timeouts, startup failures from bad rules. Use when the gateway errors, refuses to start or behaves unexpectedly.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Debugging OpenResty

Diagnose OpenResty and Lua failures - error log signatures, Lua runtime errors, phase API errors, shared dict exhaustion, upstream timeouts, startup failures from bad rules. Use when the gateway errors, refuses to start or behaves unexpectedly.

## When to use
- The WAF container fails to start or restarts.
- Error log shows Lua errors, upstream timeouts or no-memory messages.

## Required tools
- aie logs analyze
- aie docker logs
- aie docker health
- aie waf rules-validate
- aie nginx lint

## Procedure
1. Get the error log for the window - `aie docker logs waf --since 30m` (redacted) or the log file.
2. Classify with `aie logs analyze --kind error` - lua-runtime-error, waf-evaluation-error, upstream-timeout, shared-dict-full, worker-crash.
3. For startup failures validate inputs offline - `aie waf rules-validate`, `aie nginx lint`.
4. Reproduce Lua errors with a unit test or `aie waf analyze` on the offending request shape.
5. Fix, add the regression test, confirm the signature disappears.

## Best practices
- Search by stable prefixes (`waf:`); keep them stable in code.
- Capture the request_id of a failing request to correlate access and error logs.

## Limits and boundaries
- Do not restart production services to debug; collect evidence and hand restart decisions to the owner.

## Checklist
- [ ] Error signature identified and counted.
- [ ] Reproduced offline or explained why not.
- [ ] Regression test added.

## Done when
- Root cause stated with evidence and the fix verified by the test.

## Examples

"waf: invalid ruleset ... rule[3]: unknown transform" at startup -> `aie waf rules-validate` shows the same error -> fix the JSON -> container starts.

## Related skills
`incident-analysis`, `log-analysis`, `lua-error-handling`
