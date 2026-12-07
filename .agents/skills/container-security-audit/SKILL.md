---
name: container-security-audit
description: Audit containers and images systematically - configuration audits, live exposure, socket mounts, users and capabilities, image provenance and vulnerability scanning - and report findings with evidence and fixes. Use for periodic audits or before go-live.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Container security audit

Audit containers and images systematically - configuration audits, live exposure, socket mounts, users and capabilities, image provenance and vulnerability scanning - and report findings with evidence and fixes. Use for periodic audits or before go-live.

## When to use
- Before a new service goes live.
- Periodic infrastructure security review.

## Required tools
- aie compose audit
- aie dockerfile audit
- aie docker status
- aie docker volumes
- aie docker images
- aie config audit

## Procedure
1. Run `aie config audit --fail-on low` for the static baseline across the repository.
2. With a daemon, add live checks - published ports, mounted sockets, latest tags, running users.
3. Scan images with Trivy or Grype if installed; otherwise record that scanning was not performed.
4. Write the report table and rank fixes by impact.

## Best practices
- Separate configuration findings (fixable in the repo) from runtime drift (fix the deployment).
- Re-run after fixes and attach both runs.

## Limits and boundaries
- A missing scanner or daemon means "not verified", never "clean".

## Checklist
- [ ] Static and live checks run (or marked not run).
- [ ] Every finding has evidence, severity and a fix.
- [ ] No secret value printed in the report.

## Done when
- The report is complete and high findings have owners.

## Examples

Finding: redis publishes 0.0.0.0:6379 in a dev overlay used on a server - evidence compose file line, severity high, fix bind 127.0.0.1.

## Related skills
`docker-hardening`, `container-security`, `security-testing`
