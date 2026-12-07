---
name: docker-service-onboarding
description: Add a new service to the Compose stack - architecture placement, hardened Dockerfile, compose definition with networks, healthcheck, limits and logging, security audit, docs and a local start test. Use when a new container is added to the project.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Workflow: onboard a Docker service

Add a new service to the Compose stack - architecture placement, hardened Dockerfile, compose definition with networks, healthcheck, limits and logging, security audit, docs and a local start test. Use when a new container is added to the project.

## Agents
- `waf-project-manager`: spawn the `waf-project-manager` agent
- `infrastructure-architect`: spawn the `infrastructure-architect` agent
- `docker-engineer`: spawn the `docker-engineer` agent
- `network-architect`: spawn the `network-architect` agent
- `docker-security-engineer`: spawn the `docker-security-engineer` agent
- `observability-engineer`: spawn the `observability-engineer` agent

## Steps
1. **infrastructure-architect**: Decide tier, networks, ports, volumes, dependencies and data the service handles; record it in the infrastructure standard. Skills: `docker-architecture`, `threat-modeling`.
2. **docker-engineer**: Write the Dockerfile (multi-stage, pinned base, non-root, healthcheck) and the compose service (healthcheck, depends_on conditions, limits, logging, read_only). Skills: `dockerfile-best-practices`, `docker-compose`, `docker-healthchecks`, `docker-resource-limits`.
3. **network-architect**: Check network membership and published ports against the reachability table. Skills: `network-segmentation`, `docker-networking`.
4. **docker-security-engineer**: Run aie dockerfile audit and aie compose audit; review socket, privileges, capabilities and secrets. Skills: `container-security-audit`, `docker-hardening`, `secrets-management`.
5. **observability-engineer**: Make sure logs are structured and rotated and the service has health and metrics signals. Skills: `log-analysis`, `prometheus-metrics`.

## Gates (stop and ask the owner)
- Docker socket mounts, privileged mode, host networking or public ports need owner approval.
- New base images or registries need owner approval.

## Verification
- [ ] `aie dockerfile audit` and `aie compose audit --fail-on high` pass.
- [ ] `aie compose audit --validate` passes where Docker is available.
- [ ] Local start with healthy status, or marked not run.

## Report
- Service placement and topology.
- Audit results and accepted findings.
- Start test result.
