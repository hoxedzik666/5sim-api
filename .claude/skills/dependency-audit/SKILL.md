---
name: dependency-audit
description: Audit third-party dependencies - Python requirements, Lua modules, base images and GitHub Actions - for pinning, provenance, known vulnerabilities, licence and necessity. Use when adding a dependency or reviewing supply-chain risk.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Dependency audit

Audit third-party dependencies - Python requirements, Lua modules, base images and GitHub Actions - for pinning, provenance, known vulnerabilities, licence and necessity. Use when adding a dependency or reviewing supply-chain risk.

## When to use
- Adding a package, Lua module, base image or CI action.
- A periodic supply-chain review.

## Required tools
- aie dockerfile audit
- aie diag deps

## Procedure
1. Inventory: requirements*.txt, Dockerfile FROM lines, Lua requires outside waf/lua, `.github/workflows` uses: lines.
2. Check each is pinned (exact version, image tag or digest, action by commit SHA where possible).
3. Check advisories with the scanner the owner uses (pip-audit, osv-scanner) when it is available; otherwise list versions for manual check and say so.
4. Justify every new dependency (what it replaces, why the standard library is not enough).

## Best practices
- Fewer dependencies beat newer dependencies; the WAF core uses none.
- Keep dev and runtime dependencies separate.

## Limits and boundaries
- Do not install scanners or packages without the owner's agreement; report what could not be checked.

## Checklist
- [ ] Inventory complete.
- [ ] Everything pinned.
- [ ] Vulnerability check run or marked not run.

## Done when
- The report lists dependencies, pins, known issues and justifications.

## Examples

`FROM python:3.12-slim` without a patch version changes under you; pin `python:3.12.x-slim` and update deliberately.

## Related skills
`container-security`, `owasp-review`, `ci-cd`
