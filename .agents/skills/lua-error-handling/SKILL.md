---
name: lua-error-handling
description: Handle errors in WAF Lua predictably - nil-plus-error returns at boundaries, error() only for programmer mistakes, pcall around engine evaluation in the adapter, and a documented fail-open decision. Use when writing code that can fail on input, storage or configuration.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Lua error handling and fail-open policy

Handle errors in WAF Lua predictably - nil-plus-error returns at boundaries, error() only for programmer mistakes, pcall around engine evaluation in the adapter, and a documented fail-open decision. Use when writing code that can fail on input, storage or configuration.

## When to use
- Parsing untrusted input (JSON, request data, configuration).
- Calling a shared dict, cosocket or anything that can return nil, err.
- Deciding what the WAF does when it cannot decide.

## Required tools
- aie test lua
- aie logs analyze

## Procedure
1. Classify each failure - bad input (return nil, err), broken invariant (error()), external resource (nil, err plus log).
2. {'At module boundaries return `nil, "module': 'message"`; never throw on user input.'}
3. {'In the adapter wrap `core.evaluate` in `pcall`; on failure log at ERR with a stable prefix (`waf': 'evaluation error`) and pass the request.'}
4. Test the error path explicitly (fake store returning nil, "no memory"; malformed JSON; unknown mode).

## Best practices
- Error messages name the module and the failing item, never the secret or payload value.
- Keep fail-open vs fail-closed as an explicit, documented decision per path (default fail-open for availability).
- `aie logs analyze` looks for the stable prefixes - keep them stable.

## Limits and boundaries
- Do not swallow errors silently; every caught error is logged or returned.

## Checklist
- [ ] Every external call checks its second return value.
- [ ] Error path has a unit test.
- [ ] Log line has a stable, searchable prefix.

## Done when
- No code path can raise an unhandled Lua error into nginx for bad input.

## Examples

```lua
local count, err = store:incr(key, 1, 0, window)
if not count then return true, 0, err end  -- fail open, caller logs err
```

## Related skills
`lua-development`, `openresty-debugging`, `log-analysis`
