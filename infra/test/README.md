# infra/test/ — run infrastructure v2 locally and prove its runtime behaviour (v2test)

TEST ONLY. Starts `infra/compose.yml` unchanged plus the stand-ins in `compose.test.yml` as Compose
project **`v2test`**, runs checks 1–8 and prints `PASS`/`FAIL` with evidence. Nothing here is a
production file, and nothing creates or removes Docker resources outside the `v2test` project.

```bash
export V2TEST_DIR=/some/scratch/dir      # OUTSIDE any git work tree (refused otherwise)
infra/test/run.sh build                  # waf-gateway, platform-panels, operations-hub (:v2test)
infra/test/run.sh up                     # prepare (throwaway material) + start + wait for health
infra/test/run.sh test [1..9]            # all checks or one section; exit 1 on any FAIL
infra/test/run.sh seed                   # fake test products, stock and shop texts in the v2test hub
infra/test/run.sh refresh                # after a repo change on a running stack: apps.json, mgmt conf copy,
                                         # missing secrets (PKI and keys kept); then `up` again
infra/test/run.sh fix-perms              # o+r on the tracked files containers read (umask 007/077 checkout)
infra/test/run.sh down [--purge]         # only v2test containers/networks/volumes; images stay;
                                         # --purge also deletes $V2TEST_DIR
```

## Stand-ins (and why)

| Real component | Stand-in | Notes |
|---|---|---|
| `cloudflared` (tunnel, needs a Cloudflare account) | `test-client` (python:3.13-slim) on `edge` at **172.30.0.10** | so `set_real_ip_from 172.30.0.10/32` applies; it sends `CF-Connecting-IP`, `CF-Ray`, `CF-IPCountry` itself. `cloudflared` is disabled with a profile |
| `../.env` (hub app secrets) | `$V2TEST_DIR/hub.env` (dummy values) | `env_file: !override`; the real `.env` is never referenced or read |
| `infra/secrets/*` | `$V2TEST_DIR/secrets/*` (random) | same names, mode 0444 |
| WireGuard address `10.66.0.1` | `WG_ADDR=127.0.0.1` | mgmt-gateway publishes `127.0.0.1:443` |
| mgmt `allow 10.66.0.0/24` | generated copy of `infra/mgmt/nginx.conf` + `allow 172.30.7.1` per server | Docker's userland proxy presents a loopback client as the mgmt-ingress gateway address. Check 4.10 runs the **unmodified** file and proves it answers 403 to a valid certificate from outside 10.66.0.0/24 |
| `infra/mgmt/tls/` (owner PKI) | throwaway PKI made by `infra/pki/pki.sh` in `$V2TEST_DIR/pki` | passphrases fed on a pty by `pki_feed.py` (pki.sh only reads them from a terminal); devices `owner-laptop` (valid), `lost-phone` (revoked), `rogue` (same CN, foreign CA) |
| `waf/keys/<id>.pub` | `$V2TEST_DIR/gw-keys/v2test.pub` mounted over `/etc/openresty/waf/keys` | from `python -m panels.waf_panel.keys generate`; never written to `waf/keys/` |
| `infra/gateway/apps.json` | `$V2TEST_DIR/apps.json` = `waf/apps/apps.example.json` with `PUBLIC_HOST` | default `shop.example.com` (D12) |
| external hub volumes, `../sessions`, `/var/lib/platform/status` | fresh `v2test_*` volumes, scratch dir | |
| bridge names `br-*` | `v2t-*` | the daemon may be shared |

Sandbox-only build options (this machine reaches PyPI only through a TLS-intercepting proxy and
cannot reach the Debian/PostgreSQL apt mirrors): `V2TEST_CA_BUNDLE=<bundle>` builds a derived base
`v2test-pybase` that trusts the proxy CA for pip, and `V2TEST_HUB_VARIANT=sandbox` builds the hub
from a generated copy of the root `Dockerfile` without the apt layer (no `pg_dump`). Images built
that way carry the label `v2test.variant` and must never be pushed or deployed.

`V2TEST_WORKAROUNDS=1` additionally applies stand-ins for open bugs so that the checks behind them
can run: **W1** `compose.workarounds.yml` (gateway reaches waf-redis by a pinned address because the
gateway config has no `resolver`), **W2** `GRANT SELECT (id) ON waf.audit_events TO waf_publisher` in
the test database (the publisher's `INSERT ... RETURNING` needs it). A run with workarounds is labelled
as such in its summary; the strict run is the verdict on the code as written.

## Checks

1. every service healthy / one-shots exited 0; hub `flask db upgrade` and `panels.migrate` at head; waf-db roles
2. public path: `/healthz` and `/contact` 200 for the public host; unknown Host and `/admin`, `/api/v1` -> 404 and
   absent from the shop log; SQLi/XSS/traversal in monitor mode proxied, schema 2 event in Redis `waf:events`
   (via `XINFO ... FULL` as ACL user `panel`) and in `waf.events`; `/d/<token>` in no container log
3. only `127.0.0.1:443` published; edge, shop and waf-gateway cannot reach what they must not (by name and IP);
   `CF-Connecting-IP` trusted only from 172.30.0.10
4. mTLS: no cert / revoked / foreign CA -> closed; valid -> panel login; unknown SNI -> handshake refused;
   `hub-admin.internal`, `infra.internal`; unmodified config -> 403 outside 10.66.0.0/24
5. signed config: owner created with the CLI, signs in through mgmt-gateway (TOTP enrolled from the page),
   publishes two versions (observable behaviour change), then tampered / replayed / unknown-key envelopes are
   written with the publisher's Redis user (publisher stopped meanwhile) and must be rejected
6. waf-redis ACLs per user, `default` refused
7. infra-status from infra-admin: token required, no Env/Cmd/Mounts, restart allow-list
8. runtime hardening from `docker inspect` and `id -u`
9. WAF on the management plane (ADR-018): an SQLi through mTLS to each of `waf.internal`, `infra.internal`,
   `hub-admin.internal` is inspected as its management app and, in monitor mode, still proxied; the event is in
   `waf.events` (schema 2, mode monitor, rule ids, no payload ids); no `waf.payloads` row for a management app; the
   public gateway treats `Host: waf.internal` as unknown (never proxied); mgmt-gateway rejected no snapshot.
   Also 3.4 (waf-gateway cannot reach mgmt-gateway), 3.8 (mgmt-gateway reaches only waf-redis of the WAF
   services) and 6.6 (`mgmtgw` ACL)

## Browsing the stack and test data (local only)

- `V2TEST_BROWSE=1 infra/test/run.sh up` also publishes the public WAF gateway on `127.0.0.1:8088`
  (`compose.browse.yml`; `V2TEST_BROWSE_PORT` to change it) and adds `shop.localhost` to the shop's
  hosts in the test registry: `http://shop.localhost:8088/` is the shop **through the WAF** with no
  `/etc/hosts` entry (browsers resolve `*.localhost` to 127.0.0.1). Plain `http`, port 8088: the stack
  has no public TLS listener; `https://shop.example.com/` does not exist locally. Docker's userland proxy
  presents the browser as 172.30.0.1, not the trusted tunnel address, so these requests are
  `ip_untrusted` (events yes, no per-client scoring). Run `test` with the same variable (check 3.1).
- The panels: `127.0.0.1 waf.internal infra.internal hub-admin.internal` in `/etc/hosts`, the device
  certificate `$V2TEST_DIR/clients/owner-laptop.{crt,key}` imported as a PKCS#12 into the browser and
  `$V2TEST_DIR/tls/server-ca.crt` trusted for `.internal` (name-constrained); owners via the panels' CLI
  `create-owner`, the hub via `flask setup code` in `v2test-web-1`.
- `infra/test/run.sh seed` (`seed_hub.py`) adds fake products (`(TEST)` in the name), encrypted stock
  with placeholder PGP blocks and shop texts, through the hub's own services; idempotent; refuses any
  database other than the v2test `hub` and only runs with `V2TEST_SEED=1`, which `seed` sets.
- Infra admin `/networks` compares `v2test_*` networks (infra-admin gets `COMPOSE_PROJECT=v2test`).
  `edge` shows drift by design here: `test-client` stands in for `cloudflared`.
- The script runs as a normal user. It refuses a repository whose tracked files the containers cannot
  read (`fix-perms` fixes exactly those) and does root-only steps in the scratch directory (server.key
  for uid 65534) in a throwaway container.

## Helpers

`probe.py` (HTTP/TCP probes inside containers), `mgmt_client.py` (TLS with SNI and client
certificates from the host, panel sign-in and publish), `pki_feed.py` (pty passphrase feeder),
`resp.py` (redis-cli inline commands with values read from files, never argv).

`load.py` (bounded load client, stdlib only): runs in a throwaway container that joins the test
client's network namespace (`--network container:v2test-test-client-1`, so CF-Connecting-IP is trusted
and can vary per request) with its own CPU limit; caps 5000 requests and concurrency 50, private targets
only. Full `docker run` line in its docstring. Example: `... python /load.py --path /contact
--requests 2000 --concurrency 10 --ips 198.18.1.0/24`. Rate limits to expect: nginx 50 r/s + burst 100
per client IP (honest 429), the Lua per-app `limits.rps` (monitor mode: logged, not enforced) and the
shop's own 120 requests / 300 s per IP on shop pages (HTML 429). Numbers from this sandbox are relative,
not VPS capacity.

Not testable here: the Cloudflare tunnel and edge, WireGuard, a public domain with a public CA
certificate, the VPS kernel/nftables rules (`infra/host/`), Docker with `userland-proxy: false`.
