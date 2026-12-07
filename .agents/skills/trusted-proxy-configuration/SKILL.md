---
name: trusted-proxy-configuration
description: Get the real client IP safely through Cloudflare, the gateway and Docker networks - set_real_ip_from only for actual proxies, the right header, real_ip_recursive, and matching ProxyFix in the app - so rate limits and logs cannot be spoofed. Use when touching realip.conf, X-Forwarded-For handling or per-IP logic.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Trusted proxies and real client IP

Get the real client IP safely through Cloudflare, the gateway and Docker networks - set_real_ip_from only for actual proxies, the right header, real_ip_recursive, and matching ProxyFix in the app - so rate limits and logs cannot be spoofed. Use when touching realip.conf, X-Forwarded-For handling or per-IP logic.

## When to use
- Changing waf/conf/realip.conf or the app's proxy settings.
- Rate limits or logs show proxy IPs, or a client could spoof its IP.

## Required tools
- aie nginx lint
- aie waf analyze
- aie logs analyze

## Procedure
1. Draw the hop chain with addresses: client -> Cloudflare ranges -> origin gateway (Docker bridge) -> WAF -> app.
2. Trust exactly the addresses that connect to each hop: `set_real_ip_from` per proxy range; never 0.0.0.0/0.
3. Choose one header per hop (CF-Connecting-IP from Cloudflare, X-Forwarded-For from the internal gateway) and set `real_ip_recursive on` when there are several trusted hops.
4. Configure the app (werkzeug ProxyFix x_for=1) to trust only the WAF hop.
5. Test spoofing: send `X-Forwarded-For: 1.2.3.4` from an untrusted address on the local stack; the logged IP must stay the real one.

## Best practices
- Broad private ranges (10.0.0.0/8, 172.16.0.0/12) are acceptable only when the WAF port is not reachable from other tenants on those networks; prefer the exact Docker subnet.
- Log both $remote_addr and $realip_remote_addr.

## Limits and boundaries
- A header from an untrusted source is attacker data; never use it for allow-listing.

## Checklist
- [ ] Trusted ranges match the real proxies exactly.
- [ ] App and gateway agree on hop count.
- [ ] Spoofing test done locally or marked not run.

## Done when
- `aie nginx lint` shows no trust-all finding and the spoof test keeps the real IP.

## Examples

`set_real_ip_from 0.0.0.0/0` let any client set its IP via X-Forwarded-For and dodge the per-IP rate limit - narrowed to the Docker subnet.

## Related skills
`cloudflare-origin-security`, `reverse-proxy`, `network-segmentation`
