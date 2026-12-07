---
name: integration-testing
description: Test the WAF inside OpenResty with the real config against a local upstream - phases, real IP, mode switches, events in the error log and proxying - using the Docker image test stage or a local stack. Use when a change spans nginx config and Lua or needs ngx APIs.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Integration tests for the gateway stack

Test the WAF inside OpenResty with the real config against a local upstream - phases, real IP, mode switches, events in the error log and proxying - using the Docker image test stage or a local stack. Use when a change spans nginx config and Lua or needs ngx APIs.

## When to use
- Config, adapter or phase behaviour changed.
- A regex rule or shared dict behaviour must be proven.

## Required tools
- aie nginx lint --engine-test
- aie diag services
- aie waf events
- aie logs analyze

## Procedure
1. Start the local stack (app plus the WAF overlay) only where Docker is available; never against production.
2. Send a fixed request set: benign pages, one attack fixture per category, a health check, a spoofed X-Forwarded-For.
3. Check status codes per mode (monitor 200 with event, enforce 403 for validated rules only), events with `aie waf events`, and the upstream log for the real client IP.
4. Record the commands and outputs; tear down only what you started.

## Best practices
- Keep the request set in the repository so the test is repeatable.
- Run in monitor mode first, then enforce in the test environment.

## Limits and boundaries
- Requires Docker or a local OpenResty; when neither is available say the integration test was not run.

## Checklist
- [ ] Stack is local.
- [ ] Every mode exercised.
- [ ] Events and upstream logs checked, not only status codes.

## Done when
- Results per request and mode are recorded with the commands.

## Examples

sqli-union with WAF_MODE=monitor returns 200 and one waf_event (action allow, score 0, score_total 10 - WAF-1001 is experimental); with enforce it still returns 200 until the rule is validated.

## Related skills
`waf-testing`, `request-lifecycle`, `regression-testing`
