# infra/ — infrastructure v2 (PROPOSED, not deployed)

Binding: [`.docs/architecture/INFRA_V2_CONTRACTS.md`](../.docs/architecture/INFRA_V2_CONTRACTS.md)
(interfaces, owner decisions D1–D12) and [`.docs/architecture/INFRA_V2.md`](../.docs/architecture/INFRA_V2.md)
(design, ADR-014..017). Nothing in this directory has been started or deployed. Deployment, host
changes, secret creation and anything that affects availability are owner steps
(`ai-engineering/canonical/policies/agent-security-policy.md`).

## Installer (ADR-019, owner-run; PROPOSED, not run on a real host yet)

`sudo ./install.sh` (repository root -> `installer/install.sh`, `installer/lib.sh`, `installer/checks.sh`)
takes a clean Debian 13 host to a running and checked `compose.yml` stack. It runs in resumable phases:
preflight, answers, host, secrets, images, registry, pki, platform, up, seed, test, owners, summary.
State is kept in `/var/lib/platform/install.state`. It asks only for what it cannot generate: domain,
owner e-mail, mode, Cloudflare token and PKI passphrases. It does not run WireGuard, sshd or nftables
changes and does not publish the WAF config; it prints those as next steps. Owner guide:
[`.docs/operations/install.md`](../.docs/operations/install.md).

```bash
sudo ./install.sh --dry-run                    # plan only, changes nothing (also works without root)
sudo ./install.sh                              # interactive
sudo ./install.sh --answers FILE --mode tunnel --yes   # FILE like installer/answers.example
sudo ./install.sh --from up                    # re-run a phase and everything after it
bash infra/installer/tests/run.sh              # test suite (no root, no Docker)
```

## Try it locally in one command (development only)

`infra/install-local.sh up` brings the whole stack up **connected exactly like the test deployment**
and prints how to reach it: the shop through the WAF at `http://shop.localhost:8088/` (no setup), and
the three management panels at `https://waf.internal/`, `https://infra.internal/` and
`https://hub-admin.internal/` over the mTLS management gateway (host names, the private CA and the
client certificate it points you at). It wraps the test driver below (Compose project `v2test`,
throwaway material in a scratch directory **outside** the repository, localhost only) — it is **not**
a production installer. The real VPS path is the owner runbook further down plus `infra/deploy/*`.

```bash
infra/install-local.sh up                 # build if needed + start + seed the hub + print access
infra/install-local.sh up --create-owners # also create the panel owners head-less (demo; else use the /setup wizard)
infra/install-local.sh up --hosts         # also add the local host names to /etc/hosts (sudo, idempotent)
infra/install-local.sh status             # running services + access summary
infra/install-local.sh down [--purge]     # stop the v2test stack (only it); --purge also deletes the scratch dir
```

First-run owner creation uses each panel's `/setup` wizard (one-time code from the panel CLI); the
installer prints the codes. `--create-owners` is the head-less shortcut for a demo.

## Production first install

The root `./install.sh` and `infra/installer/` are an uncommitted first-install draft. Do not treat
them as deployed or production-ready. The owner selected deployment contract D11 for this project:
production images must come from the release workflow, and production containers must start only
through the manually approved GitHub Actions **Deploy** workflow. Review
`.docs/operations/install.md` and `.docs/architecture/PLATFORM_INSTALLER_AND_SITE_BUILDER.md` against
that contract before running the draft. The local `infra/install-local.sh` remains test-only.

## Files

| File | What it is | Installed where (owner) |
|---|---|---|
| `compose.yml` | Full target topology: cloudflared, waf-gateway, hub (migrate, shop, web, worker, worker-telegram, scheduler, db, redis), waf-redis, waf-db, panels-migrate, event-sink, waf-publisher, waf-panel, infra-admin, infra-status, socket-proxy, mgmt-gateway. Fixed subnets, hardening anchors, one file secret per service per credential | Compose project `platform` |
| `waf-redis/start.sh` | waf-redis entry point: ACL file on tmpfs from the per-user secrets (SHA-256 hashes, `default` off, contract 4), then `redis-server` | mounted read-only |
| `waf-db/initdb/10-roles.sh` | Creates LOGIN roles `waf_panel`, `waf_publisher`, `event_sink`, `infra_admin` from their secret files (server-side `pg_read_file`, `format('%I','%L')`, logging off) - nothing else (contract 3) | mounted read-only at `/docker-entrypoint-initdb.d` |
| `mgmt/nginx.conf` | Management gateway (D3, contract 7): TLS 1.2/1.3, **mTLS** (`ssl_verify_client on`, client CA, CRL, depth 1), `waf.internal` / `infra.internal` / `hub-admin.internal`, unknown host 444, overwritten `X-Client-Verify` / `X-Client-Cert-CN` / `X-Forwarded-*` / `X-Request-Id`, `allow 10.66.0.0/24`, limits, query-free access log, loopback health on 8080; after mTLS the Lua WAF on the management plane (ADR-018, monitor, no payload excerpts) | over the image's `nginx.conf` in mgmt-gateway |
| `pki/pki.sh`, `pki/README.md` | Owner-run offline PKI: name-constrained server CA, separate client CA, server certificate, per-device PKCS#12, revocation/CRL | run on the CA machine; output outside the repository |
| `host/platform-status.sh` + `.service` + `.timer` | Writes `wireguard.json` / `backups.json` / `certs.json` (contract 6) every minute into `/var/lib/platform/status` (root:10001, 0750/0640) | `/usr/local/sbin/platform-status`, `/etc/systemd/system/` |
| `host/platform-status.env.example`, `host/wg-peers.map.example` | Configuration and the WireGuard peer-name map for the status script | `/etc/platform/` (root 0600) |
| `host/nftables.conf.example` | `inet platform` table: input default drop (UDP 51820, wg0 -> 22/443), forward: no new connections from the public interface, management address only via wg0, bridge egress limits | `/etc/nftables.conf` (or an include) |
| `host/docker-after-wg.conf` | systemd drop-in: Docker after `wg-quick@wg0` and nftables | `/etc/systemd/system/docker.service.d/` |
| `cloudflared/config.yml.example` | Tunnel ingress (mirror in the dashboard for a token-run tunnel) | reference |
| `wireguard/wg0.conf.example`, `client.conf.example` | Server and client templates, placeholders only | `/etc/wireguard/wg0.conf` (0600), devices |
| `CLOUDFLARE.md` | Every path to the origin with its control, owner checklist for the Cloudflare dashboard, D6 CSV import | - |
| `gateway/*` | Public gateway config (OpenResty engineer's scope) | waf-gateway |
| `panels/*` | Panel design system and mockup (design scope) | - |
| `.gitignore` | `secrets/`, `mgmt/tls/`, PKI output and key material, filled-in host/WireGuard/cloudflared files | - |
| `compose.monitoring.yml`, `monitoring/**` | D9 overlay: Prometheus, Alertmanager (Telegram), Loki, Grafana, Alloy (host journal), node-exporter, Postgres/Redis exporters, blackbox probes; networks 172.30.20-23.0/24 (onboarding slot 1 is reserved for them); no Docker socket, no published ports. Integration steps in `monitoring/integration/` | `docker compose ... -f compose.yml -f compose.monitoring.yml` |
| `socket-proxy/haproxy.cfg` | Docker API allow-list for infra-status (D1/D2, section "Docker socket exception") | mounted read-only in socket-proxy |
| `backup/**` | D10 restic off-site backups, restore-verify, systemd units, drill (`.docs/operations/backup-and-restore.md`) | `/usr/local/lib/platform-backup` via `backup/install.sh` |
| `deploy/**`, `host/bootstrap-debian13.sh`, `host/*platform*` | D11 deploy/rollback scripts, SSH gate, Debian 13 bootstrap and host hardening (`.docs/operations/deploy-and-rollback.md`) | `/usr/local/lib/platform-deploy`, `/etc/...` via the bootstrap |
| `../install.sh`, `installer/**` | First-install draft and its local tests; must retain D11 and owner-only host controls before use | not deployed |
| `test/**` | Local runtime test of the whole stack (`test/README.md`, checks 1-8) | test only |
| `install-local.sh` | One-command local bring-up of the connected stack (wraps `test/run.sh`, browse + seed + access summary + first-run codes). Development only; not a production installer | local only |
| `../panels/Dockerfile` | `platform-panels` image: multi-stage, `python:3.13-slim-bookworm` (same as the hub), uid/gid 10001, code root-owned, `HOME=/tmp`, `HEALTHCHECK NONE` (Compose defines checks) | built from the repository root |

## Services, networks and reachability

| Service | Plane | Networks | Published | Health |
|---|---|---|---|---|
| cloudflared | public | edge (fixed 172.30.0.10) | none | `cloudflared tunnel ready` |
| waf-gateway | public | edge (172.30.0.20), app-hub-public, waf-gw | none | `/waf-health` |
| migrate, scheduler | application | data-hub | none | one-shot / disabled |
| shop | application | app-hub-public, data-hub-shop | none | `/healthz` |
| web | application | admin-hub, data-hub, egress-hub | none | `/healthz` |
| worker, worker-telegram | application | data-hub, egress-hub | none | disabled (no listener) |
| db, redis (hub) | data | data-hub, data-hub-shop | none | pg_isready, ping |
| waf-redis | waf-control | waf-gw, waf-mgmt, waf-control | none | AUTH as `panel` + PING |
| waf-db | waf-control | waf-control | none | pg_isready |
| panels-migrate | waf-control | waf-control | none | one-shot |
| event-sink, waf-publisher | waf-control | waf-control | none | `/tmp/heartbeat` < 120 s |
| waf-panel | management | mgmt, waf-control | none | `/healthz` |
| infra-admin | management | mgmt, status, waf-control | none | `/healthz` |
| infra-status | management | status, socket | none | `/healthz` |
| socket-proxy | management | socket | none | `/_ping` |
| mgmt-gateway | management | mgmt-ingress, mgmt, admin-hub, waf-mgmt | `10.66.0.1:443` | `/waf-health` (loopback 8080) |

| Network | Subnet | internal | Members |
|---|---|---|---|
| edge | 172.30.0.0/24 | no | cloudflared, waf-gateway |
| app-hub-public | 172.30.10.0/24 | yes | waf-gateway, shop |
| admin-hub | 172.30.13.0/24 | yes | mgmt-gateway, web |
| data-hub | 172.30.11.0/24 | yes | migrate, web, worker, worker-telegram, scheduler, db, redis |
| data-hub-shop | 172.30.14.0/24 | yes | shop, db, redis (the shop cannot reach web or the workers) |
| egress-hub | 172.30.12.0/24 | no | web, worker, worker-telegram |
| waf-gw | 172.30.8.0/24 | yes | waf-gateway, waf-redis |
| waf-mgmt | 172.30.9.0/24 | yes | mgmt-gateway, waf-redis (ADR-018) |
| waf-control | 172.30.2.0/24 | yes | waf-redis, waf-db, panels-migrate, event-sink, waf-publisher, waf-panel, infra-admin |
| mgmt-ingress | 172.30.7.0/24 | no (egress dropped by nftables) | mgmt-gateway |
| mgmt | 172.30.3.0/24 | yes | mgmt-gateway, waf-panel, infra-admin |
| status | 172.30.5.0/24 | yes | infra-admin, infra-status |
| socket | 172.30.4.0/24 | yes | infra-status, socket-proxy |

Changes from the INFRA_V2 2.2 table (D6, D7, D4): `egress-cf` (172.30.6.0/24) and its member
`cf-exporter` are gone; `grafana` left `mgmt` and `waf-control`; `waf-publisher` and `panels-migrate`
joined `waf-control`. Reachability that must not exist is unchanged: edge -> data-*, waf-gateway ->
admin-* / mgmt / web / waf-db, any app -> status/socket, anything public -> mgmt, and now: **no
service in the stack has a route to the Cloudflare API or any internet destination except
cloudflared (edge) and the hub's egress-hub members**. Within `waf-control`, the waf-redis ACL users
and the waf-db roles (not the network) decide what each process may touch; infra-admin is on
`waf-control` for waf-db only and has no waf-redis user.

## Secrets

All under `infra/secrets/<name>` on the host, created by the **owner** (never by an agent), one value
per file, **no trailing newline**. Compose (non-Swarm) bind-mounts each file as-is, so: directory
`infra/secrets/` mode 0700 root, each file mode 0444 (readable inside the 0700 directory only by the
containers that mount it). Values below `[A-Za-z0-9_-]` only (hex is simplest), at least 32
characters unless stated.

| Secret | Readers (container uid) | Content / how to create |
|---|---|---|
| `tunnel_token` | cloudflared (65532) | tunnel token from the Cloudflare dashboard |
| `hub_db_password` | db (70) | must equal `POSTGRES_PASSWORD` in `../.env` |
| `hub_redis_password` | redis (999) | must equal `REDIS_PASSWORD` in `../.env` |
| `waf_db_password` | waf-db (70), panels-migrate (10001) | superuser `waf` (schema owner, migrations only) |
| `waf_panel_db_password` | waf-db (70), waf-panel (10001) | role `waf_panel`; >= 16 characters (the init script refuses shorter) |
| `waf_publisher_db_password` | waf-db (70), waf-publisher (10001) | role `waf_publisher`; >= 16 |
| `event_sink_db_password` | waf-db (70), event-sink (10001) | role `event_sink`; >= 16 |
| `infra_admin_db_password` | waf-db (70), infra-admin (10001) | role `infra_admin`; >= 16 |
| `waf_redis_gateway_password` | waf-redis (999), waf-gateway (65534) | ACL user `gateway` |
| `waf_redis_mgmtgw_password` | waf-redis (999), mgmt-gateway (65534) | ACL user `mgmtgw` (ADR-018) |
| `waf_redis_publisher_password` | waf-redis (999), waf-publisher (10001) | ACL user `publisher` |
| `waf_redis_panel_password` | waf-redis (999), waf-panel (10001) | ACL user `panel` (also used by the waf-redis healthcheck) |
| `waf_redis_sink_password` | waf-redis (999), event-sink (10001) | ACL user `sink` |
| `waf_config_signing_key` | waf-publisher (10001) only | Ed25519 PKCS#8 PEM from `python -m panels.waf_panel.keys generate` (D4) |
| `waf_panel_secret_key`, `infra_admin_secret_key` | waf-panel / infra-admin (10001) | Flask session key, one per panel |
| `waf_panel_fernet_key`, `infra_admin_fernet_key` | waf-panel / infra-admin (10001) | Fernet key (urlsafe base64 of 32 bytes, 44 chars) - encrypts TOTP seeds; losing it means re-enrolling every authenticator |
| `infra_status_token` | infra-status, infra-admin (10001) | bearer token, **>= 16 visible ASCII characters, no whitespace** (infra-status refuses to start otherwise) |

Create them without the value ever appearing on screen or in shell history (owner, on the host):

```bash
cd infra && install -d -m 0700 secrets && umask 0222
for n in waf_db_password waf_panel_db_password waf_publisher_db_password event_sink_db_password \
         infra_admin_db_password waf_redis_gateway_password waf_redis_publisher_password \
         waf_redis_panel_password waf_redis_sink_password waf_panel_secret_key \
         infra_admin_secret_key infra_status_token; do
  [ -e "secrets/$n" ] || openssl rand -hex 32 | tr -d '\n' > "secrets/$n"
done
for n in waf_panel_fernet_key infra_admin_fernet_key; do
  [ -e "secrets/$n" ] || openssl rand -base64 32 | tr '+/' '-_' | tr -d '\n' > "secrets/$n"
done
```

Rotation: write a new file and restart the reader(s) - for waf-db roles also `ALTER ROLE ... PASSWORD`
in a `psql` session using `\password <role>` (prompted, never on the command line); for waf-redis
users restart waf-redis (the ACL file is rebuilt from the files on every start). The signing key
rotates with a new key id: add `waf/keys/<new>.pub` to the gateway image first, then switch
`WAF_KEY_ID` and the secret.

## Bootstrap runbook (owner)

1. **Host (phase 0)**: `scripts/backup.sh`; nftables (`host/nftables.conf.example`, set `PUB_IF`),
   WireGuard (`wireguard/wg0.conf.example`), sshd on `10.66.0.1`, `host/docker-after-wg.conf`,
   Docker `host/docker-daemon.json` (`userland-proxy: false`, `ip: 127.0.0.1`, journald logging, address
   pools outside 172.30/16; reasons in `host/docker-daemon.json.md`), journald caps
   (`monitoring/integration/journald-platform.conf`). `host/bootstrap-debian13.sh` does all of this
   (dry run by default). Test from a console session.
2. **WireGuard peer add**: on the device `wg genkey | tee priv | wg pubkey`; on the host add a
   `[Peer]` with the public key, `wg genpsk` PresharedKey and `AllowedIPs = 10.66.0.NN/32` (next free address from .10),
   `wg syncconf wg0 <(wg-quick strip wg0)`; add `<pubkey> <device-name>` to `/etc/platform/wg-peers.map`.
3. **Secrets**: the block above, plus `tunnel_token`, `hub_*` (equal to `../.env`).
4. **Signing key (D4)**: on a trusted machine, outside the repository:
   `python -m panels.waf_panel.keys generate --out-dir <dir> --key-id <id>` -> copy `<id>.pem` to
   `infra/secrets/waf_config_signing_key` (0444 in the 0700 directory), commit `<id>.pub` as
   `waf/keys/<id>.pub` (public), set `WAF_KEY_ID=<id>`, rebuild the gateway image.
5. **PKI (D3)**: `infra/pki/README.md` - server CA, client CA, server certificate (CSR flow), one
   device certificate per person/device, `export-mgmt` into `infra/mgmt/tls/`, `server.key` owned by
   uid 65534 mode 0400. Install `server-ca.crt` and the `.p12` on each device, hosts entries from
   `wireguard/client.conf.example`.
6. **Host status**: install `host/platform-status.sh` + units + `/etc/platform/*` (see the unit
   header), `systemctl enable --now platform-status.timer`; it creates `/var/lib/platform/status`.
7. **Images**: `docker build -f waf/docker/Dockerfile -t waf-gateway:$WAF_TAG .`,
   `docker build -f panels/Dockerfile -t platform-panels:$PANEL_TAG .` (or `docker compose -f
   infra/compose.yml build panels-migrate`), hub image as today.
8. **WAF control + panels (phases 3-4)**: `docker compose --env-file infra/platform.env -f
   infra/compose.yml up -d waf-db waf-redis` -> `up panels-migrate` (one-shot; must exit 0) ->
   `up -d event-sink waf-publisher waf-panel infra-status socket-proxy infra-admin mgmt-gateway`.
9. **First owner per panel** (TTY, password via getpass, TOTP enrolled in the browser at first login):
   `docker compose -f infra/compose.yml exec waf-panel python -m panels.waf_panel.cli create-owner --email <e-mail>`
   and the same with `infra-admin` / `panels.infra_admin.cli`.
10. Verify from **outside** WireGuard that 443/80 and 10.66.0.1 are closed, and from a peer without a
    client certificate that the connection is closed (444) before any login page.

`infra/platform.env` (gitignored, no secrets): `HUB_TAG`, `WAF_TAG`, `PANEL_TAG`, `POSTGRES_DB`,
`POSTGRES_USER`, `WAF_KEY_ID`, optional `WAF_MODE` (default monitor), `WG_ADDR`,
`INFRA_ALLOW_RESTARTS` (default 1), `INFRA_RESTART_ALLOW`, `HUB_PG_VOLUME`, `HUB_BACKUPS_VOLUME`,
`PUBLIC_HOST` (D12) and, with the monitoring overlay, `JOURNAL_GID` (gid of `systemd-journal`). On the
VPS the deploy scripts read it as `/etc/platform/platform.env` (`infra/deploy/deploy.conf.example`).

11. **Monitoring (D9)**: `sudo bash infra/monitoring/integration/secrets.sh`, then the Telegram bot
    token and chat id by hand; monitor roles with `monitoring/integration/{hub,waf}-monitor-role.sql`;
    `/var/lib/node_exporter/textfile`; `monitoring/integration/nftables-monitoring.conf`;
    `grafana.internal` is already in `mgmt/nginx.conf`, `pki/pki.sh` and the WireGuard hosts line
    (re-issue the server certificate). Then `up -d` with `-f compose.monitoring.yml` and fire one test
    alert to the real chat.
12. **Backups (D10)**: `.docs/operations/backup-and-restore.md` (bucket with versioning or object lock,
    restic password in two safe places, `infra/backup/install.sh --enable`).

DATA SAFETY: the hub database volume is the existing external volume; never run this stack's `db`
and the old stack's `db` at the same time (same data directory). `waf_db_data` holds panel config,
users, audit and events: back it up with `TARGET=waf DB_CONTAINER=platform-waf-db-1 bash
scripts/backup.sh` (the hub in this stack: `DB_CONTAINER=platform-db-1 bash scripts/backup.sh`) before
phase 4, and test a restore into a scratch database. `waf-db` init scripts run only on an empty volume; if
`10-roles.sh` fails, run it by hand in the container (existing roles are skipped).

## Docker socket exception (D1)

The owner granted (INFRA_V2_CONTRACTS D1, 2026-12-07) an exception to
`docker-infrastructure.md` section 2.4 ("never mount the Docker socket") **for `socket-proxy` only**:
read-only bind mount of `/var/run/docker.sock`, reachable only from `infra-status` on the internal
`socket` network. No other service, and no agent, gets socket access. `aie compose audit
infra/compose.yml` keeps reporting the mount as CRITICAL; that finding is this exception.

The filter is our own `socket-proxy/haproxy.cfg`, mounted read-only and started directly with
`haproxy -db -f /usr/local/etc/haproxy/platform.cfg` (the image entrypoint writes `haproxy.cfg` into
the read-only root filesystem and exits). The live test (2026-12-09) showed that the
tecnativa/docker-socket-proxy:0.3.0 template could not be used as configured: it denies every POST
before the `ALLOW_RESTARTS` rule (so D2 restarts never worked with `POST=0`), and `CONTAINERS=1` opens
every GET under `/containers` (Env, logs, archive, export). Our allow-list permits exactly what
`panels/infra_status/docker_api.py` calls: GET `/_ping`, `/version`, `/containers/json`,
`/containers/<id>/json|stats`, `/networks[/<id>]`, plus POST `/containers/<id>/restart` only with
`ALLOW_RESTARTS=1` (from `INFRA_ALLOW_RESTARTS`). Paths are URL-decoded before matching and ids must
start with an alphanumeric character; everything else gets 403.

The restart rule still accepts any container id on the host. The narrow control is therefore
`infra-status`: code allow-list (waf-gateway, shop, web, worker, worker-telegram, scheduler,
waf-panel, event-sink, waf-publisher), the explicit never-list, the Compose project label check,
`INFRA_ALLOW_RESTARTS=1`, the bearer token, and in infra-admin owner role + fresh TOTP step-up +
audit event. Set `INFRA_ALLOW_RESTARTS=0` to close both layers at once.

## Validate

Run from the repository root.

```bash
python3 ai-engineering/bin/aie compose audit infra/compose.yml
python3 ai-engineering/bin/aie nginx lint infra/mgmt/nginx.conf
python3 ai-engineering/bin/aie nginx lint infra/gateway/waf.conf --map /etc/openresty/infra=infra/gateway
python3 ai-engineering/bin/aie dockerfile audit panels/Dockerfile
bash -n infra/pki/pki.sh infra/host/platform-status.sh infra/waf-db/initdb/10-roles.sh && sh -n infra/waf-redis/start.sh
nft -c -f infra/host/nftables.conf.example
```

Engine validation loads `env_file ../.env` and the secret files. Agents must not read `.env`, so
validate a copy with a dummy env and dummy secret files outside the repository:

```bash
S=$(mktemp -d) && mkdir -p "$S/infra/secrets" && cp -r infra/. "$S/infra/" && printf 'DUMMY=1\n' > "$S/.env"
for n in $(python3 -c "import yaml;print(' '.join(yaml.safe_load(open('infra/compose.yml'))['secrets']))"); do
  printf 'dummy' > "$S/infra/secrets/$n"; done
(cd "$S" && HUB_TAG=t WAF_TAG=t PANEL_TAG=t POSTGRES_DB=d POSTGRES_USER=u WAF_KEY_ID=k \
  docker compose -f infra/compose.yml config --quiet)
```

### Known audit results (accepted with reasons)

| Finding | Where | Why it stays |
|---|---|---|
| CRITICAL `docker-socket` | socket-proxy | Owner exception D1 (section above) |
| MEDIUM `lua-package-path`, LOW `server-tokens` | gateway fragments | set in the image's `waf/conf/nginx.conf`, which the fragment lint does not see |

## Rollout mapping (INFRA_V2 9)

| Phase | Files used | Notes |
|---|---|---|
| 0 Host | `host/nftables.conf.example`, `host/docker-after-wg.conf`, `wireguard/*.example`, daemon.json note | `scripts/backup.sh` first; test from a console session |
| 1 Edge | `cloudflared/config.yml.example`, `gateway/realip.conf`, `CLOUDFLARE.md` checklist | replace the v1 realip before the tunnel goes live |
| 2 Networks | `compose.yml` hub services and networks, `gateway/*` | stop the old stack's `db` first (same volume); drain RQ queues (new redis volume) |
| 3 WAF control | waf-redis (`waf-redis/start.sh`), waf-db (`waf-db/initdb/`), panels-migrate, event-sink, waf-publisher, gateway `WAF_REDIS_*` | schedule `TARGET=waf DB_CONTAINER=platform-waf-db-1 bash scripts/backup.sh` next to the hub backup and copy both off the host |
| 4 Panels | mgmt-gateway (`mgmt/nginx.conf`, `pki/`), waf-panel, infra-admin, infra-status, socket-proxy, `host/platform-status.*` | test from outside WireGuard and without a client certificate: closed |
| 5-7 Deception | `gateway/*` | apps stay `monitor` until the owner switches |
| 8 Next app | an entry in `gateway/apps.json` (mode monitor) and an upstream in `gateway/upstreams.conf`, `app-<n>-public`, `admin-<n>`, `data-<n>` networks | `docker-service-onboarding` workflow |

Rollback for every phase: the previous compose files in the repository root are unchanged; phase 4
rollback = stop the management services (public site unaffected).

## Status

Readiness verdict and owner conditions: `.docs/operations/production-readiness-2026-12.md`.

| Item | Written | Checked | Started / deployed |
|---|---|---|---|
| `compose.yml` | yes | `aie compose audit`; `docker compose config -q`; run as the local `v2test` stack (`test/run.sh`), load-tested and pentested | not deployed |
| `waf-redis/start.sh` | yes | run against a local redis 7.0 with dummy secrets: every allowed and denied command per user as contract 4 | not started |
| `waf-db/initdb/10-roles.sh` | yes | run against a local PostgreSQL 16 scratch cluster: roles, attributes, SCRAM login, idempotent re-run, sourced mode, no secret in the server log | not started |
| `mgmt/nginx.conf` | yes | `aie nginx lint`; `openresty -t` and live in `v2test` (mTLS, SNI, TOTP checks) | not deployed |
| `pki/pki.sh` | yes | end to end on dummy passphrases in a scratch directory | no real CA exists |
| `host/platform-status.*` | yes | script against a fake `wg` and dummy files, output parsed by `panels/infra_status/host_status.py`; `systemd-analyze verify` | not installed |
| `host/nftables.conf.example` | yes | `nft -c -f` | not installed |
| `panels/Dockerfile` | yes | `aie dockerfile audit`; built and run in `v2test` | not deployed |
