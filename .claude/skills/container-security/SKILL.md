---
name: container-security
description: Secure containers end to end - minimal pinned images, non-root user, read-only root filesystem, dropped capabilities, no-new-privileges, no Docker socket, resource limits, network isolation and image scanning. Use when building or reviewing any container.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Container security

Secure containers end to end - minimal pinned images, non-root user, read-only root filesystem, dropped capabilities, no-new-privileges, no Docker socket, resource limits, network isolation and image scanning. Use when building or reviewing any container.

## When to use
- Writing a Dockerfile or adding a service.
- Reviewing the security posture of the stack.

## Required tools
- aie dockerfile audit
- aie compose audit
- aie docker volumes
- aie docker report

## Procedure
1. Run `aie dockerfile audit` on each Dockerfile and `aie compose audit` on each compose file.
2. Fix in order of impact: socket mounts and privileged, host namespaces, root user, capabilities, writable rootfs, missing limits.
3. On a running stack confirm with `aie docker volumes` (socket) and `aie docker report`.
4. Pin base images by version (and digest when the update process supports it) and scan them with the scanner the owner approves.

## Best practices
- Baseline: `user: nonroot`, `read_only: true` + tmpfs, `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, limits, healthcheck.
- Add capabilities back one by one with a reason.

## Limits and boundaries
- Image scanning tools are not bundled here; report when no scan was run.

## Checklist
- [ ] No socket, privileged or host namespace.
- [ ] Non-root, read-only, caps dropped, no-new-privileges.
- [ ] Images pinned; scan run or marked not run.

## Done when
- Both audits pass at --fail-on high and remaining findings have accepted reasons.

## Examples

The WAF compose overlay runs `user: nobody`, `read_only: true`, tmpfs for /tmp and /var/run/openresty, `cap_drop: [ALL]` and binds 127.0.0.1:8080.

## Related skills
`docker-hardening`, `container-security-audit`, `secrets-management`
