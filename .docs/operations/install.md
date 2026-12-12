# Platform installer (owner guide)

Status: **PROPOSED, not run on a real host yet.** Implements step 1 of ADR-019
(`.docs/architecture/PLATFORM_INSTALLER_AND_SITE_BUILDER.md`, section 1). Tested with `shellcheck`, the
bash suite `infra/installer/tests/run.sh` and `--dry-run` runs as a normal user. The first `--apply`
run on a Debian 13 VM is an owner step.

`./install.sh` (repository root) runs `infra/installer/install.sh`. It takes a clean Debian 13 (trixie)
host from "repository cloned" to a prepared host, and in lab mode to a running and checked stack.
After that you finish in the browser. It reuses the pieces that already exist:
`infra/host/bootstrap-debian13.sh`, `scripts/setup_env.py`, `python -m panels.waf_panel.keys`,
`infra/pki/pki.sh`, `infra/compose.yml` and, in production, the installed `infra/deploy` tools.

## Two modes (owner decision 2026-12-12: host + test, then D11 approval)

| | tunnel (production) | lab |
|---|---|---|
| Images | Not built on the host. release.yml builds and publishes them. The installer creates the WAF signing key and public key; commit it before tagging a release | built locally with unique test tags |
| Production stack | never started by the installer. The deploy phase records pending-d11; after isolated tests pass, use GitHub Actions > Deploy and approve the production environment | non-production stack starts locally in four health-gated steps |
| Tests | infra/test/run.sh all runs in a unique project, scratch directory and image tags; it cleans up only those test resources | same isolated integration suite, then read-only checks of the lab stack |
| Exposure | Cloudflare tunnel; management over WireGuard (10.66.0.1) | no tunnel; management on 127.0.0.1 (ssh -L) |

In tunnel mode the installer prepares Debian, application secrets, PKI, the WAF registry and Compose
configuration, then runs the isolated full-stack tests. It does not build production images, start the
production Compose project, accept a release manifest or call infra/deploy/deploy.sh. The manually
approved GitHub Actions Deploy workflow is the only production deployment path.

The installer prints the required owner steps: commit the public signing key, create a release tag,
configure the GitHub Actions production environment, then run Deploy for that tag and approve it.
After it succeeds, re-run sudo ./install.sh --from seed to import the WAF registry draft and issue
the first panel setup codes.

What it does **not** do: WireGuard, sshd hardening, sshd on WireGuard, nftables (these steps can lock
you out and revert themselves; you run them yourself, see "After the install"). It also does not
publish the WAF configuration, set up off-site backups or configure the Cloudflare dashboard. The
production Compose project and its volumes are never stopped or removed. The installer test phase
does remove its own uniquely named `v2test-*` containers, networks and disposable volumes, then removes
its uniquely tagged test images. Existing production secrets and `.env` values are not overwritten.

## Before you start

- A clean Debian 13 host (amd64 or arm64), at least 4 GiB RAM and 20 GiB free disk, outbound HTTPS,
  and console access from your provider (in case SSH breaks later).
- The repository cloned as root to `/opt/5sim-api` with the default umask 022. The containers read
  the mounted files as other users, so the checkout must be world-readable. The preflight phase checks
  this.
- Tunnel mode (production): the real shop domain on Cloudflare and a tunnel token
  (Zero Trust > Networks > Tunnels > your tunnel > install command). Lab mode needs neither.
- No other stack may be using the hub database volume (`5sim-api_postgres_data` by default). Two
  PostgreSQL servers on one data directory corrupt it. The installer refuses to start if one does.

## Run it

```bash
cd /opt/5sim-api
sudo ./install.sh --dry-run                       # the plan, and anything that would stop a real run
sudo ./install.sh                                 # interactive: asks for domain, e-mail, mode, ...
sudo ./install.sh --answers /root/platform.answers --mode tunnel   # answers from a file (see below)
```

`--dry-run` changes nothing. It works without root and without Docker, and it ends with the list of
things that would stop a real run (for example "not root" or "no TLS material").

| Option | Meaning |
|---|---|
| `--dry-run` | print every action, change nothing |
| `--answers FILE` | answers as `KEY=VALUE` (`infra/installer/answers.example`); parsed against an allow-list, never sourced |
| `--mode tunnel\|lab` | exposure mode (overrides the answers file) |
| `--yes` | no prompts; fails when a required answer or input is missing (tunnel token, PKI passphrases) |
| `--from PHASE` | run PHASE and every later phase |
| `--only P[,P]` | run exactly these phases (`up` is accepted as an alias of `deploy`) |
| `-h` | help |

Environment: `PLATFORM_ROOT` (a prefix for `/etc`, `/var/lib` and `/var/log`, used by the tests),
`PLATFORM_PKI_DIR` (default `/etc/platform/pki`), `PLATFORM_HEALTH_TIMEOUT` (seconds, default 600),
and optional `PLATFORM_TMPDIR` (private temporary directory parent; root defaults to `/run`).

Exit codes: 0 ok, 2 usage or invalid answers, 3 a precondition failed, 4 another run holds the lock,
5 a phase failed (fix it, then `--from <phase>`), 6 the test phase reported a FAIL.

## Phases

Each phase records a UTC completion time in /var/lib/platform/install.state. In tunnel mode,
deploy=pending-d11 records the GitHub Actions hand-off. A plain re-run repeats that hand-off and
always repeats preflight, test and summary. Seed and owners are skipped until the platform project is
running; the isolated test suite does not require production containers.

| Phase | What changes | Re-run safe because |
|---|---|---|
| preflight | nothing; checks root, Debian 13, arch, RAM, disk, HTTPS egress, checkout, file modes, hub volume not used by another stack | read-only |
| answers | `/etc/platform/install.answers` (0600, no secrets) | rewritten from the merged answers |
| host | `bootstrap-debian13.sh --apply` default steps (packages, Docker, daemon.json, journald, sysctl, unattended upgrades, dirs, deploy user, deploy tools, sudoers, status timer). Adds `--allow-docker-restart` only when no container is running | the bootstrap compares before it changes |
| secrets | `infra/secrets/` (0700) with the missing files only (0444, no newline); `.env` via `setup_env.py --profile production`; in `.env` sets `POSTGRES_DB`, `POSTGRES_USER`, `PUBLIC_BASE_URL`, `ADMIN_EMAIL`, `TRUSTED_PROXIES=1` only where missing or empty; `hub_db_password` / `hub_redis_password` copied from `.env` | existing files are kept; a hub secret that differs from `.env`, an empty secret file or a different `POSTGRES_DB`/`POSTGRES_USER` stops the phase |
| images | lab: `docker build` of `operations-hub`, `platform-panels`, then the WAF signing key (once, `panels.waf_panel.keys` in a container), then `waf-gateway`, all tagged `local-<git sha>`; tags in `/var/lib/platform/install.tags`. tunnel: only the signing key (once, `openssl genpkey ed25519`) and `waf/keys/<id>.pub`; no build | builds are cached; an existing key is kept and checked against `waf/keys/<id>.pub` |
| registry | `infra/gateway/apps.json` (0644) = `waf/apps/apps.example.json` with the hub app's hosts set to `PUBLIC_HOST` + `EXTRA_HOSTS` | identical output is left alone; a different file is kept in `/var/lib/platform/backup/` first |
| pki | if `infra/mgmt/tls/` lacks `server.crt`, `server.key`, `client-ca.crt`, `client-ca.crl`: `pki.sh init-server-ca`, `init-client-ca`, `server-cert`, `client-cert <DEVICE_NAME>`, `export-mgmt` (you type every passphrase); then `server.key` uid 65534 mode 0400 | steps that already have their output are skipped; partial TLS material stops the phase |
| platform | `/etc/platform/platform.env` (0600; image tags only in lab mode, in tunnel mode they come from the D11 release env), `docker volume create` for the two external hub volumes, `/etc/platform/deploy.conf` from the example if missing, `sessions/` (uid 10001, 0700) if missing | rewritten from the answers; `INFRA_ALLOW_RESTARTS` / `INFRA_RESTART_ALLOW` you set are kept |
| deploy | lab only: Compose up in four health-gated steps. Tunnel: record pending-d11; no production containers start | lab up is idempotent; tunnel deploy is gated by GitHub Actions |
| seed | `import-config` of `apps.json` into the WAF panel as a **draft** | "no changes" is accepted |
| test | Run infra/test/run.sh all with a unique Compose project, scratch directory and image tags; in lab mode also run checks.sh against the running project. PASS/FAIL table | only the uniquely named test containers, networks, disposable volumes and images are removed; production resources are untouched |
| owners | prints the one-time setup codes of the hub and the WAF panel (terminal only, not logged); offers `create-owner` for infra-admin on the TTY (password typed by you) | codes are only issued while no user exists |
| summary | URLs, hosts line, CA and device certificate paths, next steps | read-only |

The log is `/var/log/platform-install.log` (0600). It holds messages and commands, never secret values
or setup codes.

## Answers

| Key | Default | Notes |
|---|---|---|
| `PUBLIC_HOST` | required | lowercase FQDN; tunnel mode refuses reserved names (`*.example.com`, `*.test`, ...) and `.internal` |
| `EXTRA_HOSTS` | empty | comma-separated; `www.` means `www.<PUBLIC_HOST>` |
| `OWNER_EMAIL` | required | hub `ADMIN_EMAIL` and the infra-admin owner |
| `MODE` | required | `tunnel` or `lab` |
| `WAF_MODE` | `monitor` | `monitor`, `challenge` or `enforce`; new installs should start in monitor |
| `WG_ADDR` | `10.66.0.1` (tunnel), `127.0.0.1` (lab) | tunnel needs a private address, lab a loopback one |
| `ADMIN_USER` | empty | your Linux login; only used in the printed commands |
| `POSTGRES_DB`, `POSTGRES_USER` | `hub` | must match `.env` if it already sets them |
| `WAF_KEY_ID` | `platform-<yyyymmdd>` | fixed once stored |
| `DEVICE_NAME` | `owner-laptop` | CN of the first device certificate |
| `HUB_PG_VOLUME`, `HUB_BACKUPS_VOLUME` | tunnel: `5sim-api_postgres_data`, `5sim-api_hub_backups`; lab: names with `_lab_` | external volumes of `infra/compose.yml`; lab mode refuses the default production names |

There is no secret in the answers. The Cloudflare token is read with `read -rs` and goes straight into
`infra/secrets/tunnel_token`. In lab mode that file gets a placeholder, and a later tunnel run
replaces only that placeholder. The PKI passphrases are typed into openssl.

## Modes

- **tunnel** (production): the installer leaves production services stopped. After the GitHub Actions
  Deploy workflow is manually approved, cloudflared and the management gateway use 10.66.0.1:443.
  Configure WireGuard and the CI deploy peer as described in the deployment runbook.
- **lab** (no tunnel): cloudflared is not started. waf-gateway has no host port, and the test phase
  reaches it from the edge network. The management gateway listens on `127.0.0.1:443`. You reach it
  with `ssh -N -L 8443:127.0.0.1:443 <admin>@<host>` and a hosts line `127.0.0.1 waf.internal infra.internal hub-admin.internal`.
  **Known gap:** `infra/mgmt/nginx.conf` allows only `10.66.0.0/24`. A forwarded loopback client
  reaches nginx from the `mgmt-ingress` bridge gateway (172.30.7.1; `infra/test/run.sh` adds exactly
  that allow line in its test copy), so the panels answer 403 in lab mode. Fixing this needs a
  reviewed change to `infra/mgmt/nginx.conf` (for example an included, lab-only allow file). That is
  an owner and OpenResty engineer decision. The installer does not edit tracked config.

## After the install

1. WireGuard: write `/etc/wireguard/wg0.conf` from `infra/wireguard/wg0.conf.example`, then run
   `sudo bash infra/host/bootstrap-debian13.sh --apply --only wireguard`. In tunnel mode, configure the CI
   deploy peer and GitHub production environment, then run GitHub Actions > Deploy for the release tag
   and approve the environment. After the workflow succeeds, run
   `sudo ./install.sh --from seed` for the WAF draft import and first-run codes.
2. `sudo bash infra/host/bootstrap-debian13.sh --apply --only ssh-harden --admin-user <you>`
3. `sudo bash infra/host/bootstrap-debian13.sh --apply --only ssh-listen-wg --i-have-console-access`
4. Review `infra/host/nftables.conf.example`, then run
   `sudo bash infra/host/bootstrap-debian13.sh --apply --only nftables --nft-reviewed --i-have-console-access`.
   Steps 2-4 revert themselves unless you confirm them from a new session (`--confirm <step>`).
5. Cloudflare dashboard checklist: `infra/CLOUDFLARE.md`.
6. On each admin device: trust `infra/mgmt/tls/server-ca.crt` and import the `.p12` from
   `/etc/platform/pki/clients/`. Then publish the imported WAF baseline at `https://waf.internal/`
   (owner + step-up).
7. Backups: `.docs/operations/backup-and-restore.md`, then `sudo infra/backup/install.sh --enable`.
8. Commit `waf/keys/<WAF_KEY_ID>.pub`. It is public, and later gateway builds must keep trusting it.
   In tunnel mode this has to happen before the first release.
9. Move the CA directories (`/etc/platform/pki/*-ca`, encrypted keys) to offline storage
   (`infra/pki/README.md`).

Later production updates go through GitHub Actions Deploy / `infra/deploy/deploy.sh`
(`.docs/operations/deploy-and-rollback.md`), not through this installer.

## Undo and rollback

Nothing here is undone automatically. Every step below is the owner's decision:

- Production (tunnel): roll back with `infra/deploy/rollback.sh` (D11 runbook), not with this installer.
- Stop the stack and keep all data:
  `docker compose --env-file /etc/platform/platform.env -p platform -f infra/compose.yml stop`.
  Do **not** use `down -v`, which deletes the WAF database and Redis volumes.
- Run a phase again: `sudo ./install.sh --from <phase>`. Generated secrets and `.env` values are
  kept; to rotate one, follow `infra/README.md` "Secrets" and do it by hand.
- Restore a previous registry: copy it back from `/var/lib/platform/backup/apps.json.<time>`.
- Undo host steps: see `infra/host/bootstrap-debian13.sh`. Replaced files are kept as
  `*.platform-bak.<time>`.

## Testing the installer (no root, no Docker)

```bash
shellcheck -x install.sh infra/installer/*.sh infra/installer/tests/*.sh
bash infra/installer/tests/run.sh
PLATFORM_ROOT=$(mktemp -d) ./install.sh --dry-run --mode lab --yes --answers infra/installer/answers.example
# tunnel: an answers file with your real domain and MODE=tunnel
PLATFORM_ROOT=$(mktemp -d) ./install.sh --dry-run --mode tunnel --yes --answers /path/to/tunnel.answers
```

The suite covers answer validation and parsing (allow-list, nothing executed, values never echoed),
the state file and phase selection, registry rendering, secret creation against a fake repository
(modes, no newline, no overwrite, no value in output, `.env` mismatch handling), `platform.env`,
the lab start order against fake Docker, tunnel signing-key handling and enforcement of the D11 gate
(no production build/up/deploy path; manifest deploy arguments are rejected), and end-to-end dry runs
of both modes that must write nothing. The full infrastructure suite run during installation uses a
unique project, scratch directory and image tags.
