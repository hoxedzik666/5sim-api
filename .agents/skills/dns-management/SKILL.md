---
name: dns-management
description: Plan and review DNS changes for the services - proxied versus DNS-only records, TTLs for migrations, CAA, DNSSEC, SPF/DKIM/DMARC and avoiding origin leaks or dangling records. Use before changing records or when reviewing a domain's exposure.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# DNS management

Plan and review DNS changes for the services - proxied versus DNS-only records, TTLs for migrations, CAA, DNSSEC, SPF/DKIM/DMARC and avoiding origin leaks or dangling records. Use before changing records or when reviewing a domain's exposure.

## When to use
- Moving a service, adding a subdomain or changing providers.
- Reviewing whether DNS exposes infrastructure or allows takeover.

## Required tools
- aie diag report

## Procedure
1. Export or list the current zone (from the owner or provider UI) and mark each record proxied, DNS-only or third-party.
2. Lower TTL (for example 300s) a full old-TTL period before a migration; raise it again after.
3. Remove dangling CNAMEs that point at deprovisioned third-party resources (subdomain takeover risk).
4. Add CAA records naming the CAs actually used; enable DNSSEC when the registrar supports it.
5. Write the change as a before/after table for the owner to apply.

## Best practices
- Keep mail records off the web origin's IP.
- Record who owns each record and why it exists.

## Limits and boundaries
- This repository has no DNS automation; changes are proposals applied by the owner. Do not query or modify production DNS with credentials you were not given.

## Checklist
- [ ] Every record classified and owned.
- [ ] No dangling or origin-leaking records.
- [ ] Migration TTL plan written.

## Done when
- The owner has a before/after table and a rollback (old values) for the change.

## Examples

A CNAME `old.example.com -> shop-old.herokuapp.com` with the app deleted is claimable by anyone; delete the record.

## Related skills
`cloudflare-origin-security`, `tls-configuration`, `infrastructure-deployment-review`
