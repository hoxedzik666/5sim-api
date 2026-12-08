# Cloudflare and origin exposure (PROPOSED, not deployed)

Scope: every network path to the origin host of the `platform` stack, the control on each path,
and the owner checklist for the Cloudflare dashboard. Design: INFRA_V2 sections 5 and 8, ADR-016,
owner decision D6 (manual CSV export, **no Cloudflare API token anywhere in the stack**).

**Outside this repository** (the repository cannot show or enforce these; the owner confirms each one):
the Cloudflare account (DNS, tunnel public hostnames, SSL/TLS, WAF and rate-limit rules, IP lists,
managed transforms, Under Attack mode), the provider/cloud firewall in front of the host, the host's
real nftables/sshd/Docker settings, the origin IP address and its history, mail and other DNS
providers.

## 1. Paths to the origin and their controls

| # | Path | Control | Evidence in the repository | Owner must confirm |
|---|---|---|---|---|
| 1 | Internet -> Cloudflare -> tunnel -> `cloudflared` -> `waf-gateway:8080` | the only public HTTP path. Outbound-only tunnel; nothing listens on the public interface | `infra/compose.yml` cloudflared (no `ports:`), `infra/cloudflared/config.yml.example` | tunnel public hostnames mirror `config.yml.example` (section 2.2) |
| 2 | Internet -> origin IP TCP 80/443 (Cloudflare bypass) | **no listener**: no service publishes 80/443; host input chain default drop | `compose.yml`: the only `ports:` entry is mgmt-gateway on `${WG_ADDR:-10.66.0.1}:443`; `host/nftables.conf.example` input `policy drop` | nftables loaded; provider firewall allows inbound UDP 51820 only; `ss -tlnp` on the host shows no TCP listener on the public address and nothing at all on 80 |
| 3 | L2 neighbour routing to container addresses 172.30.x.y through the host | forward chain drops new connections arriving on the public interface | `host/nftables.conf.example` (`iifname $PUB_IF ct state new drop`) | `PUB_IF` set to the real interface name; Docker >= 28 adds its own direct-routing protection as well |
| 4 | Forged `CF-Connecting-IP` from anything other than cloudflared | real IP trusted only from `172.30.0.10/32` (cloudflared's fixed address), `real_ip_recursive off`, `X-Forwarded-For` never used | `infra/gateway/realip.conf` (owned by the OpenResty engineer, read here), `compose.yml` cloudflared `ipv4_address: 172.30.0.10` | managed transform "Remove visitor IP headers" OFF (else the header is missing; the gateway's missing-header guard then skips scoring); Pseudo IPv4 OFF |
| 5 | Containers on `edge` impersonating cloudflared | `edge` has exactly two members, both with fixed addresses (.10, .20); no dynamic member can be handed .10 | `compose.yml` networks/edge comment | never add a service to `edge` |
| 6 | Management `10.66.0.1:443` | published on the WireGuard address only; forward chain drops it unless it arrived on `wg0`; `allow 10.66.0.0/24`; **mTLS client certificate** required (D3); panel login + TOTP | `compose.yml` mgmt-gateway, `host/nftables.conf.example` (M1), `mgmt/nginx.conf` | WireGuard up before Docker (`host/docker-after-wg.conf`), Docker `"userland-proxy": false` |
| 7 | WireGuard UDP 51820 on the origin IP | silent to unauthenticated packets; per-peer PresharedKey; **not in DNS** (a UDP flood there bypasses Cloudflare) | `wireguard/*.example` | no DNS record (Cloudflare or elsewhere) names the endpoint; clients use the raw IP or a private name |
| 8 | SSH | `ListenAddress 10.66.0.1`, keys only; input chain allows 22 only from `wg0` | `host/nftables.conf.example`, INFRA_V2 8 | `sshd -T | grep -i listenaddress` shows only 10.66.0.1; console access tested before enabling |
| 9 | IPv6 | nftables `inet` table covers IPv6; Docker IPv6 not enabled; no AAAA record points at the origin | `host/nftables.conf.example` | provider IPv6 firewall equivalent; no DNS-only AAAA |
| 10 | Outbound traffic revealing the origin IP | `egress-hub` (web, worker, worker-telegram) calls webhooks, Telegram and 5SIM from the host's public IP; every other network is internal | `compose.yml` networks | accepted residual: an observer of those calls learns the IP. Knowing it opens no TCP port (paths 2, 3); the exposure is volumetric UDP/IP floods. If that matters, route egress through a proxy/WARP (new ADR) |
| 11 | Stolen tunnel token | token is a Docker secret (`--token-file`), never in Env or git | `compose.yml` cloudflared `secrets: [tunnel_token]` | dashboard shows exactly one connector, from the origin; rotate the token on any unknown connector (section 2.6) |
| 12 | Cloudflare API credentials | none exist (D6): no `cf-exporter`, no `egress-cf`, no token secret | `compose.yml` header | no API token created "for later" |

## 2. Owner checklist (Cloudflare dashboard)

Tick each item and keep the date; re-check after any DNS or plan change.

### 2.1 DNS
- [ ] Every record for the public apps is **Proxied** (orange cloud). The app hostnames are CNAMEs to
      the tunnel (`<tunnel-id>.cfargotunnel.com`), created by the tunnel's public-hostname setup.
- [ ] **No DNS-only (grey) A/AAAA/CNAME record resolves to the origin IP** - check old names (`mail`,
      `ftp`, `cpanel`, `direct`, `origin`, `dev`, `staging`, wildcard records).
- [ ] **MX** records do not point at the origin (mail is hosted elsewhere); SPF (`TXT v=spf1`) has no
      `ip4:`/`ip6:` entry with the origin IP; no other TXT record contains it.
- [ ] No record for `*.internal` names or for the WireGuard endpoint.
- [ ] If the origin IP was ever published (old A record, mail headers, historical DNS services),
      treat it as leaked: section 2.7.

### 2.2 Tunnel
- [ ] One tunnel; public hostnames exactly as `infra/cloudflared/config.yml.example`: each app host
      -> `http://waf-gateway:8080`, Host header unchanged (no `httpHostHeader`), connect timeout 5 s;
      the catch-all is `http_status:404`. No management (`*.internal`) hostname, no other services.
- [ ] Connectors: exactly one, from the origin. Notifications on tunnel health enabled.

### 2.3 SSL/TLS and edge
- [ ] SSL/TLS mode **Full (strict)** for the zone (tunnel traffic does not depend on it; it guards any
      proxied record outside the tunnel); Always Use HTTPS on; minimum TLS 1.2; TLS 1.3 on.
- [ ] HSTS at the edge only after HTTPS works for every app host (start with a short max-age).
- [ ] Managed transforms: **"Remove visitor IP headers" OFF**; "Add visitor location headers" optional
      (`CF-IPCountry` is sent anyway). Network: **Pseudo IPv4 OFF**.
- [ ] Caching only for `/static/` (cache rule); never for `/d/*` or any dynamic path.

### 2.4 WAF, rate limiting, bots, DDoS
- [ ] Managed WAF ruleset on (Cloudflare Managed Ruleset / Free managed ruleset, depending on plan).
- [ ] One rate-limiting rule per app host (start in log/simulate where the plan allows), e.g. on
      `POST /d/*/claim`, stricter than the origin limits (INFRA_V2 6.8) so floods stop at the edge.
- [ ] Bot Fight Mode (or Super Bot Fight Mode) on; verify it does not break the buyer flow.
- [ ] **Under Attack mode** is the DDoS runbook switch (Security > Settings, or a configuration rule
      per host). Volumetric attacks are Cloudflare's job; the origin WAF deceives, it does not absorb.
- [ ] HTTP DDoS attack protection at its default (or higher) sensitivity.

### 2.5 Manual IP list import (D6)
The WAF panel lists `confirmed` + exportable IPs and offers a CSV. There is no API integration.
- [ ] Create one account-level **IP list** (Manage Account > Configurations > Lists), e.g.
      `waf_confirmed`.
- [ ] Import the CSV from the panel (list > Upload CSV). Check the current Cloudflare format before
      the first import (IP or CIDR in the first column, optional description in the second) and the
      plan's limits on list items and allowed IPv6 prefix lengths; the panel's CSV must match.
- [ ] Use it in a WAF custom rule, e.g. `ip.src in $waf_confirmed` -> Managed Challenge (or Block).
      Note: an edge block reveals detection to the attacker (INFRA_V2 5); the origin keeps deceiving.
- [ ] Review and prune the list on each import; entries never expire on their own.

### 2.6 Token and account hygiene
- [ ] Tunnel token rotation runbook known (Zero Trust > Networks > Tunnels > the tunnel > refresh
      token; write the new token to `infra/secrets/tunnel_token`, restart `cloudflared` - owner step).
- [ ] Cloudflare account has 2FA for every member; no API tokens exist for this zone/account that the
      stack would use (D6).

### 2.7 Origin IP leaked or attacked directly
1. Confirm: provider traffic graphs show traffic to the origin IP that is not tunnel/WireGuard.
2. Nothing listens on TCP, so a leak alone opens no HTTP path (section 1, paths 2-3). For a flood:
   ask the provider for upstream filtering and move to a **new public IP** (new instance or floating
   IP): the tunnel reconnects by itself (outbound), only the WireGuard endpoint in the client configs
   changes. Never publish the new IP in DNS.
3. Find the leak (DNS-only record, MX/SPF, outbound calls - path 10, old records) and close it first.

## 3. Findings from this review (2026-12-07)

| Finding | Status |
|---|---|
| Forward chain did not drop new connections from the public interface to Docker bridges (direct routing to 172.30.x.y by an L2 neighbour on Docker < 28) | fixed in `host/nftables.conf.example` |
| `gateway/realip.conf` comment lists `waf-control` among waf-gateway's networks; the gateway is on `edge`, `app-hub-public` and `waf-gw` | doc drift in a file owned by the OpenResty engineer; reported, behaviour unaffected |
| waf-gateway listens on 8080 on all its networks, so `shop` (app-hub-public) and `waf-redis` (waf-gw) can reach it | accepted: their `CF-Connecting-IP` is ignored (not from .10) and they are scored under their own container address |
| Outbound calls from `egress-hub` reveal the origin IP | accepted residual (path 10) |
| Old stack (`docker-compose.yml`, WAF overlay) publishes 127.0.0.1:5000/5001/8080 | loopback only; not reachable from outside; removed when the `platform` stack replaces it |

Not verified here: anything in the Cloudflare account, the real host firewall and sshd, live
traffic. No scan of the origin was run (policy: no scanning without the owner's written approval).
