---
name: dockerfile-best-practices
description: Write small, reproducible, non-root images - pinned bases, multi-stage builds, layer hygiene, .dockerignore, no secrets in layers, HEALTHCHECK. Use when writing or reviewing a Dockerfile.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Dockerfile best practices

Write small, reproducible, non-root images - pinned bases, multi-stage builds, layer hygiene, .dockerignore, no secrets in layers, HEALTHCHECK. Use when writing or reviewing a Dockerfile.

## When to use
- Creating or changing a Dockerfile.
- An image is large, slow to build or runs as root.

## Required tools
- aie dockerfile audit
- docker build

## Procedure
1. Pin the base image tag (and digest for production) and note where to check for updates.
2. Use stages - build/test stage(s), then a runtime stage that copies only artefacts.
3. Install with --no-install-recommends and clean caches in the same RUN; order layers from least to most frequently changed.
4. Create a system user and switch with USER before CMD; set HEALTHCHECK.
5. Run `aie dockerfile audit FILE`; build when a registry is reachable.

## Best practices
- .dockerignore excludes .env, sessions/, backups/, .git, tests not needed at runtime.
- Secrets at build time only via BuildKit `RUN --mount=type=secret`, never ARG or ENV.
- Exec-form CMD/ENTRYPOINT so signals reach the process.

## Limits and boundaries
- The static audit cannot see vulnerabilities in packages; pair with an image scanner in CI.

## Checklist
- [ ] Base pinned, non-root USER, HEALTHCHECK present.
- [ ] No secrets in ARG/ENV, no curl-pipe-shell.
- [ ] Audit clean of high findings.

## Done when
- The image builds and `aie dockerfile audit` shows no high or critical findings.

## Examples

waf/docker/Dockerfile: stage `test` runs the Lua suite with the image's LuaJIT; stage `runtime` copies Lua, rules and config, switches to USER nobody, defines HEALTHCHECK.

## Related skills
`docker-hardening`, `docker-healthchecks`, `container-security`
