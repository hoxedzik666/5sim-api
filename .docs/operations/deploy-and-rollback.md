# Deploy and rollback (infrastructure v2, owner decision D11)

Status: **PROPOSED — not deployed.** Everything in this file runs only after the owner has done the
setup steps in section 3. Agents prepare and test locally; the owner approves every production run.

Files: `.github/workflows/release.yml`, `.github/workflows/deploy.yml`, `infra/deploy/*`,
`infra/host/bootstrap-debian13.sh` and its config files in `infra/host/`.

## 1. How a release reaches the VPS

```
git tag v2.1.0 && git push origin v2.1.0
   |
   v  release.yml (automatic)
 validate tag -> CI jobs (ci.yml via workflow_call) -> build 3 images (Buildx, no cache, SBOM +
 provenance) -> push ghcr.io/<owner>/{operations-hub,waf-gateway,platform-panels}:v2.1.0
 -> artifact release-manifest-v2.1.0 (the three sha256 digests)
   |
   v  deploy.yml (manual: Actions > Deploy > Run workflow, action=deploy, tag=v2.1.0)
 waits for the `production` environment reviewers
 -> finds the manifest artifact of the successful release.yml run AT THE TAG'S COMMIT
 -> manifest format/prefix/commit check -> digests compared with GHCR (tag not moved)
 -> WireGuard up (dedicated CI peer 10.66.0.20) -> SSH deploy@10.66.0.1 with the pinned host key
 -> forced command: "deploy v2.1.0" + manifest on stdin -> sudo deploy.sh v2.1.0 --manifest -
 -> WireGuard down, key files removed (always)
   |
   v  infra/deploy/deploy.sh on the VPS (root)
 lock -> manifest check -> preflight -> pull digests -> data services healthy -> BACKUP
 -> migrate + panels-migrate (only after the backup) -> compose up -> health gate per service
 -> image digests verified -> smoke checks -> record release
 any failure after the backup: automatic rollback to the previous release (images only)
```

## 2. Release workflow (`release.yml`)

| Item | Value |
|---|---|
| Trigger | push of a tag `v*` (refused unless `vX.Y.Z[-pre]`); manual re-run only **from the tag ref** ("Use workflow from: v2.1.0") so tests and build use the same commit |
| Tests | `uses: ./.github/workflows/ci.yml` (one definition: hub tests, panels, ai-engineering/WAF, infra-config, gitleaks). `ci.yml` gained a `workflow_call:` trigger for this |
| Build | matrix `operations-hub` (`Dockerfile`), `waf-gateway` (`waf/docker/Dockerfile`, runs the Lua tests in its first stage), `platform-panels` (`panels/Dockerfile`); `linux/amd64`; `pull: true`, `no-cache: true` |
| Tags pushed | `:<tag>` and `:sha-<commit>`; OCI labels source/revision/version (links the package to the repository) |
| Attestations | BuildKit `sbom: true`, `provenance: mode=max` on every image (stored in GHCR next to the image). GitHub artifact attestations (`actions/attest-build-provenance`) only when the repository variable `ENABLE_GITHUB_ATTESTATIONS=true` (private repositories need a plan that supports them); deploy.yml then runs `gh attestation verify` |
| Permissions | workflow `{}`; `packages: write`, `id-token: write`, `attestations: write` only in `build`; everything else `contents: read` |
| Output | artifact `release-manifest-<tag>` (90 days) and the step summary |
| Secrets | none besides `GITHUB_TOKEN` |

### Release manifest v1

`KEY=VALUE`, no spaces, each key once, at most 4096 bytes, never sourced. Written by
`infra/deploy/manifest.sh write`, checked by the same validator (`lib.sh pd_manifest_validate`) on the
runner and again on the host. Example: `infra/deploy/release-manifest.example`.

| Key | Rule |
|---|---|
| `MANIFEST_VERSION` | `1` |
| `RELEASE_TAG` | `vX.Y.Z[-pre]`; must equal the requested tag |
| `GIT_COMMIT` | 40 hex; deploy.yml requires it to equal the tag's commit |
| `SOURCE_REPOSITORY`, `CREATED_AT`, `BUILD_RUN_URL` (optional) | provenance for humans |
| `HUB_IMAGE`, `WAF_IMAGE`, `PANEL_IMAGE` | `<IMAGE_PREFIX><repo>@sha256:<64 hex>`; the host refuses any other prefix (`IMAGE_PREFIX` in `/etc/platform/deploy.conf`) |

### Action pins (resolved 2026-12-08 with `git ls-remote`; all lightweight tags = commit SHAs)

| Action | Tag | Commit |
|---|---|---|
| actions/checkout | v7.0.1 | 3d3c42e5aac5ba805825da76410c181273ba90b1 |
| actions/setup-python | v7.1.0 | 6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 |
| docker/setup-buildx-action | v4.4.1 | f87e5991a6d7451dcb8d9637bfbc97413f497069 |
| docker/login-action | v4.8.0 | 8aa5831fb8d48d8f76594c7ddde61ae58019f550 |
| docker/build-push-action | v7.4.0 | c3c9e263c25d99ce0380d002d59b67737d91b0dc |
| actions/upload-artifact | v7.0.2 | cf430e030ddbb5b0abf93d22962f4752f3646cd9 |
| actions/download-artifact | v8.0.2 | 9000827ccba6bdab643e8b6fd33ac0654aef8333 |
| actions/attest-build-provenance | v4.2.2 | 4d101475d8b20a2381f78447822ac1eab6504dd8 |

Input names were checked against each action's `action.yml` at that commit. **TODO (owner/CI
owner):** the pre-existing jobs in `ci.yml` (`test`, `ai-engineering`, `secrets`) still use
`actions/checkout@v4`, `actions/setup-python@v5`, `gitleaks/gitleaks-action@v2`; pin them the same
way (gitleaks v2.3.9 = ff98106e4c7b2bc287b24eaf42907196329070c7). Dependabot (`github-actions`
ecosystem) can keep the SHAs current.

## 3. Owner setup (once)

### 3.1 GitHub repository settings

1. **Environment `production`** (Settings > Environments > New environment):
   - Required reviewers: the owner (and a second person if there is one; then tick "Prevent
     self-review"). With a single owner, self-approval is the only option - the approval click still
     stops accidental and third-party runs.
   - Deployment branches and tags: **Selected branches and tags** -> `main` only (deploy.yml is
     dispatched from `main`; a modified workflow on another branch cannot reach the secrets).
   - Environment **secrets** (never repository-level):
     | Secret | Content |
     |---|---|
     | `WG_CLIENT_CONF` | full wg-quick config of the CI peer (3.3). No `DNS`, no Pre/Post hooks (the job refuses them) |
     | `SSH_PRIVATE_KEY` | OpenSSH ed25519 private key of the CI deploy key (unencrypted; it is useless without the WireGuard config and only reaches the forced command) |
     | `SSH_KNOWN_HOSTS` | one line `10.66.0.1 ssh-ed25519 AAAA...` - the verified host key (3.4) |
   - Environment **variables** (optional): `DEPLOY_SSH_HOST` (default `10.66.0.1`), `DEPLOY_SSH_USER`
     (default `deploy`).
2. Repository variable `ENABLE_GITHUB_ATTESTATIONS=true` only if the plan supports artifact
   attestations for this repository.
3. Settings > Actions > General: workflow permissions "Read repository contents"; allow only
   GitHub-owned/verified actions plus `docker/*`, and enable "require actions to be pinned to a
   full-length commit SHA" if the plan offers it.
4. Rulesets: protect tags `v*` (only the owner may create, update or delete them) and `main`.
5. GHCR packages (after the first release): keep them **private**; Package settings > Manage Actions
   access: this repository with Write (normally automatic through the `source` label).

### 3.2 GHCR read token for the host

GHCR accepts a **classic** personal access token for `docker login`; create one with only
`read:packages` (ideally on a dedicated machine user with read access to the packages), expiry set.
On the host, without echo and without shell history:

```bash
read -rs t && printf '%s' "$t" | sudo install -m 0600 -o root -g root /dev/stdin /etc/platform/ghcr-read-token; unset t
```

Set `REGISTRY_USER` (the token's user) and `IMAGE_PREFIX=ghcr.io/<owner-lowercase>/` in
`/etc/platform/deploy.conf`. deploy.sh logs in with a temporary `DOCKER_CONFIG`, pulls, logs out and
deletes it, so the credential is never left in `~/.docker/config.json`. If the packages are made
public instead, set `REGISTRY_LOGIN=0` and skip the token.

### 3.3 WireGuard peer for CI

On the owner's machine (never on the server, never printed into a log):

```bash
umask 077; wg genkey | tee ci.key | wg pubkey > ci.pub; wg genpsk > ci.psk
```

- Server `/etc/wireguard/wg0.conf`: new `[Peer]` with `PublicKey = <ci.pub>`, `PresharedKey = <ci.psk>`,
  `AllowedIPs = 10.66.0.20/32`; `wg syncconf wg0 <(wg-quick strip wg0)`; add `<ci.pub> github-ci` to
  `/etc/platform/wg-peers.map`.
- Secret `WG_CLIENT_CONF`:
  ```ini
  [Interface]
  PrivateKey = <ci.key>
  Address = 10.66.0.20/32
  [Peer]
  PublicKey = <server public key>
  PresharedKey = <ci.psk>
  Endpoint = <server public IP>:51820
  AllowedIPs = 10.66.0.1/32
  PersistentKeepalive = 25
  ```
- Then delete `ci.key`/`ci.psk` locally (they live only in the secret and on the server).
- Firewall: the CI peer may reach **only TCP 22**, never `mgmt-gateway` (required change to
  `infra/host/nftables.conf.example`, section 9).

### 3.4 Deploy key and host key pinning

1. CI key, on the owner's machine: `ssh-keygen -t ed25519 -N '' -C github-actions-deploy -f deploy_ci`.
   `deploy_ci` -> secret `SSH_PRIVATE_KEY`; `deploy_ci.pub` -> host bootstrap `--deploy-pubkey`; then
   delete `deploy_ci`.
2. Host key: on the **provider console** (trusted path) read the fingerprint:
   `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`. From a WireGuard peer run
   `ssh-keyscan -t ed25519 10.66.0.1 > kh` and `ssh-keygen -lf kh`; the two fingerprints **must**
   match before `kh`'s line becomes `SSH_KNOWN_HOSTS`. Never paste unverified keyscan output.
3. The workflow uses `StrictHostKeyChecking yes`, its own known_hosts file only, `UpdateHostKeys no`.
   A changed host key fails the run with exit 255 - verify the new key the same way, then update
   the secret.
4. On the host the key line is root-owned in `/etc/ssh/authorized_keys.d/deploy`:
   `restrict,command="/usr/local/sbin/platform-deploy-gate",from="10.66.0.20/32" ssh-ed25519 ...`,
   and sshd's `Match User deploy` adds `ForceCommand`, `PermitTTY no`, `DisableForwarding yes`.

### 3.5 Deploy user and sudo rule

- `deploy`: system user, password field `*` (no password, not a locked account), shell `/bin/sh`
  (sshd needs a shell to run the forced command), **not** in the `docker` group.
- Forced command `infra/deploy/ssh-gate.sh` (installed as `/usr/local/sbin/platform-deploy-gate`)
  accepts only `deploy <tag>`, `rollback <tag|previous>`, `status`; everything else exit 2.
- `/etc/sudoers.d/platform-deploy` (`infra/host/sudoers-platform-deploy`) allows exactly
  `/usr/local/lib/platform-deploy/{deploy.sh <tag> --manifest -, rollback.sh <tag|previous>, status.sh}`
  (sudo regex arguments, sudo >= 1.9.10). The scripts are root-owned copies installed by the
  bootstrap, not the git checkout, so a change to them is a reviewed bootstrap re-run.
- The sudo environment is reset; deploy.sh additionally unsets `HUB_TAG`/`*_IMAGE`/`COMPOSE_*`
  (Compose prefers the caller's environment over env files).

## 4. Host bootstrap (`infra/host/bootstrap-debian13.sh`)

Dry run by default; `--apply` changes the host. Run as root from the checkout (`/opt/5sim-api`).
Rollout phase 0 (INFRA_V2 9), in this order, each step re-runnable:

```bash
sudo bash infra/host/bootstrap-debian13.sh                                   # read the plan
sudo bash infra/host/bootstrap-debian13.sh --apply --deploy-pubkey deploy_ci.pub   # default steps
# WireGuard: owner writes /etc/wireguard/wg0.conf (0600) first
sudo bash infra/host/bootstrap-debian13.sh --apply --only wireguard
sudo bash infra/host/bootstrap-debian13.sh --apply --only ssh-harden --admin-user <you>
#   -> test a NEW ssh session, then within 10 min:  --apply --confirm ssh-harden
sudo bash infra/host/bootstrap-debian13.sh --apply --only ssh-listen-wg --admin-user <you> --i-have-console-access
#   -> ssh <you>@10.66.0.1 over WireGuard, then:   --apply --confirm ssh-listen-wg
sudo bash infra/host/bootstrap-debian13.sh --apply --only nftables --nft-reviewed --i-have-console-access [--pub-if ens3]
#   -> test SSH over WireGuard + the public site, then: --apply --confirm nftables
sudo bash infra/host/bootstrap-debian13.sh --apply --only docker-daemon --allow-docker-restart   # maintenance window
```

| Step | What | Lock-out protection |
|---|---|---|
| packages | ca-certificates, curl, gnupg, jq, openssl, python3, git, openssh-client, sudo, wireguard-tools, nftables, restic, unattended-upgrades, apt-listchanges, chrony, needrestart (`--with-fail2ban` adds fail2ban and python3-systemd) | - |
| docker | Docker CE, buildx, compose plugin from `download.docker.com` (deb822 source, `Signed-By` keyring, fingerprint 9DC8 5822 9FC7 DD38 854A E2D8 8D81 803C 0EBF CD88 checked) | - |
| docker-daemon | `daemon.json`: `userland-proxy:false`, `live-restore:true`, `ip:127.0.0.1`, log driver journald (`tag={{.Name}}`), `no-new-privileges`, dynamic pools 10.200.0.0/16 (reasons: `infra/host/docker-daemon.json.md`); `docker-after-wg.conf` drop-in | reload only; restart only with `--allow-docker-restart` |
| journald | persistent, 2 GB cap, keep 4 GB free, 14-day retention | - |
| sysctl | rp_filter=1, no redirects/source routes, kptr/dmesg restrict, BPF hardening | ip_forward untouched (Docker) |
| unattended | Debian + security + updates origins, no automatic reboot, Docker excluded | - |
| dirs | `/etc/platform` 0700, `/var/lib/platform/releases` 0700 | - |
| deploy-user, deploy-tools, sudoers | section 3.5 (`visudo -cf` before install, `visudo -c` after) | - |
| status-timer | existing `platform-status.*` files | - |
| wireguard (explicit) | enable `wg-quick@wg0` | config must exist, 0600 |
| ssh-harden (explicit) | keys only, `PermitRootLogin no`, `AllowUsers <admin> deploy`, `MaxStartups 10:30:60`, forwarding off, deploy Match block | refuses without the admin's authorized_keys and sudo membership; `sshd -t`; **auto-revert timer** |
| ssh-listen-wg (explicit) | `ListenAddress 10.66.0.1`, ssh after wg0 | needs wg0 address and `--i-have-console-access`; refuses with `ssh.socket` active; auto-revert |
| nftables (explicit) | reviewed `nftables.conf.example` with the real `PUB_IF` -> `/etc/nftables.d/platform.nft`; `/etc/nftables.conf` becomes include-only (no `flush ruleset`, which would wipe Docker's rules) | `nft -c` first; needs `--nft-reviewed --i-have-console-access`; auto-revert |

Auto-revert: a root-only script `/usr/local/sbin/platform-revert-<step>` started by a transient
systemd timer after `--revert-minutes` (default 10). Confirm from a **new** session with
`--apply --confirm <step>`; otherwise the change undoes itself. Keep the provider console open.

## 5. deploy.sh, rollback.sh and friends (on the VPS)

| Script (installed in `/usr/local/lib/platform-deploy/`) | Use |
|---|---|
| `deploy.sh <tag> --manifest <file\|->  [--first-deploy] [--dry-run]` | deploy (stdin when called by the gate); without `--manifest` it redeploys a release stored on the host |
| `rollback.sh previous\|<tag> [--dry-run]` | switch back to a stored release |
| `preflight.sh [<tag>]`, `smoke.sh [<tag>]`, `status.sh` | read-only checks and state |
| `manifest.sh write\|check\|get` | manifest tool (CI and host) |

Configuration: `/etc/platform/deploy.conf` (root 0600, from `infra/deploy/deploy.conf.example`,
parsed against an allow-list). Logs: stderr (returned to the Actions log) and the journal
(`journalctl -t platform-deploy -t platform-deploy-gate`).

### Steps and exit codes

| Exit | Meaning | State |
|---|---|---|
| 0 | deployed (or rolled back) and healthy | release recorded |
| 2 | bad arguments, invalid manifest/config, unknown release | nothing changed |
| 3 | preflight failed (disk < `MIN_FREE_MB`, compose config invalid, secret file missing - by name only, `wg0` down, token file missing/mode, `PUBLIC_HOST` missing/invalid (placeholder only warns unless `REQUIRE_REAL_DOMAIN=1`), no current release without `--first-deploy`), or data services not healthy | nothing changed |
| 4 | another deploy/rollback holds `/run/lock/platform-deploy.lock` | nothing changed |
| 5 | backup failed | images pulled; nothing migrated or restarted |
| 6 | registry login/pull failed | nothing changed |
| 20 | failed after migrations/start began; **automatic rollback to the previous release succeeded** | previous release running and verified |
| 21 | failed and the rollback failed too, or a first deploy failed | **owner action** (section 7) |

Order: pull happens before the backup (a pull failure wastes no backup and the backup-to-migration
window stays short); migrations run only after every configured backup succeeded.

Backup drivers (`BACKUP_DRIVER`, space-separated, all must succeed): `scripts` =
`scripts/backup.sh` per `TARGET:container` (local `pg_dump -Fc`, default `hub:platform-db-1
waf:platform-waf-db-1`); `restic` = `infra/backup/backup.sh run` (D10, encrypted off-site);
`none` only with `ALLOW_NO_BACKUP=1` (tests). Recommended once `infra/backup` is installed:
`BACKUP_DRIVER="scripts restic"`.

Health gate: `migrate`/`panels-migrate` (`MIGRATE_SERVICES`) must exit 0; every other service must be
running and `healthy` (or running for `MIN_UPTIME` s without a healthcheck); `unhealthy` fails at
once, otherwise `HEALTH_TIMEOUT`. Then every container of a release image must run exactly the
manifest's image id.

Smoke checks: (1) `GET /healthz` with `Host: $PUBLIC_HOST` through `waf-gateway` from a throw-away
container on `platform_edge` with the fixed address 172.30.0.250 (never cloudflared's .10; read-only,
no capabilities, no logs). It carries no `CF-Connecting-IP`, so the gateway logs one
`ip_untrusted` line per probe - expected; alert rules should not page on it during a deploy window.
(2) `/readyz` of `shop` and `web`, `/healthz` of `waf-panel`, `infra-admin`, `infra-status` inside
each container on loopback.

### Release state (`/var/lib/platform/releases/`, root 0700)

`current`, `previous` (tags), `history.log` (`time action tag result detail`, tab-separated),
`<tag>/manifest.env`, `<tag>/compose.env` (interpolation: `*_TAG` and `*_IMAGE`), `<tag>/image-ids`,
`<tag>/result` (`migrated=0|1`), `failed/<tag>-<time>/` for failed attempts. Rollbacks use only
these files, so they work after the 90-day artifact expiry.

## 6. Rollback

- **Automatic**: deploy.sh rolls back by itself on any failure after the backup (exit 20/21).
- **Manual from GitHub**: Actions > Deploy > action `rollback`, tag `previous` or `vX.Y.Z` (same
  approval).
- **Manual on the host**: `sudo /usr/local/lib/platform-deploy/rollback.sh previous`.

A rollback re-pulls pruned digests, recreates the app services with `--no-deps` and **does not run
migrations** (an older `migrate` image fails on a newer schema revision), then health gate, digest
check and smoke checks.

### Migrations are forward-only: expand/contract

Database migrations are never rolled back by these scripts. An image rollback is safe only because
every release must keep the schema usable by the **previous** release:

1. **Expand** (release N): add nullable columns/tables/indexes (`CREATE INDEX CONCURRENTLY` where
   needed); the new code writes both old and new shapes; old code keeps working.
2. **Migrate data** in a job or a later release.
3. **Contract** (release N+1 or later, after N is proven): drop/rename the old columns, add
   `NOT NULL`. Never in the same release as the code that stops using them.

Not allowed in one release: rename/drop of a column the previous release reads, `NOT NULL` without a
default on an existing column, type changes the old code cannot read. Reviewers check this with the
`safe-schema-change` skill. If a release breaks the rule anyway, an image rollback fails its health or
smoke checks (exit 21): restore the pre-deploy backup (`scripts/restore_test.sh` into a scratch
database first; restic restore per `infra/backup/` - `.docs/operations/backup-and-restore.md`, being
written by the backup work stream) - a restore over live data is an explicit owner decision.

## 7. Exit 21 runbook (owner)

1. `sudo /usr/local/lib/platform-deploy/status.sh`; `journalctl -t platform-deploy --since -1h`.
2. `docker compose -p platform ps` (the failed attempt is in `releases/failed/`).
3. Try `rollback.sh <older tag>`; if the schema is the problem, follow section 6 (restore).
4. First deploy failed: fix the cause, re-run `deploy.sh <tag> --first-deploy` after removing nothing
   (no release recorded yet).

## 8. Local test evidence (agent, 2026-12-08)

`bash infra/deploy/tests/run-mock-test.sh` (root, local Docker 29.9.3, compose 5.7.1) builds tiny
mock images, pushes them to a local `registry:2` on 127.0.0.1:5550 with htpasswd auth (throw-away
credential), and drives the real scripts against Compose project `v2dep` only; cleans up afterwards.
Result: **61 passed, 0 failed**: refusals (bad tag, tag mismatch, foreign prefix, duplicate key,
missing `--first-deploy`), dry-run changes nothing, first deploy from stdin, second deploy with
backup + history, **health-gate failure -> automatic rollback (exit 20)**, **smoke failure ->
rollback (20)**, **migration failure -> app containers untouched + rollback (20)**, lock (4),
`rollback.sh previous` after pruning images (re-pull by digest through the registry login),
`rollback.sh <tag>`, unknown tag (2), redeploy of a stored release, preflight/smoke/status, ten SSH
gate refusals, test token absent from all logs and state. Not run: a real VPS, GHCR, WireGuard, SSH,
sudo rule in place, the real `infra/compose.yml` stack.

## 9. Required changes in files owned by other work streams

| File | Change | Why |
|---|---|---|
| `infra/compose.yml` | `x-app.image: ${HUB_IMAGE:?}`, `x-panel.image: ${PANEL_IMAGE:?}`, waf-gateway and mgmt-gateway `image: ${WAF_IMAGE:?}` (values `ghcr.io/<owner>/<repo>@sha256:...` from the release's `compose.env`); keep `pull_policy: never` (deploy.sh pulls by digest first) | digest-pinned services; until then deploy.sh tags the pulled digest as `<name>:<tag>` so the current `operations-hub:${HUB_TAG}` form works (tested in the mock) |
| `infra/compose.yml` | remove `build:` from `waf-gateway` and `panels-migrate` in the production file (move to a build/dev overlay) | production never builds; `--no-build` is used anyway |
| `infra/compose.yml` | `x-logging` -> `driver: journald`, `options: {tag: "{{.Name}}"}` (the monitoring overlay already assumes this) | D9; json-file overrides the daemon default |
| `infra/compose.yml` | pass `PUBLIC_BASE_URL: https://${PUBLIC_HOST:?}` to `shop`/`web` (domain doc) | one place for the domain (D12) |
| `infra/host/nftables.conf.example` | input: `iifname $WG_IF ip saddr 10.66.0.20 tcp dport != 22 drop` before the wg0 accept; forward: `ct direction original iifname $WG_IF ip saddr 10.66.0.20 drop` | the CI peer reaches SSH only, never mgmt-gateway |
| `infra/README.md` | `infra/platform.env` -> `/etc/platform/platform.env` (root 0600) incl. `PUBLIC_HOST`; daemon.json now `infra/host/docker-daemon.json` (adds live-restore, journald); link this runbook | one location used by deploy.sh |
| `.docs/architecture/INFRA_V2.md` 2.1 / 5 | "Pull, up and rollback stay owner runbook steps" -> D11 workflow; "SSL Full (strict) to the tunnel" -> see `domain-and-tls.md` | doc drift after D11 |
| `infra/CLOUDFLARE.md` 2.3 | same Full (strict) wording | doc drift |
| `panels/` | bandit findings that make the new CI `panels` job fail: B608 `common/ratelimit.py:32`, B613 bidi characters in `common/textutil.py:7` (use `‪` escapes), B108 `/tmp` in `config.py:114,205`, `gunicorn.conf.py:18,41` (fix or `# nosec <reason>`) | the gate is strict on purpose; not weakened |
