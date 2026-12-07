---
name: ci-cd
description: Build and review CI for the project - lint, types, tests, WAF Lua suite, rule validation, agent-system drift check, config audit - with pinned actions, least-privilege tokens and no secrets in logs. Use when editing .github/workflows or adding a quality gate.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# CI pipelines

Build and review CI for the project - lint, types, tests, WAF Lua suite, rule validation, agent-system drift check, config audit - with pinned actions, least-privilege tokens and no secrets in logs. Use when editing .github/workflows or adding a quality gate.

## When to use
- Adding a check to CI or changing .github/workflows.
- A failure should be caught before review instead of after deploy.

## Required tools
- aie check
- aie test
- aie config audit
- aie waf rules-validate

## Procedure
1. Read .github/workflows/ci.yml and list the existing jobs and triggers.
2. Add the smallest job that runs the new gate (for example `python3 ai-engineering/bin/aie check` and `aie test all`).
3. Set `permissions: contents: read` unless a job needs more; pin third-party actions to a release or commit SHA.
4. Run the same commands locally first and confirm they pass.

## Best practices
- Fast gates first; fail early.
- CI installs only what the job needs (lua5.1 or luajit for the WAF suite).

## Limits and boundaries
- CI must not deploy or reach production; no secrets in pull-request jobs from forks.

## Checklist
- [ ] Commands pass locally.
- [ ] Least-privilege permissions.
- [ ] Actions pinned.

## Done when
- The job runs green on the branch, or local runs are recorded and CI is pending.

## Examples

Job `ai-engineering`: apt-get install luajit, pip install pyyaml pytest, `aie check`, `aie test all`, `aie config audit --fail-on high`.

## Related skills
`regression-testing`, `dependency-audit`, `infrastructure-as-code`
