---
name: access-control
description: Review and design access control for panels, admin APIs, tools and agents - least privilege, deny by default, role checks on every route, MFA, and agent permission boundaries. Use when adding a route, an admin capability, a role or an agent permission.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Access control

Review and design access control for panels, admin APIs, tools and agents - least privilege, deny by default, role checks on every route, MFA, and agent permission boundaries. Use when adding a route, an admin capability, a role or an agent permission.

## When to use
- A new panel route, API endpoint or admin function is added.
- An agent or tool needs new permissions.

## Required tools
- aie config audit

## Procedure
1. List who can do what (role x action) before writing code.
2. Check every route enforces a permission (in the Delivery Hub: `require("<permission>")`); mutations keep CSRF and same-origin.
3. For agents, keep tools minimal (read-only agents without Edit/Write), destructive commands under ask/deny in .claude/settings.json.
4. Test the negative case (a role without the permission gets 403) and record audit events for writes.

## Best practices
- Deny by default; grant per action, not per page.
- Agents never widen their own permissions; changes to settings go through the owner.

## Limits and boundaries
- Do not test access control against production accounts.

## Checklist
- [ ] Role x action table written.
- [ ] Every route checks a permission.
- [ ] Negative tests exist.

## Done when
- Each new capability has a permission, a negative test and an audit event.

## Examples

WAF rule upload endpoint: only role `waf_admin`, loopback-only listener, every upload audited with rule ids and version.

## Related skills
`owasp-review`, `secrets-management`, `security-testing`
