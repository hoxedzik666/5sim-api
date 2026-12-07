---
name: lua-security
description: Write Lua that cannot be turned against the gateway - no code execution from data, bounded processing of hostile input, no secret leakage in logs or events, safe pattern handling and no request-to-request state leaks. Use when writing or reviewing WAF Lua.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Secure Lua for a WAF

Write Lua that cannot be turned against the gateway - no code execution from data, bounded processing of hostile input, no secret leakage in logs or events, safe pattern handling and no request-to-request state leaks. Use when writing or reviewing WAF Lua.

## When to use
- Code processes request data, rule data or configuration.
- Code writes logs, events or shared dict entries.
- Reviewing a Lua change for security.

## Required tools
- aie lua check
- aie waf events
- aie test lua

## Procedure
1. Trace each input from ngx to its sinks (detector, log, event, shared dict key).
2. Bound it: value length (normalize.MAX_LEN), value count (inspectors.MAX_VALUES), nesting depth (json decoder).
3. Check sinks - events carry ids and scores only; logs never print header values, cookies, query strings or bodies.
4. Check patterns from rules are data matched with pcall(string.find), never compiled into code.
5. Run `aie lua check` (globals, code loaders, shell calls).

## Best practices
- Treat everything in a request as attacker-controlled, including header names and arg keys.
- Shared dict keys built from client data need a prefix and length cap (`rl:` .. ip).
- Lua patterns can backtrack; keep rule patterns anchored and simple, test them on long inputs.

## Limits and boundaries
- Detection logic is defensive only; never add code that contacts clients or third parties.

## Checklist
- [ ] No global writes, no code loading, no shell.
- [ ] Inputs bounded before expensive work.
- [ ] No sensitive data reaches logs or events.

## Done when
- Reviewer can name the bound for every loop over request data and the sinks are clean.

## Examples

A rule pattern `(a+)+$` on a 8 KB arg can stall a worker - reject it in review and prefer contains_any.

## Related skills
`owasp-review`, `waf-event-schema`, `lua-error-handling`
