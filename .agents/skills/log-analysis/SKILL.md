---
name: log-analysis
description: Turn gateway, WAF and container logs into findings - status and latency distributions, Lua and upstream errors, WAF event summaries, error signatures over time - with sensitive data stripped. Use when investigating errors, attacks or performance from logs.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Log analysis

Turn gateway, WAF and container logs into findings - status and latency distributions, Lua and upstream errors, WAF event summaries, error signatures over time - with sensitive data stripped. Use when investigating errors, attacks or performance from logs.

## When to use
- Investigating errors, slowness or suspicious traffic.
- Checking a change in production-like logs for new error signatures.

## Required tools
- aie logs analyze
- aie waf events
- aie docker logs

## Procedure
1. Get the logs for a fixed window (file or `aie docker logs <svc> --since 1h --tail 2000`).
2. Run `aie logs analyze --kind access|error` for distributions and signatures, and `aie waf events` for rule hits, actions and schema problems.
3. Compare with a baseline window; list new or growing signatures.
4. Link findings to request ids and to code or rules.

## Best practices
- Query strings, cookies and auth headers are stripped or redacted by the tools; keep it that way in your report.
- Count before you conclude; one log line is an anecdote.

## Limits and boundaries
- Logs outside the repository need --allow-outside and must be authorized; never read sessions/ or backups/.

## Checklist
- [ ] Window and baseline defined.
- [ ] Signatures counted.
- [ ] No sensitive values in the report.

## Done when
- Findings list signature, count, window and the likely source.

## Examples

Error log shows 120 `upstream timed out` in 10 minutes, all on /d/*/claim; app worker saturated - handed to performance analysis.

## Related skills
`incident-analysis`, `waf-event-schema`, `prometheus-metrics`
