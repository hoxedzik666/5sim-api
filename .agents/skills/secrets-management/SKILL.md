---
name: secrets-management
description: Keep secrets out of images, repositories, logs, events and process listings - env_file or Docker secrets, Fernet at rest in the app, redaction in tools, rotation and leak response. Use when adding a secret, a config value that might be one, or when a leak is suspected.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Secrets management

Keep secrets out of images, repositories, logs, events and process listings - env_file or Docker secrets, Fernet at rest in the app, redaction in tools, rotation and leak response. Use when adding a secret, a config value that might be one, or when a leak is suspected.

## When to use
- A service needs a new key, token, password or certificate.
- A secret may have appeared in a log, commit, image layer or report.

## Required tools
- aie compose audit
- aie dockerfile audit
- aie config audit

## Procedure
1. Classify the value (credential, key material, token, personal data) and decide where it lives (.env via env_file, Docker secret, Fernet-encrypted column).
2. Reference it by name in Compose (`${VAR}` or `secrets:`); never literal in compose, Dockerfile ARG/ENV or rules.
3. Confirm code paths never log or return it; tools redact via `aie.common.redact`.
4. Run `aie compose audit` and `aie dockerfile audit` (literal-secret and secret-in-env findings).
5. On suspected leak: stop spreading it (do not paste it anywhere), tell the owner which secret and where, recommend rotation, then remove it from history only with the owner's approval.

## Best practices
- Never read .env, sessions/, backups/ or database dumps to check a secret; check the code path instead.
- Rotation must be possible without code changes.

## Limits and boundaries
- Agents never print, copy or move secret values, even to confirm them.

## Checklist
- [ ] Secret referenced, never inlined.
- [ ] No log, event, error or report path carries it.
- [ ] Rotation path documented.

## Done when
- Static audits show no literal secrets and the code path is reviewed.

## Examples

`ENV API_TOKEN=abc` in a Dockerfile is visible in `docker history`; move it to runtime env_file and rotate the token.

## Related skills
`container-security`, `access-control`, `docker-hardening`
