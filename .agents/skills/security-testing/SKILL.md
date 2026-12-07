---
name: security-testing
description: Test security controls only on local, authorized environments - WAF detection with fixtures, header and auth negative tests, container posture checks - with no traffic to external systems and no offensive tooling against third parties. Use when verifying a security control works.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Security testing on local environments

Test security controls only on local, authorized environments - WAF detection with fixtures, header and auth negative tests, container posture checks - with no traffic to external systems and no offensive tooling against third parties. Use when verifying a security control works.

## When to use
- A security control was added or changed and needs proof.
- A regression suite for security behaviour is needed.

## Required tools
- aie waf score-test
- aie waf analyze
- aie test
- aie config audit
- aie diag services

## Procedure
1. Define the control and the observable proof (status code, event, log line, audit finding).
2. Write the test against the local stack or offline engine (fixtures, pytest, Lua suite).
3. Run it and capture the command and result; repeat with the control disabled to see it fail.
4. Add it to the regression suite.

## Best practices
- Payload fixtures are inert strings used for matching; keep them in waf/fixtures with the expected rule ids.
- Targets are loopback or the owner's lab; `aie bench` and `aie diag services` refuse public hosts.

## Limits and boundaries
- Never scan, attack or load-test external systems; never write exploits for third-party software.

## Checklist
- [ ] Target is local or authorized in writing.
- [ ] Test fails without the control.
- [ ] Test is in the regression suite.

## Done when
- The control has an automated test that passes with it and fails without it.

## Examples

SQLi rule: fixture sqli-union (`id=1 UNION SELECT password FROM users`) must hit WAF-1001 in score-test; disabling the rule makes the fixture fail.

## Related skills
`waf-testing`, `threat-modeling`, `regression-testing`
