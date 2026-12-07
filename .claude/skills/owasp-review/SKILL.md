---
name: owasp-review
description: Review code and configuration against OWASP Top 10 and ASVS-style controls - access control, injection, cryptographic failures, misconfiguration, vulnerable components, logging and SSRF - with evidence per finding. Use for a security review of a change or a component.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# OWASP-oriented review

Review code and configuration against OWASP Top 10 and ASVS-style controls - access control, injection, cryptographic failures, misconfiguration, vulnerable components, logging and SSRF - with evidence per finding. Use for a security review of a change or a component.

## When to use
- A change touches request handling, authentication, outbound calls or configuration.
- The owner asks for a security review.

## Required tools
- aie config audit
- aie lua check
- aie compose audit
- aie dockerfile audit
- aie nginx lint

## Procedure
1. Scope the review (files, routes, containers) and read the diff plus the code it calls.
2. Walk the categories that apply: broken access control, injection, crypto, insecure design, misconfiguration, vulnerable components, auth failures, integrity, logging, SSRF.
3. Run the static tools that cover the scope and add their findings with file and line.
4. For each finding give severity, a concrete exploit scenario, evidence and the smallest fix.
5. Separate confirmed findings from suspicions you could not verify.

## Best practices
- One finding per root cause; do not inflate counts.
- Note what was reviewed and found fine, so the next reviewer knows the coverage.

## Limits and boundaries
- Do not exploit live systems to prove a finding; reproduce locally or describe the scenario.

## Checklist
- [ ] Scope written down.
- [ ] Every finding has severity, scenario, evidence and fix.
- [ ] Unverified items marked as such.

## Done when
- The report lists findings by severity and states coverage and gaps.

## Examples

SSRF: webhook URL from the panel was fetched without blocking private ranges -> outbound.py must resolve and reject 10.0.0.0/8, 169.254.0.0/16 and loopback before connecting.

## Related skills
`threat-modeling`, `lua-security`, `access-control`
