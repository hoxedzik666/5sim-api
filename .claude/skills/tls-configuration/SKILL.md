---
name: tls-configuration
description: Configure and review TLS for the gateway and origin - protocols, ciphers, certificates and chain, OCSP stapling, HSTS, session settings and private key handling - for both Cloudflare-to-origin and direct exposure. Use when adding or reviewing ssl_* directives or certificates.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# TLS configuration

Configure and review TLS for the gateway and origin - protocols, ciphers, certificates and chain, OCSP stapling, HSTS, session settings and private key handling - for both Cloudflare-to-origin and direct exposure. Use when adding or reviewing ssl_* directives or certificates.

## When to use
- Enabling HTTPS on the gateway or rotating certificates.
- A review asks whether origin TLS is strong enough.

## Required tools
- aie nginx lint
- aie compose audit

## Procedure
1. Inventory: where TLS terminates (Cloudflare edge, origin gateway, both), which certificate each hop presents and who validates it.
2. Set `ssl_protocols TLSv1.2 TLSv1.3;`, server-preferred modern ciphers for 1.2, `ssl_session_tickets off` unless keys rotate.
3. Mount certificates and keys read-only from a secret store or a volume with 0600 key permissions; never bake keys into images.
4. Add HSTS only after HTTPS works everywhere for that host, starting with a short max-age.
5. Run `aie nginx lint` (it flags SSLv3/TLSv1.0/1.1 and missing certificate files).

## Best practices
- With Cloudflare in front use Full (strict) mode and an origin certificate the edge validates.
- Track certificate expiry in monitoring, not in someone's calendar.

## Limits and boundaries
- Do not generate or upload production keys; describe the steps for the owner.
- Cipher advice ages; confirm against current guidance for the pinned OpenSSL.

## Checklist
- [ ] Only TLS 1.2 and 1.3 enabled.
- [ ] Keys mounted read-only, never in the image or the repository.
- [ ] Expiry monitored and HSTS rollout planned.

## Done when
- Lint passes and the termination diagram names every certificate and its validator.

## Examples

Origin served a self-signed certificate with Cloudflare set to Full (not strict) - any machine-in-the-middle at the origin network could impersonate it; switch to an origin CA certificate and Full (strict).

## Related skills
`cloudflare-origin-security`, `secrets-management`, `network-security`
