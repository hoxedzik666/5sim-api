# infra/ — infrastructure v2 skeleton (PROPOSED, not deployed)

Binding design: [`.docs/architecture/INFRA_V2.md`](../.docs/architecture/INFRA_V2.md) (ADR-014..017).
Nothing in this directory has been started or deployed. Deployment, host changes and anything that
affects availability are owner steps (`ai-engineering/canonical/policies/agent-security-policy.md`).

## Files

| File | What it is | Installed where (owner) |
|---|---|---|
| `compose.yml` | Full target topology (INFRA_V2 2.1/2.2): cloudflared, waf-gateway, hub (migrate, shop, web, worker, worker-telegram, scheduler, db, redis), waf-redis, waf-db, event-sink, waf-panel, infra-admin, infra-status, socket-proxy, mgmt-gateway; profiles `observability` (grafana) and `cloudflare` (cf-exporter). Fixed subnets, hardening anchors, file secrets | Compose project `platform` |
| `gateway/realip.conf` | Real client IP: `CF-Connecting-IP` trusted only from cloudflared's `172.30.0.10/32`, `real_ip_recursive off` | over `/etc/openresty/waf/conf/realip.conf` in waf-gateway |
| `gateway/waf.conf` | http-level include replacing the image's v1 server block: header buffers, loopback health server, includes `limits.conf` and `apps.d/*.conf` | over `/etc/openresty/waf/conf/waf.conf` |
| `gateway/limits.conf` | `limit_req_zone` / `limit_conn_zone` per app (6.8), honest 429 status | `/etc/openresty/infra/` |
| `gateway/apps.d/hub.conf` | Public server for `shop.example.com`: allow-list of shop routes proxied to `hub_shop`, `deny_paths` and everything else to the decoy, `never_deceive` note for `/d/`, 6.8 limits and timeouts | `/etc/openresty/infra/apps.d/` |
| `gateway/apps.d/00-default.conf` | Default server: unknown hosts get the decoy, no upstream | `/etc/openresty/infra/apps.d/` |
| `gateway/snippets/decoy.conf` | `@waf_decoy` (static 404-shaped page, TODO `waf.deception`) and `@waf_cheap_429` | `/etc/openresty/infra/snippets/` |
| `gateway/snippets/proxy-hub.conf` | Proxy to `hub_shop` with every forwarding header overwritten, 6.8 upstream timeouts | `/etc/openresty/infra/snippets/` |
| `mgmt/nginx.conf` | Management gateway: 8443 TLS (private `.internal` CA), `ssl_reject_handshake` default server, no port 80, per-peer `allow` lines, `waf.internal` / `infra.internal` / `hub-admin.internal` / `grafana.internal`, lazy upstream DNS, security headers. Plain nginx (no Lua WAF yet) | over the image's `nginx.conf` in mgmt-gateway |
| `cloudflared/config.yml.example` | Tunnel ingress: `shop.example.com -> http://waf-gateway:8080`, catch-all `http_status:404`. For the token-run tunnel the owner mirrors it in the dashboard | reference / locally managed tunnel |
| `wireguard/wg0.conf.example` | Server `10.66.0.1/24`, port 51820, one peer `10.66.0.10/32` with PresharedKey; placeholders only | `/etc/wireguard/wg0.conf` (0600) |
| `wireguard/client.conf.example` | Client: `AllowedIPs = 10.66.0.1/32`, endpoint placeholder, keepalive 25 | client device |
| `host/nftables.conf.example` | `inet` table: input default drop (lo, established, UDP 51820, wg0 -> 22/443, rate-limited ICMP/ICMPv6); forward rules for the published 10.66.0.1, peer and bridge egress limits; no `flush ruleset`; daemon.json and rp_filter notes | `/etc/nftables.conf` |
| `host/docker-after-wg.conf` | systemd drop-in: Docker `After=`/`Wants=` `wg-quick@wg0` and nftables | `/etc/systemd/system/docker.service.d/after-wg.conf` |
| `.gitignore` | Keeps `secrets/`, `mgmt/tls/`, filled-in WireGuard/cloudflared/nftables files out of git | - |

Not in the repository, created by the owner (never by an agent): `infra/secrets/<name>` (one file
per Compose secret listed in `compose.yml`), `infra/mgmt/tls/server.crt` + `server.key`, the
filled-in WireGuard and nftables files.

## Validate

Run from the repository root.

```bash
python3 ai-engineering/bin/aie compose audit infra/compose.yml --format text
python3 ai-engineering/bin/aie nginx lint infra/gateway/waf.conf --map /etc/openresty/infra=infra/gateway
python3 ai-engineering/bin/aie nginx lint infra/mgmt/nginx.conf
python3 -c "import yaml; yaml.safe_load(open('infra/compose.yml'))"
nft -c -f infra/host/nftables.conf.example
```

Engine validation (`docker compose config --quiet`) loads `env_file ../.env`. Agents must not read
`.env`, so validate a copy with a dummy env file (as done for this skeleton):

```bash
S=$(mktemp -d) && mkdir -p "$S/infra" && cp -r infra/. "$S/infra/" && printf 'DUMMY=1\n' > "$S/.env"
(cd "$S" && HUB_TAG=t WAF_TAG=t PANEL_TAG=t POSTGRES_DB=d POSTGRES_USER=u \
  docker compose -f infra/compose.yml --profile observability --profile cloudflare config --quiet)
```

Owner, for real use: interpolation values come from the shell or `--env-file`, e.g.
`docker compose --env-file infra/platform.env -f infra/compose.yml config --quiet` with
`HUB_TAG`, `WAF_TAG`, `PANEL_TAG`, `POSTGRES_DB`, `POSTGRES_USER` (+ optional `WAF_MODE`, `WG_ADDR`,
`INFRA_ALLOW_RESTARTS`, `HUB_PG_VOLUME`, `HUB_BACKUPS_VOLUME`). No secrets in that file.

Secret files: Compose (non-Swarm) bind-mounts each file as-is (owner/mode are not changed). Keep
`infra/secrets/` at mode 0700 owned by root and make each file readable by the container user that
needs it (postgres 70, redis 999, panels 10001, cloudflared nonroot 65532, grafana 472), e.g. 0444
inside the 0700 directory. Redis passwords: letters and digits only (they go into a redis.conf line).
`hub_db_password` / `hub_redis_password` must equal `POSTGRES_PASSWORD` / `REDIS_PASSWORD` in `../.env`
(two copies until the app reads `*_FILE`).

### Known audit results (accepted with reasons)

| Finding | Where | Why it stays |
|---|---|---|
| CRITICAL `docker-socket` | socket-proxy | By design (INFRA_V2 2.1): the only socket mount, reachable only by infra-status on the internal `socket` network. Needs the owner's written exception to the docker-infrastructure standard (section 2.4 says "never") |
| HIGH `literal-secret` | db, waf-db (`POSTGRES_PASSWORD_FILE`), grafana (`GF_SECURITY_ADMIN_PASSWORD__FILE`) | False positive: the value is the path `/run/secrets/<name>` of a Compose secret, which is the required mechanism. Proposed tool fix: skip keys ending in `_FILE`/`__FILE` whose value starts with `/run/secrets/` |
| MEDIUM `lua-package-path`, LOW `server-tokens` | gateway fragments | Both are set in the image's `waf/conf/nginx.conf`, which the fragment lint does not see |

## Rollout mapping (INFRA_V2 9)

| Phase | Files used | Notes |
|---|---|---|
| 0 Host | `host/nftables.conf.example`, `host/docker-after-wg.conf`, `wireguard/*.example`, daemon.json note | `scripts/backup.sh` first; test from a console session |
| 1 Edge | `cloudflared/config.yml.example`, `gateway/realip.conf` (replace the v1 realip before the tunnel goes live) | can run against the current WAF overlay |
| 2 Networks | `compose.yml` hub services and networks, `gateway/*` | stop the old stack's `db` before this stack's `db` starts (same volume); drain RQ queues (new redis volume) |
| 3 WAF control | waf-redis, waf-db, event-sink | waf-db backup added to the backup job |
| 4 Panels | mgmt-gateway, `mgmt/nginx.conf`, waf-panel, infra-admin, infra-status, socket-proxy, grafana | images do not exist yet; test from outside WireGuard: closed |
| 5-7 Deception | `gateway/snippets/decoy.conf`, `apps.d/*` | static decoy until `waf.deception` is wired |
| 8 Next app | new `apps.d/<app>.conf`, `app-<n>-public`, `admin-<n>`, `data-<n>` networks | `docker-service-onboarding` workflow |

Rollback for every phase: the previous compose files in the repository root are unchanged.

## Status

| Item | Written | Statically audited | Started / deployed |
|---|---|---|---|
| `compose.yml` | yes | `aie compose audit` (findings above); `docker compose config --quiet` on a copy with dummy env: passes | not started |
| `gateway/*` | yes | `aie nginx lint` (with `--map`): no high findings | not started; never run under `openresty -t` |
| `mgmt/nginx.conf` | yes | `aie nginx lint`: no findings | not started; never run under `openresty -t` |
| `cloudflared/config.yml.example` | yes | YAML only | not started |
| `wireguard/*.example` | yes | no validator run | not started |
| `host/nftables.conf.example` | yes | `nft -c -f`: passes | not installed |
| `host/docker-after-wg.conf` | yes | no validator (drop-in alone) | not installed |
| Images `waf-panel`, `infra-admin`, `infra-status` | no | - | not started (do not exist) |
| Lua: real-IP guard, IPv6 /64 keys, `never_deceive`, `waf.deception` wiring, Ed25519 verify | no | - | not started (TODOs in the configs) |
