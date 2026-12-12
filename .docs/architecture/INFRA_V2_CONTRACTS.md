# Infrastructure v2 — implementation contracts

Status: **binding for the v2 implementation** (2026-12-07). The design is `INFRA_V2.md`; this file
fixes the interfaces between the parts that are built in parallel: the gateway (Lua/OpenResty), the
panels (`panels/` Python package), and the infrastructure (`infra/`). A change to anything here is
made in this file first, then in every side that uses it.

## 0. Owner decisions (2026-12-07)

| # | Question | Decision |
|---|---|---|
| D1 | Docker access for the infra admin | `infra-status` sidecar is the only client of a filtered `socket-proxy` (read-only API plus restart). Exception to the "no Docker socket" rule **granted by the owner** for `socket-proxy` only |
| D2 | Restarts from the panel | **Allowed**: owner role + fresh TOTP step-up + audit event, only services in the `infra-status` allow-list (section 6) |
| D3 | Panel protection | WireGuard + **mTLS client certificate** (private `.internal` CA) on `mgmt-gateway` + e-mail/password/TOTP login + step-up for dangerous changes |
| D4 | Config delivery | **Ed25519-signed snapshots**; the gateway holds only public keys |
| D5 | Retention | events **30 days**; payload excerpts and full client IPs **7 days** (then IPv4 /24, IPv6 /48) |
| D6 | Cloudflare export | **manual**: the panel lists `confirmed` + exportable IPs and offers a CSV; no Cloudflare API token anywhere in the stack (`cf-exporter` and `egress-cf` are removed) |
| D7 | Monitoring | charts inside the WAF panel from `waf-db`; **no Grafana/Prometheus** service |
| D8 | LFI decoy | plain **404** decoy; `fake_passwd` stays `false` and is not offered in the panel |
| D9 (2026-12-08, replaces D7) | Monitoring | **Prometheus + Alertmanager + Loki + Grafana** on the management plane (`grafana.internal` through `mgmt-gateway` mTLS only; nothing published). No Docker socket for monitoring: container metrics come from `infra-status` `/metrics` (token), host from node-exporter (read-only host mounts), logs from the host journal (containers log to journald) read by the log shipper. Alerts to the owner's Telegram (bot token as a Compose secret) |
| D10 | Off-site backups | **restic** (client-side encryption) to an **S3-compatible** bucket; repository password and S3 keys only on the VPS (root-only files) and in the owner's password manager; retention and verification in `infra/backup/` |
| D11 | Deployments | **Push from GitHub Actions**: release workflow builds, tests and pushes images to GHCR; a manually approved `production` environment job connects over WireGuard + SSH (pinned host key, deploy-only user) and runs `infra/deploy/deploy.sh <tag>` (backup, pull, migrate, health-gated start, automatic rollback to the previous tag) |
| D12 | Domain | placeholder `shop.example.com` (one variable, `PUBLIC_HOST`) until the owner names the domain |

## 1. Images and entry points

| Service | Image | Command | Listens |
|---|---|---|---|
| waf-gateway | `waf-gateway:${WAF_TAG}` (`waf/docker/Dockerfile`) | image default | 8080 (HTTP, `edge`) |
| mgmt-gateway | same image, config `infra/mgmt/nginx.conf` | image default | 8443 TLS + mTLS; 8080 loopback health |
| waf-panel | `platform-panels:${PANEL_TAG}` (`panels/Dockerfile`, build context = repo root) | `gunicorn --config /app/panels/gunicorn.conf.py panels.waf_panel.wsgi:app` | 8000 |
| infra-admin | same | `gunicorn --config /app/panels/gunicorn.conf.py panels.infra_admin.wsgi:app` | 8000 |
| infra-status | same | `gunicorn --config /app/panels/gunicorn.conf.py panels.infra_status.wsgi:app` | 8000 |
| event-sink | same | `python -m panels.waf_panel.event_sink` | none (heartbeat file `/tmp/heartbeat`) |
| waf-publisher | same | `python -m panels.waf_panel.publisher` | none (heartbeat file `/tmp/heartbeat`) |
| panels-migrate | same | `python -m panels.migrate` (one-shot, Alembic upgrade for both schemas) | none |

All panel processes run as uid/gid 10001, read-only root filesystem, `/tmp` tmpfs. Every HTTP
service answers `GET /healthz` (200, no auth, no data). Heartbeat services touch `/tmp/heartbeat`
at least every 30 s; the Compose healthcheck fails when it is older than 120 s.

## 2. Secrets and environment

Secrets are Compose file secrets (`infra/secrets/<name>`, created by the owner) mounted at
`/run/secrets/<name>`. Code reads a secret from the path in `<NAME>_FILE`; never from a plain env var.

| Service | Env (non-secret) | `*_FILE` secrets |
|---|---|---|
| waf-gateway | `WAF_MODE`, `WAF_REDIS_HOST=waf-redis`, `WAF_REDIS_USER=gateway` | `WAF_REDIS_PASSWORD_FILE=/run/secrets/waf_redis_gateway_password` |
| mgmt-gateway (ADR-018) | `WAF_REDIS_HOST=waf-redis`, `WAF_REDIS_USER=mgmtgw` (plane and mode are fixed in `infra/mgmt/nginx.conf`, not env) | `WAF_REDIS_PASSWORD_FILE=/run/secrets/waf_redis_mgmtgw_password` |
| waf-panel | `DB_HOST=waf-db`, `DB_NAME=waf`, `DB_USER=waf_panel`, `REDIS_HOST=waf-redis`, `REDIS_USER=panel`, `TRUSTED_PROXIES=1`, `REQUIRE_CLIENT_CERT=1`, `PANEL_BASE_URL=https://waf.internal` | `DB_PASSWORD_FILE` (waf_panel_db_password), `REDIS_PASSWORD_FILE` (waf_redis_panel_password), `SECRET_KEY_FILE` (waf_panel_secret_key), `FERNET_KEY_FILE` (waf_panel_fernet_key) |
| waf-publisher | `DB_HOST`, `DB_NAME=waf`, `DB_USER=waf_publisher`, `REDIS_HOST`, `REDIS_USER=publisher`, `WAF_KEY_ID` | `DB_PASSWORD_FILE` (waf_publisher_db_password), `REDIS_PASSWORD_FILE` (waf_redis_publisher_password), `SIGNING_KEY_FILE` (waf_config_signing_key, Ed25519 PKCS#8 PEM) |
| event-sink | `DB_HOST`, `DB_NAME=waf`, `DB_USER=event_sink`, `REDIS_HOST`, `REDIS_USER=sink` | `DB_PASSWORD_FILE` (event_sink_db_password), `REDIS_PASSWORD_FILE` (waf_redis_sink_password) |
| infra-admin | `DB_HOST`, `DB_NAME=waf`, `DB_USER=infra_admin`, `INFRA_STATUS_URL=http://infra-status:8000`, `TRUSTED_PROXIES=1`, `REQUIRE_CLIENT_CERT=1`, `PANEL_BASE_URL=https://infra.internal` | `DB_PASSWORD_FILE` (infra_admin_db_password), `SECRET_KEY_FILE` (infra_admin_secret_key), `FERNET_KEY_FILE` (infra_admin_fernet_key), `INFRA_STATUS_TOKEN_FILE` (infra_status_token) |
| infra-status | `DOCKER_PROXY_URL=http://socket-proxy:2375`, `INFRA_ALLOW_RESTARTS` (default `1`, D2), `COMPOSE_PROJECT=platform`, `HOST_STATUS_DIR=/host-status` | `INFRA_STATUS_TOKEN_FILE` (infra_status_token) |
| panels-migrate | `DB_HOST`, `DB_NAME=waf`, `DB_USER=waf` (schema owner) | `DB_PASSWORD_FILE` (waf_db_password) |
| waf-redis | - | one file per Redis user (section 4) |
| waf-db | `POSTGRES_DB=waf`, `POSTGRES_USER=waf` | `POSTGRES_PASSWORD_FILE` (waf_db_password) + role passwords read by the init script |

## 3. waf-db roles and schemas

- `infra/waf-db/initdb/10-roles.sh` (runs once, on an empty volume) creates LOGIN roles
  `waf_panel`, `waf_publisher`, `event_sink`, `infra_admin` with passwords from their secret files and
  no other privileges. The superuser `waf` is used only by `panels-migrate`.
- `panels-migrate` (Alembic, run as `waf`) creates schema `waf` (WAF panel) and schema `infra`
  (infra admin) and grants:
  - `waf_panel`: read/write config, users, step-up and audit-insert tables in `waf`; SELECT on events,
    payloads, ip_reputation.
  - `waf_publisher`: SELECT on the config tables and publish requests; UPDATE of publish status only;
    INSERT into the audit table and into `published_snapshots` (the serial history); SELECT on
    `audit_events.id` only (SQLAlchemy inserts with `RETURNING id`; live test 2026-12-09).
  - `event_sink`: INSERT on events and payloads, INSERT/UPDATE on ip_reputation, DELETE on events,
    payloads and ip_reputation (retention), UPDATE of `client_ip` on events (truncation), plus SELECT on
    events, payloads and ip_reputation and UPDATE on payloads (Postgres needs them for upserts and
    `WHERE` clauses; payload counts are updated in place). Malformed stream entries are dropped and
    counted, not moved to a dead-letter stream (the sink's Redis user has no XADD).
  - D5 applies to events and payload IPs; `ip_reputation` keeps the full address while it is active and
    deletes the row after 30 idle days.
  - `infra_admin`: schema `infra` only: `users`, `auth_throttle`, `stepup_grants` SELECT/INSERT/UPDATE/DELETE;
    `audit_events` SELECT/INSERT (append-only); `onboarding_requests` SELECT/INSERT/UPDATE (cancelled, never
    deleted); sequences USAGE/SELECT (`panels/infra_admin/grants.py`).
- Audit tables are append-only: a trigger raises on UPDATE and DELETE (same rule as the Hub's
  `audit_events`).

## 4. waf-redis

ACL users (passwords from secret files; `default` user disabled; written to an ACL file on tmpfs by
the container command):

| User | Secret | Rights |
|---|---|---|
| gateway | waf_redis_gateway_password | `+get ~waf:config:current` `+xadd ~waf:events ~waf:payloads` `+ping` |
| mgmtgw | waf_redis_mgmtgw_password | `+get ~waf:config:current` `+xadd ~waf:events` `+ping` (mgmt-gateway, ADR-018; no `waf:payloads`: that plane records no payload excerpts) |
| publisher | waf_redis_publisher_password | `+set +get ~waf:config:current` `+ping` |
| panel | waf_redis_panel_password | `+get ~waf:config:current` `+xinfo +xlen ~waf:events ~waf:payloads` `+ping` |
| sink | waf_redis_sink_password | `+xgroup +xreadgroup +xack +xautoclaim +xinfo +xpending +xtrim +xlen ~waf:events ~waf:payloads` `+ping` |

Keys:

- `waf:config:current` — string, JSON envelope (section 5). Only `publisher` writes it.
- `waf:events` — stream, entries `XADD waf:events MAXLEN ~ 120000 * e <event JSON, schema 2>`. The
  producer keeps the consumer's limits: at most 64 `matches` (highest score first, rule order kept) and
  32 `skipped`; event-sink rejects a larger event whole.
- `waf:payloads` — stream, entries `XADD waf:payloads MAXLEN ~ 50000 * p <payload entry JSON>`; the
  entry is the `waf.payload_cache` entry (`id, rule, category, target, app, stage, first, last,
  count[, excerpt_b64, display, ips]`). Pushed when an entry is created and at most once per minute
  per id afterwards (count/last updates).
- Consumer group `sink` on both streams, created by event-sink (`XGROUP CREATE ... $ MKSTREAM`).

## 5. Config snapshot (D4)

Envelope stored at `waf:config:current`:

```json
{"v": 1, "key_id": "k2026a", "snapshot_b64": "<base64 of the snapshot bytes>", "sig_b64": "<base64 Ed25519 signature over the snapshot bytes>"}
```

Snapshot bytes = UTF-8 JSON written by the publisher with sorted keys and separators `,` `:`. The
gateway verifies the signature over the decoded bytes **before** parsing them. Snapshot fields:

| Field | Type | Rule |
|---|---|---|
| `serial` | integer | strictly increasing; gateway rejects `<= last accepted` and `< min_serial` |
| `issued_at` | integer (epoch s) | rejected if more than 300 s in the future |
| `expires_at` | integer | `issued_at + 72 h`; rejected when past; the publisher re-signs every 24 h with a new serial |
| `key_id` | string | must equal the envelope `key_id` and name a public key in the image |
| `apps` | object | the `apps.json` registry (validated with `waf.apps.validate`; the whole registry, both planes). An app's optional `plane` (`public` default, or `management`, ADR-018) says which gateway compiles it: waf-gateway keeps only public apps, mgmt-gateway only management apps; ids and hosts are unique across planes |
| `rules` | object or null | a ruleset (`waf.rules`); `null` = keep the ruleset baked into the image |
| `settings` | object | see below; unknown fields rejected |

`settings`: `under_attack` (bool: every app uses its `limits` halved and `cheap-429`), `tarpit`
(bool, default true), `ip_allow` (list of CIDRs; same floors as `apps.allowlist`), `ip_clear` (list of
`{ip, at}`: the gateway deletes the reputation entry of `ip` once per `at`), `global_ratelimit`
(`{limit, window}` or null), `payload_ttl` (seconds, default 604800 = D5).

Public keys: `waf/keys/<key_id>.pub` in the repository, copied to `/etc/openresty/waf/keys/` in
the image, each one line of base64 of the raw 32-byte Ed25519 public key. `waf/keys/min_serial`
holds one integer. The gateway polls the key every 5 s from one worker (`ngx.worker.id() == 0`),
shares the accepted snapshot through a shared dict generation counter, and on any failure keeps
the previous config and logs `waf: config_rejected <reason>` (reason only, never the snapshot).
Without Redis the image files are the config (bootstrap).

Signing: the publisher uses `cryptography` Ed25519 over exactly the bytes it base64-encodes.
Verification in the gateway: LuaJIT FFI to OpenSSL `EVP_PKEY_new_raw_public_key(EVP_PKEY_ED25519)`
+ `EVP_DigestVerifyInit/EVP_DigestVerify` (module `waf.ed25519`, unit-tested with the system
libcrypto).

## 6. infra-status API

Bearer token (`Authorization: Bearer <infra_status_token>`, constant-time compare) on every route
except `/healthz`. Only containers labelled `com.docker.compose.project=<COMPOSE_PROJECT>`.
Responses never contain Env, command lines, mounts, label values other than `platform.plane`,
`platform.app` and `com.docker.compose.service`, logs or file contents.

| Route | Response |
|---|---|
| `GET /v1/containers` | `[{service, name, plane, app, state, health, image, restart_count, started_at}]` |
| `GET /v1/stats` | `[{service, cpu_pct, mem_bytes, mem_limit, pids, pids_limit}]` (`stats?stream=false`) |
| `GET /v1/networks` | `[{name, internal, subnet, members: [service]}]` for the project's networks |
| `GET /v1/host` | contents of `HOST_STATUS_DIR/{wireguard,backups,certs}.json` (missing file -> `null`) |
| `POST /v1/restart/<service>` | 202 `{service, restarted: true}`; 403 when `INFRA_ALLOW_RESTARTS != 1` or the service is not allowed; body `{actor, request_id}` is logged |
| `GET /metrics` (D9) | Prometheus text format 0.0.4: per-container state, health, restarts, CPU, memory, pids vs limits, and host-file ages; label values limited to `[A-Za-z0-9._-]{1,64}`, at most 200 services and 100 host series. Own optional bearer token from `INFRA_STATUS_METRICS_TOKEN_FILE` (infra_status_metrics_token), valid only for `GET`/`HEAD /metrics`; the API token also works |

Restart allow-list (code constant; env may only narrow it): `waf-gateway`, `shop`, `web`, `worker`,
`worker-telegram`, `scheduler`, `waf-panel`, `event-sink`, `waf-publisher`. Never: `cloudflared`,
`socket-proxy`, `infra-status`, `infra-admin`, `mgmt-gateway`, `db`, `redis`, `waf-redis`, `waf-db`,
`migrate`, `panels-migrate`.

Host status files (written on the host by `infra/host/platform-status.sh`, a systemd timer every
minute, into `/var/lib/platform/status/`, mounted read-only at `/host-status`):

- `wireguard.json`: `{"generated_at": <epoch>, "peers": [{"name": "<from peers map or null>", "public_key": "<base64>", "latest_handshake": <epoch or 0>, "rx": <bytes>, "tx": <bytes>}]}` (from `wg show wg0 latest-handshakes` and `transfer` only).
- `backups.json`: `{"generated_at": ..., "backups": [{"database": "hub", "file": "<name>", "size": <bytes>, "mtime": <epoch>}], "last_restore_test": <epoch or null>, "offsite": {...} or null}` (metadata only). `offsite` (D10) is the
  allow-listed subset of `infra/backup` `status.json`: `last_backup_ok`, `last_offsite_ok`, `last_check_ok`,
  `last_restore_test`, `last_run_finished_at` (epochs), `last_offsite_snapshot` (8-64 lowercase hex),
  `last_restore_ok`, `last_run_ok` (booleans), `last_restore_duration_s` (number), `last_run_error`
  (short code, at most 120 printable characters). Repository URL, paths and keys are never forwarded.
- `certs.json`: `{"generated_at": ..., "certs": [{"name": "mgmt-server", "subject": "...", "not_after": <epoch>}]}` (public certificates only).

## 7. Management gateway and panels (D3)

- Hosts: `waf.internal` -> `waf-panel:8000`, `infra.internal` -> `infra-admin:8000`,
  `hub-admin.internal` -> `web:5000`. Unknown host -> 444.
- WAF (ADR-018): the gateway runs the waf-gateway Lua engine with `init({ plane = "management" })` in
  the `access` and `log` phases of those three servers, after mTLS and the address allow list (a request
  refused there never reaches the WAF). It reads the same `apps.json` / signed snapshot as waf-gateway
  and compiles only apps with `"plane": "management"` (registry field, section 5 `apps`; absent =
  `public`). On this plane: the client is the TCP peer (`CF-*` headers are not read); the proxy target
  is fixed per server block (lazy resolver; the app's `upstream` is a label and is not checked against
  nginx upstreams); payload excerpts are never recorded. Events are schema 2 with the management app id
  (`waf-panel`, `infra-admin`, `hub-admin`), sent as Redis user `mgmtgw` over the internal network
  `waf-mgmt` (172.30.9.0/24, mgmt-gateway and waf-redis only). Apps start in `monitor`; any other mode
  and any `plane` change is an owner + step-up change (classified weakening). `grafana.internal` is not
  inspected. No self-lockout: a snapshot with no management app is rejected by this gateway
  (`config_rejected plane_empty`), and a host missing from the registry passes uninspected
  (`waf: mgmt_host_unregistered`) instead of getting the public plane's decoy.
- TLS server certificate and client CA from `infra/mgmt/tls/` (owner-generated with `infra/pki/`):
  `ssl_verify_client on`, `ssl_client_certificate client-ca.crt`, `ssl_verify_depth 1`. A request
  without a valid client certificate is closed before any upstream sees it.
- The gateway overwrites (never appends) these upstream headers: `X-Client-Verify: $ssl_client_verify`,
  `X-Client-Cert-CN: <CN from $ssl_client_s_dn>`, `X-Forwarded-For: $remote_addr`,
  `X-Forwarded-Proto: https`, `X-Request-Id: $request_id`.
- Panels with `REQUIRE_CLIENT_CERT=1` answer 403 to any request (except `/healthz`) without
  `X-Client-Verify: SUCCESS`. A user may have `client_cert_cn`; when set, login and every request
  require the header CN to match. The CN is recorded in audit events.
- Panel auth (both panels, shared code in `panels/common/`): e-mail + password (scrypt) + TOTP
  (enrolled at first login, seed Fernet-encrypted, never printed or logged), roles `owner`,
  `operator`, `viewer`, `session_version` invalidation, login rate limit, CSRF + same-origin on every
  mutation, CSP `default-src 'self'`, `frame-ancestors 'none'`. Step-up: a fresh TOTP within 5 minutes,
  consumed once (a used TOTP time-step is never accepted again). Bootstrap: CLI
  `python -m panels.<panel>.cli create-owner --email <e-mail>` asks for the password with getpass;
  TOTP is enrolled in the browser.
- Changes that weaken protection need `owner` + step-up (INFRA_V2 7.1); tightening changes may be made
  by `operator`. Restarts (D2) need `owner` + step-up.

## 8. Event schema 2

As `INFRA_V2.md` 6.10, emitted by `waf.event` with `schema = 2`; validator `aie waf events` accepts 1
and 2. `action` values: `allow`, `log`, `deceive`, `challenge`, `block`. In `monitor` mode `would`
carries what `deceive` mode would have done. `client_ip` stays a full address in the stream; the sink
truncates it after 7 days (D5).
