# Domain, DNS and TLS for the public site (D12)

Status: **PROPOSED — not applied.** All Cloudflare settings are made by the owner in the dashboard;
nothing in the stack holds a Cloudflare API token (D6). The domain is the placeholder
`PUBLIC_HOST=shop.example.com` until the owner names the real one (D12).

## 1. One variable: `PUBLIC_HOST`

The single source is `PUBLIC_HOST` in `/etc/platform/platform.env` (root 0600, non-secret compose
interpolation values, read by `infra/deploy`). deploy.sh's preflight requires it to be a valid
lowercase host name, warns while it is the placeholder, and refuses the placeholder when
`REQUIRE_REAL_DOMAIN=1` is set in `/etc/platform/deploy.conf`; the smoke check sends
`Host: $PUBLIC_HOST` through the gateway.

Where the host name is used today, and how each follows the variable:

| Place | Today | Target |
|---|---|---|
| `/etc/platform/platform.env` | `PUBLIC_HOST=...` | **the one place to edit** |
| Hub `PUBLIC_BASE_URL` (delivery links, `app/config.py:87`) | in the hub `.env` | `infra/compose.yml` sets `PUBLIC_BASE_URL: https://${PUBLIC_HOST:?}` on `shop` and `web` (required change, deploy runbook section 9) |
| WAF app registry `apps.json` `hosts` (`waf/apps/apps.example.json`) | `shop.example.com` | the WAF panel's published config (signed snapshot, D4) or the mounted `apps.json` must list `PUBLIC_HOST`; proposal for the OpenResty/panel owners: render the hub entry's `hosts` from `PUBLIC_HOST` at publish/start time |
| Tunnel public hostname | dashboard (mirrors `infra/cloudflared/config.yml.example`) | dashboard: `PUBLIC_HOST` -> `http://waf-gateway:8080` |
| DNS record | dashboard | section 2 |

### Switching the placeholder to the real domain (owner, in order)

1. Add the zone to Cloudflare (or use an existing one); DNSSEC on (section 4).
2. Tunnel > Public hostnames: add `<real host>` -> `http://waf-gateway:8080` (this creates the
   proxied CNAME). Keep `shop.example.com` out of the real zone.
3. Edit `PUBLIC_HOST=<real host>` in `/etc/platform/platform.env`; set `REQUIRE_REAL_DOMAIN=1` in
   `/etc/platform/deploy.conf`.
4. WAF panel: change the hub app's `hosts` to the real host and publish (owner + step-up), or update
   the mounted `apps.json` - until this step the gateway answers the real host with the `default`
   decoy.
5. Redeploy the current release (`deploy.sh <current tag>` or the Deploy workflow): `shop`/`web`
   pick up `PUBLIC_BASE_URL`, the smoke check now uses the real host.
6. Verify (section 6), then HSTS (section 3) and CAA (section 4).

## 2. DNS records in Cloudflare

| Name | Type | Content | Proxy |
|---|---|---|---|
| `PUBLIC_HOST` (e.g. `shop`) | CNAME | `<tunnel-id>.cfargotunnel.com` (created by the tunnel public hostname) | **Proxied** (required: a tunnel CNAME only works proxied) |
| apex (if the shop is on the apex) | CNAME (flattened) | same | Proxied |
| `@` | CAA | section 4 | - |
| mail records | MX/TXT | the mail provider only; no `ip4:` of the origin in SPF | DNS only |

Never: an A/AAAA record with the origin IP (proxied or not), a record for the WireGuard endpoint,
`*.internal` names, or a wildcard that could resolve to the origin. Full checklist:
`infra/CLOUDFLARE.md` 2.1.

## 3. TLS mode, and why Full (strict) is not what protects the tunnel

- Cloudflare's SSL/TLS encryption mode (Off / Flexible / Full / Full (strict)) controls how the edge
  connects to an **origin server address** for proxied records. Traffic for a tunnel hostname does
  not go to an origin address: the edge hands it to `cloudflared` over the tunnel connection that
  `cloudflared` opened outbound and authenticated with the tunnel token (TLS/QUIC to Cloudflare).
  From `cloudflared` to the service the protocol is whatever the ingress rule says - here plain HTTP
  to `waf-gateway:8080` inside the `edge` Docker network, which never leaves the host. So the zone's
  mode setting does not apply to the tunnel route, and "Full (strict) to the tunnel" in
  `INFRA_V2.md` 5 / `infra/CLOUDFLARE.md` 2.3 is a wording drift (reported).
- Still set the zone to **Full (strict)**: if a proxied record ever points at a real origin address
  by mistake, Cloudflare then refuses to connect without a valid certificate instead of silently
  using plain HTTP (Flexible) or accepting any certificate (Full). It costs nothing for the tunnel.
- Edge: **Always Use HTTPS** on, **Minimum TLS 1.2**, TLS 1.3 on, Automatic HTTPS Rewrites on,
  Universal SSL (edge certificate) active for `PUBLIC_HOST`.
- No origin certificate is needed for the tunnel path. (The management plane uses its own private CA
  on WireGuard - `infra/pki/` - and is never published through Cloudflare.)

### HSTS

One place only - prefer the Cloudflare edge (SSL/TLS > Edge Certificates > HSTS), since the edge
terminates TLS. The hub can also send HSTS (`ENABLE_HSTS=true` -> `max-age=31536000;
includeSubDomains`, `app/common/security.py:69`): if both are on, the browser sees the edge header,
and `includeSubDomains` from the app would cover every subdomain of the registered domain - only
enable it when every subdomain is HTTPS.

Staged: `max-age=300` (5 min) -> 1 day -> 1 week -> 6 months -> 1 year, each after checking every
host of the zone works over HTTPS; `includeSubDomains` only when all subdomains are HTTPS;
`preload` only as a deliberate last step (removal from preload lists takes months).

## 4. CAA and DNSSEC

CAA limits which CAs may issue certificates for the zone. With Universal SSL, Cloudflare adds the
CAA records for the CAs it uses automatically as soon as any CAA record exists; add your own explicitly
so the intent is visible:

```
example.com.  CAA 0 issue "letsencrypt.org"
example.com.  CAA 0 issue "pki.goog"
example.com.  CAA 0 issuewild ";"
example.com.  CAA 0 iodef "mailto:<security contact>"
```

Check the current list of CAs Cloudflare uses for Universal/Advanced certificates in its
documentation before adding records (it has changed over time; e.g. `ssl.com`, `sectigo.com`); a
missing CA blocks renewals. `issuewild ";"` forbids wildcard certificates unless one is ordered on
purpose. Enable **DNSSEC** in Cloudflare and add the DS record at the registrar.

## 5. Origin protection (why the origin cannot be reached around Cloudflare)

| Control | Evidence in the repository |
|---|---|
| No inbound TCP listener on the public interface; only the tunnel (outbound) carries public HTTP | `infra/compose.yml`: cloudflared has no `ports:`; the only published port is mgmt-gateway on `10.66.0.1:443` |
| Host firewall input default drop; UDP 51820 only; forward drops new connections from the public interface | `infra/host/nftables.conf.example` (installed by `bootstrap-debian13.sh --only nftables`) |
| Docker binds unaddressed publishes to loopback, no userland proxy | `infra/host/docker-daemon.json` (`ip: 127.0.0.1`, `userland-proxy: false`) |
| Real client IP trusted only from cloudflared's fixed address | `infra/gateway/realip.conf`, compose `ipv4_address: 172.30.0.10` |
| SSH only on WireGuard, keys only | `infra/host/sshd-platform*.conf` |

## 6. Verification (owner; never scan third-party hosts)

```bash
dig +short "$PUBLIC_HOST"                    # Cloudflare anycast addresses, never the origin IP
dig +short CAA <zone>                        # CAA records present
curl -sI "https://$PUBLIC_HOST/healthz" | grep -iE '^(HTTP|server|cf-ray|strict-transport)'
                                              # 200, server: cloudflare, cf-ray present, HSTS as staged
curl -sI "http://$PUBLIC_HOST/" | head -1     # 301/308 to https (Always Use HTTPS)
# From a machine OUTSIDE WireGuard, against YOUR origin IP only:
curl -m 5 -sS "http://<origin-ip>/"  ; curl -m 5 -ksS "https://<origin-ip>/"   # both must time out
# On the host:
sudo ss -tlnp                                 # no listener on the public address; 10.66.0.1:22/443 only
sudo nft list table inet platform | head -20
```

Zero Trust > Tunnels: exactly one connector, from the origin. Re-check DNS for old grey-cloud records
after any zone change (`infra/CLOUDFLARE.md` 2.1).
