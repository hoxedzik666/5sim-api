---
name: infrastructure-as-code
description: Keep every piece of infrastructure in versioned, reviewable files - compose files and overlays, nginx config, Dockerfiles, CI workflows, scripts - with no hand-made changes on hosts and a validation step for each file type. Use when infrastructure changes or drifts from the repository.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Infrastructure as code

Keep every piece of infrastructure in versioned, reviewable files - compose files and overlays, nginx config, Dockerfiles, CI workflows, scripts - with no hand-made changes on hosts and a validation step for each file type. Use when infrastructure changes or drifts from the repository.

## When to use
- Someone changed a host or container by hand.
- A new environment or service is added.

## Required tools
- aie config audit
- aie compose audit --validate
- aie nginx lint

## Procedure
1. Find the file that owns the setting (compose, overlay, nginx include, Dockerfile, script); create one if the setting lives only on a host.
2. Make the change in the file, keeping overlays small (dev and WAF overlays override, the base stays production-safe).
3. Validate with the matching tool and run `aie config audit` for the whole picture.
4. Document behaviour changes in the owner manual (.docs/instructions.md) or waf/README.md.

## Best practices
- One source of truth per setting; no copies across files.
- Environment-specific values come from env files, not edited copies of compose files.

## Limits and boundaries
- Do not apply changes to production hosts; deployment is the owner's step.

## Checklist
- [ ] Change lives in a versioned file.
- [ ] Validator for that file type run.
- [ ] Docs updated for behaviour changes.

## Done when
- The repository alone can reproduce the environment and audits pass.

## Examples

A hand-edited nginx.conf on the server set client_max_body_size 50m; moved it into waf/conf/waf.conf with a comment and a lint run.

## Related skills
`docker-deployment`, `ci-cd`, `operational-readiness`
