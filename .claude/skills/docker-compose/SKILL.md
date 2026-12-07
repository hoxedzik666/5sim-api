---
name: docker-compose
description: Define Compose services correctly - anchors and overlays, depends_on with conditions, healthchecks, restart policies, env_file versus environment, named volumes, networks, limits and logging. Use when editing any compose file.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Docker Compose services

Define Compose services correctly - anchors and overlays, depends_on with conditions, healthchecks, restart policies, env_file versus environment, named volumes, networks, limits and logging. Use when editing any compose file.

## When to use
- Adding or changing a service in docker-compose*.yml or an overlay.
- Start order or restart behaviour is wrong.

## Required tools
- aie compose audit
- aie compose audit --validate

## Procedure
1. Reuse the project anchor (x-app) for shared settings; override only what differs.
2. Give every long-running service a healthcheck (or `disable: true` with a reason) and use `depends_on: {svc: {condition: service_healthy}}`.
3. Pass secrets through env_file or ${VAR} substitution, never literals.
4. Add deploy.resources.limits, pids_limit, logging rotation and read_only with tmpfs where possible.
5. Run `aie compose audit FILES` and `--validate` when Docker is present.

## Best practices
- Publish ports as "127.0.0.1:host:container" unless the service is the public entry point.
- One-shot jobs (migrations) use restart "no" and service_completed_successfully.

## Limits and boundaries
- `deploy.resources` limits apply with Compose v2 (docker compose); check behaviour on the installed version.

## Checklist
- [ ] Healthcheck and depends_on conditions present.
- [ ] No literal secrets; ports bound to loopback.
- [ ] Audit clean of high findings.

## Done when
- `aie compose audit` and the engine validation pass.

## Examples

```yaml
waf:
  read_only: true
  tmpfs: ["/tmp:size=64m,mode=1777"]
  cap_drop: [ALL]
  security_opt: ["no-new-privileges:true"]
  depends_on: {shop: {condition: service_healthy}}
```

## Related skills
`docker-architecture`, `docker-healthchecks`, `docker-resource-limits`
