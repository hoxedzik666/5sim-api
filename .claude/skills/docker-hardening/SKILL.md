---
name: docker-hardening
description: Reduce what a compromised container can do - non-root user, cap_drop ALL, no-new-privileges, read-only root filesystem with tmpfs, seccomp/AppArmor defaults, pids and memory limits, no host namespaces or socket mounts. Use when shipping or reviewing a service.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Container hardening

Reduce what a compromised container can do - non-root user, cap_drop ALL, no-new-privileges, read-only root filesystem with tmpfs, seccomp/AppArmor defaults, pids and memory limits, no host namespaces or socket mounts. Use when shipping or reviewing a service.

## When to use
- A new service is added.
- A security review or audit of containers.

## Required tools
- aie compose audit
- aie dockerfile audit
- aie docker volumes

## Procedure
1. Image - non-root USER, minimal packages, no shells or tools the runtime does not need (where practical).
2. Compose - cap_drop: [ALL] (add single capabilities back only with a reason), security_opt: no-new-privileges, read_only + tmpfs, pids_limit, memory/CPU limits.
3. Remove privileged, host network/pid/ipc, unconfined profiles and docker.sock mounts.
4. Run the audits at --fail-on low and fix or justify each finding.

## Best practices
- Keep the default seccomp profile; custom profiles only when tested.
- Bind services to 127.0.0.1 and reach them through the proxy.

## Limits and boundaries
- Hardening limits blast radius; it does not replace patching and authentication.

## Checklist
- [ ] Non-root, cap_drop ALL, no-new-privileges.
- [ ] read_only or a reason why not.
- [ ] Limits set; no host namespaces or socket.

## Done when
- Audits show no high findings and the remaining low/info items are justified.

## Examples

The WAF service runs read_only with a 64m /tmp tmpfs for nginx temp files and pid, cap_drop ALL, USER nobody, pids_limit 256.

## Related skills
`container-security`, `docker-resource-limits`, `container-security-audit`
