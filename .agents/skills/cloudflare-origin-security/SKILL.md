---
name: cloudflare-origin-security
description: Make sure attackers cannot bypass Cloudflare and reach the origin directly - firewall to Cloudflare ranges or a tunnel, authenticated origin pulls, real client IP from CF-Connecting-IP only via trusted ranges, no origin IP leaks in DNS or mail. Use when the app sits behind Cloudflare or a review asks whether the origin is exposed.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Protecting the origin behind Cloudflare

Make sure attackers cannot bypass Cloudflare and reach the origin directly - firewall to Cloudflare ranges or a tunnel, authenticated origin pulls, real client IP from CF-Connecting-IP only via trusted ranges, no origin IP leaks in DNS or mail. Use when the app sits behind Cloudflare or a review asks whether the origin is exposed.

## When to use
- Designing or reviewing exposure of the origin server.
- Logs show traffic to the origin that did not come through Cloudflare.

## Required tools
- aie nginx lint
- aie compose audit
- aie logs analyze

## Procedure
1. Map every path to the origin: DNS records (proxied or DNS-only), published ports in Compose, host firewall, tunnel.
2. Restrict inbound 80/443 to Cloudflare's published IP ranges (or use a tunnel with no inbound ports); refresh the list from Cloudflare's official endpoint, do not hand-copy it.
3. Enable authenticated origin pulls (client certificate from Cloudflare verified at the origin) where the plan supports it.
4. Trust CF-Connecting-IP only when the connecting address is a Cloudflare range: `set_real_ip_from <range>` per range and `real_ip_header CF-Connecting-IP`.
5. Check DNS-only records (mail, ftp, old subdomains) and MX targets do not point at the origin IP.

## Best practices
- Treat the origin IP as sensitive; if it leaked, rotate it.
- Log $realip_remote_addr next to $remote_addr so bypass attempts are visible.

## Limits and boundaries
- Cloudflare account settings are outside this repository; report what must be checked there instead of claiming it is set.
- No scanning of the production origin from outside without the owner's written approval.

## Checklist
- [ ] Inbound restricted to Cloudflare or tunnel only.
- [ ] Real IP trusted only from Cloudflare ranges.
- [ ] No DNS record leaks the origin.

## Done when
- Each path to the origin is listed with its control and evidence (config line or owner confirmation).

## Examples

`mail.example.com` was a DNS-only A record on the same host as the shop - attackers resolved it and hit the origin directly; move mail or proxy the record and firewall the web ports.

## Related skills
`trusted-proxy-configuration`, `dns-management`, `tls-configuration`
