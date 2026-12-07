---
name: docker-security-audit
description: Audit the container estate - Dockerfiles, compose files and, when available, the running stack - for socket exposure, privileges, root users, capabilities, secrets, pinning, exposure, limits and image hygiene, with prioritised fixes. Use periodically or before release.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Workflow: Docker security audit

Audit the container estate - Dockerfiles, compose files and, when available, the running stack - for socket exposure, privileges, root users, capabilities, secrets, pinning, exposure, limits and image hygiene, with prioritised fixes. Use periodically or before release.

## Agents
- `docker-security-engineer`: delegate to the `docker-security-engineer` subagent (Agent tool)
- `infra-security-reviewer`: delegate to the `infra-security-reviewer` subagent (Agent tool)
- `docker-engineer`: delegate to the `docker-engineer` subagent (Agent tool)

## Steps
1. **docker-security-engineer**: Run aie config audit, aie dockerfile audit and aie compose audit; if Docker is running, aie docker report and aie docker volumes. Skills: `container-security-audit`, `container-security`.
2. **infra-security-reviewer**: Rate findings and check secrets handling and exposure. Skills: `secrets-management`, `network-security`, `dependency-audit`.
3. **docker-engineer**: Prepare fixes for accepted findings as a diff for review. Skills: `docker-hardening`.

## Gates (stop and ask the owner)
- Fixes that change runtime behaviour (users, read-only filesystems, networks) go to the owner before deployment.

## Verification
- [ ] Static audits run and recorded.
- [ ] Live checks run or marked not run (no daemon).

## Report
- Findings by severity with evidence.
- Fix plan and accepted risks.
