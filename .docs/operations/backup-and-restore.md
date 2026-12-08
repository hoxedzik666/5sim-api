# Backup and disaster recovery — infrastructure v2 (D10)

Status: **PROPOSED, not installed.** Drilled end to end on a local Docker stack on 2026-12-08
(section 12). Owner decision D10 (`.docs/architecture/INFRA_V2_CONTRACTS.md` section 0): **restic**
with client-side encryption to an **S3-compatible** bucket; the repository password and the S3 keys
live only on the VPS (root-only files) and in the owner's password manager. Installing, creating the
bucket and keys, enabling timers and every restore over live data are **owner steps**.

Code: `infra/backup/` (scripts, systemd units, drill). Local one-off dumps for risky steps stay
`scripts/backup.sh` / `scripts/restore_test.sh` (the latter now also checks waf-db and can restore
into a throwaway container).

## 1. Summary

| | Decision |
|---|---|
| Tool | restic 0.18 (Debian 13 package; drill used the official 0.18.1 static binary, SHA-256 checked) |
| Encryption | client-side (restic: AES-256-CTR + Poly1305, scrypt-derived key); the bucket only ever sees ciphertext |
| Off-site target | S3-compatible bucket at a provider/region other than the VPS (provider: owner decision, gap G1) |
| What | hub db + waf-db as `pg_dump -Fc -Z0` (one consistent MVCC snapshot per database) + recovery configuration that is not in git, together in **one snapshot per run** |
| Schedule | backup **hourly** at :17 (+0-5 min jitter); prune daily in the 03:xx run; `restic check --read-data-subset=5%` **Sundays 04:40**; automated restore verification **Sundays 05:40** |
| Retention | restic: hourly 24, daily 14, weekly 8, monthly 12 (per host, tag `platform`); local dump copies: newest 3 per database |
| RPO | **1 h** (worst case about 1 h 10 min plus the run time) |
| RTO | **4 h** for a full rebuild onto a fresh VPS; the data part measured at seconds for the drill data set (section 12), estimated < 15 min for production sizes |
| Status | `/var/lib/platform/backup/status.json` (for platform-status / infra-status) + node-exporter textfile `/var/lib/node_exporter/textfile/backup.prom` |
| Alerts | exit code != 0, an `ALERT` line in the journal (priority err), metrics; `OnFailure=` hook for crashes and timeouts |

## 2. Inventory of state

| State | Where (v2) | Backed up | How / why not |
|---|---|---|---|
| Hub database | volume `postgres_data` (external `5sim-api_postgres_data`) | **yes, hourly** | `pg_dump` through `docker exec platform-db-1`; never file-level copies of a running data directory |
| waf-db (panel config, users, audit, reputation, snapshots history; schema `infra` too) | volume `waf_db_data` | **yes, hourly** | `pg_dump` through `docker exec platform-waf-db-1`; **data of `waf.events` and `waf.payloads` excluded** (`WAF_EXCLUDE_TABLE_DATA`, section 4) - their schema is kept |
| Hub `.env` (app keys incl. `APP_ENCRYPTION_KEY`, which decrypts stock payloads and sessions) | `/opt/5sim-api/.env` | **yes** (encrypted) | without it a restored hub database cannot decrypt anything |
| Compose file secrets | `/opt/5sim-api/infra/secrets/` | **yes** (encrypted) | db/redis passwords, signing key (D4), panel session + Fernet keys (losing a Fernet key = re-enrolling every TOTP), infra-status token, tunnel token |
| mgmt TLS server cert/key, client CA cert, CRL | `/opt/5sim-api/infra/mgmt/tls/` | **yes** (encrypted) | the CA **private keys** are on the owner's offline CA machine (`infra/pki/`), not on the VPS: back that machine up separately (owner) |
| WireGuard server config (private key, peers) | `/etc/wireguard/` | **yes** (encrypted) | same server key = clients keep working after a rebuild |
| Gateway public keys, `min_serial` | `/opt/5sim-api/waf/keys/` | **yes** | also in git; the host copy may be ahead |
| Encrypted Telegram sessions (ADR-011) | `/opt/5sim-api/sessions/` | **yes** (already Fernet-encrypted, encrypted again by restic) | |
| Host config | `/opt/5sim-api/infra/platform.env`, `/etc/platform/platform-status.env`, `/etc/platform/wg-peers.map`, `/etc/nftables.conf`, `/etc/docker/daemon.json` | **yes** | missing paths are skipped with a warning (`missing_paths` in status) |
| Repository password, `backup.env`, S3 credentials file | `/etc/platform/` | **NEVER** | always `--exclude`d; a backup path that *is* one of them is refused; restore-verify fails if one ever appears in a snapshot. They live in the password manager |
| Hub redis (RQ queues) | volume `redis_data` | no | transient queue; job records are in the hub database (`jobs`); check queued jobs after a restore (section 9, step 10) |
| waf-redis | volume `waf_redis_data` | no | rebuildable: the publisher re-signs and re-publishes the config, streams refill |
| App-made dumps | volume `hub_backups` | no | duplicates of what this backup takes |
| Images | GHCR (D11) | n/a | rebuilt/pulled by tag; the release manifest names the digests |
| Monitoring data (Prometheus, Loki, Grafana) | monitoring volumes | no | history only; dashboards/rules are in git |

## 3. RPO and RTO

**RPO 1 h.** The Delivery Hub sells one-time digital goods. Restoring an older state reopens stock
items that were delivered after the snapshot (`pool` items become `available` again: double-sell
risk) and loses buyer links issued in the gap. Hourly logical dumps of databases this size cost
seconds (drill: about 3 s per run end to end) and a few hundred kB to MB of compressed upload, so a
daily baseline is not worth the extra exposure. Below 1 h would need continuous WAL archiving
(pgBackRest / WAL-G): more moving parts and a second restore path. Revisit only if the owner needs
minutes.

**RTO 4 h** for a full rebuild onto a fresh VPS, dominated by steps that do not depend on data size:

| Step (section 9) | Estimate |
|---|---|
| order/provision VPS, console access | 15-30 min |
| bootstrap (packages, Docker, journald, sysctl, deploy user) | 15 min |
| WireGuard + SSH over wg0 (restored server key, so clients keep their config) | 15 min |
| restic install + repository files from the password manager | 10 min |
| restic restore (drill: 0.6 s for 1.6 MB; production: minutes) | 5 min |
| images (GHCR pull or rebuild), volumes, data services | 20 min |
| `pg_restore` (drill: 0.2-0.3 s per database), migrations (no-op), compose up | 10 min |
| verification and smoke checks, owner review of the gap (section 9, step 10) | 60 min |
| **total** | **about 2.5-3 h; 4 h target with margin** |

No DNS change is needed: the public path is the Cloudflare tunnel, and the restored `tunnel_token`
reconnects the tunnel from the new host (INFRA_V2 5).

## 4. Retention

restic `forget --keep-hourly 24 --keep-daily 14 --keep-weekly 8 --keep-monthly 12 --group-by host`
for snapshots with tag `platform` of `BACKUP_HOST`; `--prune` in the 03:xx run only (prune rewrites
packs and is the expensive part).

- **hourly 24**: a bad migration, a mistaken bulk change or a deleted product noticed later the
  same day can be undone to within an hour.
- **daily 14**: problems noticed after a weekend or a short absence.
- **weekly 8**: two months of weekly points for slow-burning issues (silent data corruption).
- **monthly 12**: one year, for accounting/dispute questions about past deliveries.
- **local 3**: the last three hours on the host itself for the fastest single-database rollback
  without downloading anything (0600 files in `/var/backups/platform/local/`, hard links to the
  staged dumps).

Storage (hypothesis, to be confirmed after a month): at most about 58 retained snapshots; each adds
at most the compressed size of the dumps (drill: 1.6 MB of dumps -> 0.3 MB uploaded). Deduplication
between runs only helps once dumps are larger than restic's ~1 MiB chunks (in the drill 250 new
rows changed almost every chunk of a 1.5 MB dump).

**Privacy (owner decision O1).** D5 keeps events 30 days and payload excerpts / full client IPs
7 days. Twelve monthly snapshots would keep that data for a year, so the waf dump excludes the data
of `waf.events` and `waf.payloads` by default (telemetry, not needed to restore protection). Still
retained for up to 12 months: `waf.ip_reputation` (full IPs while active, contract 3) and the hub's
buyer-related rows. If that is too long, lower `KEEP_MONTHLY` (e.g. 3) or exclude `waf.ip_reputation`
data too (`WAF_EXCLUDE_TABLE_DATA="waf.events waf.payloads waf.ip_reputation"`).

## 5. Security of the repository

- The repository password is the single key to every snapshot. **Two places**: the root-only file
  on the VPS (`/etc/platform/restic.pass`, 0400) and the owner's password manager. Lost in both =
  every backup is unusable (section 10).
- S3 key: restricted to this bucket. With plain S3 credentials a compromised VPS root can delete
  the repository. Mitigation (owner, provider-dependent, gap G3): bucket **versioning with a
  lifecycle rule** (keep deleted versions 30 days) or **object lock** in governance mode; or a second
  copy pulled by a machine the VPS cannot reach.
- The scripts never put secrets on a command line: they parse the env file (allow-listed keys,
  never sourced), keep secrets in unexported variables and give them only to restic (a subshell that
  drops every other exported variable). An inline `RESTIC_PASSWORD` is refused. Repository and
  credential keys are taken **only** from the env file: an `AWS_*` already exported in root's shell
  (other tooling) is ignored with a warning instead of silently sending the backup to another account
  (found in the drill).
- Restore-verify restores secrets into a private `/var/tmp` (systemd `PrivateTmp`) and deletes them
  on exit. Throwaway database containers have `--network none`.
- Scripts run from `/usr/local/lib/platform-backup` (root:root 0755), never from the checkout that
  the deploy user can write to.

## 6. Install (owner, on the VPS)

```bash
# 1. restic (Debian 13: apt install restic -> 0.18.x) and jq; bootstrap-debian13.sh installs both.
# 2. scripts + units (dry run first):
sudo /opt/5sim-api/infra/backup/install.sh --dry-run
sudo /opt/5sim-api/infra/backup/install.sh
# 3. repository password (never shown on screen):
sudo install -m 0400 -o root -g root /dev/null /etc/platform/restic.pass
sudo sh -c 'umask 077; openssl rand -base64 48 | tr -d "\n" > /etc/platform/restic.pass'
#    -> copy it into the password manager NOW (e.g. `sudo cat` into the manager's secure note from a
#       console session; never paste it into chat, tickets or shell history).
# 4. S3 credentials file (root 0600) with profile [platform-backup] - see backup.env.example
sudo install -m 0600 -o root -g root /dev/null /etc/platform/restic-s3.credentials
sudoedit /etc/platform/restic-s3.credentials
# 5. settings:
sudo install -m 0600 -o root -g root /opt/5sim-api/infra/backup/backup.env.example /etc/platform/backup.env
sudoedit /etc/platform/backup.env        # RESTIC_REPOSITORY, BACKUP_HOST, ...
# 6. first run by hand, then the timers:
sudo /usr/local/lib/platform-backup/backup.sh init
sudo /usr/local/lib/platform-backup/backup.sh run --dry-run
sudo /usr/local/lib/platform-backup/backup.sh run
sudo /usr/local/lib/platform-backup/restore-verify.sh
sudo /opt/5sim-api/infra/backup/install.sh --enable
systemctl list-timers 'platform-backup*'
```

Store in the password manager (entry "platform backup"): `RESTIC_REPOSITORY`, the repository
password, the S3 access key pair, the provider's console login, and `BACKUP_HOST`.

## 7. Operation

| Command (root) | What |
|---|---|
| `backup.sh run [--dry-run]` | dumps -> local copies -> restic backup (one snapshot) -> forget (+prune at `PRUNE_HOUR`) |
| `backup.sh init [--dry-run]` | create the repository if missing (idempotent; format 2, compression) |
| `backup.sh check` | `restic check --read-data-subset=5%` |
| `backup.sh prune [--dry-run]` | forget + prune now |
| `backup.sh snapshots` | this host's snapshots (ids, times, tags) |
| `restore-verify.sh [--snapshot ID] [--targets "hub waf"]` | section 8 |

Snapshot tags: `platform`, `run:<UTC time>`, `trigger:timer|manual|deploy`, and `deploy:<release>`
when `infra/deploy/deploy.sh` passes `PLATFORM_DEPLOY_TAG` (the restore point right before that
release's migrations).

A deploy (D11) may run the backup while a timer job holds the lock: all jobs share
`/var/lib/platform/backup/.lock` and wait up to `LOCK_WAIT` seconds (default 3000). For deploys pass
a shorter `LOCK_WAIT` (for example 600) so a weekly check cannot stall a release for long.

### Status file (`/var/lib/platform/backup/status.json`, root 0640)

Written atomically after every step. Metadata only: no paths of secrets, no repository URL, no keys.

```json
{"schema": 1, "generated_at": 0, "host": "platform-vps",
 "last_backup_ok": 0, "last_offsite_ok": 0, "last_offsite_snapshot": "cf877dec",
 "last_offsite_duration_s": 1, "last_offsite_bytes_added": 0, "last_offsite_bytes_uploaded": 0,
 "missing_paths": 0, "last_forget_ok": 0, "last_prune_ok": 0,
 "dumps": [{"database": "hub", "file": "hub_20261208T122106Z.dump", "size": 0, "mtime": 0,
            "sha256": "...", "server_version": "16.16", "db_name": "appdb", "duration_s": 0.29}],
 "last_run": {"run_id": "...", "trigger": "timer", "started_at": 0, "finished_at": 0,
              "duration_s": 2, "ok": true, "stage": "done", "error": null},
 "retention": {"hourly": 24, "daily": 14, "weekly": 8, "monthly": 12, "local_keep": 3},
 "last_check_ok": 0, "last_check": {"ok": true, "subset": "5%", "duration_s": 1, "error": null},
 "last_restore_test": 0, "last_restore_duration_s": 12.4,
 "last_restore": {"ok": true, "snapshot": "cf877dec", "duration_s": 12.4, "restic_restore_s": 0.6,
                  "databases": [{"database": "hub", "restore_ok": true, "checks_ok": true,
                                 "append_only_probe_ok": true, "row_counts": {"users": 25},
                                 "pg_restore_s": 0.3, "failures": []}],
                  "config": [{"path": "/opt/5sim-api/infra/secrets", "files": 19}]}}
```

On failure `last_run` / `last_check` / `last_restore` carry `ok: false`, `stage` and an `error` code
(`precondition: ...`, `incomplete`, `repo_missing`, `locked`, `wrong_password`, `checksum_mismatch`,
`repository_secret_in_snapshot`, `snapshot_not_found`, `checks:<db>:<detail>`, ...).

### Metrics (`backup.prom`, textfile collector, 0644)

| Metric | Labels |
|---|---|
| `platform_backup_last_success_timestamp_seconds` | `kind` = dump, offsite, prune, check, restore_verify |
| `platform_backup_last_run_success` (1/0) | `kind` = backup, check, restore_verify |
| `platform_backup_last_run_timestamp_seconds` | same |
| `platform_backup_last_duration_seconds` | same (restore_verify = RTO evidence) |
| `platform_backup_dump_size_bytes` | `database` |
| `platform_backup_unit_failed_timestamp_seconds` (file `backup_unit_failures.prom`, OnFailure hook) | `unit` |

Proposed alert rules (monitoring stream, D9; not in this change):

```yaml
- alert: BackupOffsiteStale            # RPO 1 h: two missed runs
  expr: time() - platform_backup_last_success_timestamp_seconds{kind="offsite"} > 2.5 * 3600
- alert: BackupRunFailed
  expr: platform_backup_last_run_success{kind="backup"} == 0
- alert: BackupCheckStale
  expr: time() - platform_backup_last_success_timestamp_seconds{kind="check"} > 8 * 86400
- alert: BackupRestoreVerifyStale
  expr: time() - platform_backup_last_success_timestamp_seconds{kind="restore_verify"} > 8 * 86400
- alert: BackupUnitFailed
  expr: time() - platform_backup_unit_failed_timestamp_seconds < 3 * 3600
- alert: BackupMetricsMissing          # textfile not written at all (hook or collector broken)
  expr: absent(platform_backup_last_success_timestamp_seconds{kind="offsite"})
```

Log-based: journal lines of `SyslogIdentifier=platform-backup` containing `ALERT` (priority err
under systemd). After a disaster recovery the status starts empty, so the stale alerts fire until the
first new run: expected.

## 8. Automated restore verification (weekly)

`restore-verify.sh` never touches live data:

1. newest snapshot of this host with tag `platform` (or `--snapshot`);
2. fails if the password file, `backup.env` or the credentials file is in the snapshot;
3. `restic restore` into `VERIFY_WORK_DIR/<run>` (0700; whole snapshot with `VERIFY_CONFIG=1`);
4. `sha256sum --check --strict` of the restored dumps against the snapshot's `MANIFEST.sha256`
   (written at backup time);
5. per dump: throwaway `postgres:16-alpine` (`--network none`, unique name, label
   `platform.backup=restore-verify`), `pg_restore --exit-on-error --single-transaction --no-owner
   --no-acl`, then: required tables present and non-empty (`HUB_REQUIRED_TABLES`, default
   `alembic_version roles users audit_events`; `WAF_REQUIRED_TABLES`, default `waf.alembic_version
   infra.alembic_version waf.users`), exactly one row per `alembic_version`, append-only triggers
   present and enabled (`audit_events_append_only` in the hub; `waf.audit_events`,
   `waf.config_versions`, `waf.published_snapshots`, `infra.audit_events` in waf-db), and a probe that
   an `UPDATE` of an audit row is rejected by the trigger; row counts of the key tables are recorded;
6. counts of restored files per configuration path (never names or contents);
7. result, durations (RTO evidence) into status + metrics; on success `last_restore_test` and the
   stamp `/var/lib/platform/last_restore_test` (what platform-status already reads);
8. cleanup of containers (`docker rm -f -v`) and the scratch directory, also on failure; stale
   containers of an interrupted run (label + name prefix) are removed at the next start.

## 9. Disaster recovery onto a fresh Debian 13 VPS (runbook)

Who: the **owner** executes; an agent may prepare and review but runs nothing on the production host.
Keep a log of each step with its time (RTO evidence).

0. **Decide and freeze.** Old host gone or untrusted? If it might be compromised, treat every
   secret in the snapshot as leaked: restore first, then rotate (section 11). Note the time of the
   newest usable snapshot (the RPO actually achieved).
1. **Host bootstrap.** New Debian 13 VPS with console access. Copy the repository to
   `/opt/5sim-api` (git clone of the released tag). Run
   `infra/host/bootstrap-debian13.sh` (dry run, then `--apply`; steps per
   `.docs/operations/deploy-and-rollback.md`): packages (incl. `restic`, `jq`), Docker, daemon.json,
   journald, sysctl, dirs, deploy user, deploy tools, status timer.
2. **Repository access from the password manager.** Recreate `/etc/platform/restic.pass` (0400),
   `/etc/platform/restic-s3.credentials` (0600) and `/etc/platform/backup.env` (0600, same
   `RESTIC_REPOSITORY` and **same `BACKUP_HOST`**). Install the backup tooling:
   `infra/backup/install.sh` (no `--enable` yet). Check access: `backup.sh snapshots`.
3. **Restore files** (into a staging directory first, never straight over `/`):
   ```bash
   install -d -m 0700 /root/dr
   # env from the files only; unset any AWS_* your shell may carry:
   env -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY -u AWS_SESSION_TOKEN \
     RESTIC_REPOSITORY="$(sed -n 's/^RESTIC_REPOSITORY=//p' /etc/platform/backup.env)" \
     RESTIC_PASSWORD_FILE=/etc/platform/restic.pass \
     AWS_SHARED_CREDENTIALS_FILE=/etc/platform/restic-s3.credentials AWS_PROFILE=platform-backup \
     restic restore latest --host <BACKUP_HOST> --tag platform --target /root/dr
   (cd /root/dr/var/backups/platform/staging && sha256sum --check --strict MANIFEST.sha256)
   ```
   (`latest` or a chosen snapshot id from `backup.sh snapshots`; `deploy:<release>` tags mark
   pre-deploy points.)
4. **WireGuard.** `install -m 0600 /root/dr/etc/wireguard/wg0.conf /etc/wireguard/`, then the
   bootstrap `wireguard` step (armed auto-revert) and `ssh-listen-wg` / `nftables` steps as in the
   bootstrap runbook. The restored server key means existing client configs work unchanged (update
   the endpoint address on the clients if the public IP changed).
5. **Secrets and config into place** (preserve modes and owners, `cp -a`):
   `/root/dr/opt/5sim-api/.env` -> `/opt/5sim-api/.env`;
   `.../infra/secrets/` -> `/opt/5sim-api/infra/secrets/` (dir 0700 root, files 0444);
   `.../infra/mgmt/tls/` -> `/opt/5sim-api/infra/mgmt/tls/` (`server.key` uid 65534 0400);
   `.../infra/platform.env`, `.../sessions/`, `.../waf/keys/` (compare with git), and
   `/etc/platform/{platform-status.env,wg-peers.map}`, `/etc/nftables.conf` (review before loading).
6. **Volumes and data services.** Create the external hub volumes the compose file expects:
   `docker volume create 5sim-api_postgres_data && docker volume create 5sim-api_hub_backups`
   (or set `HUB_PG_VOLUME` / `HUB_BACKUPS_VOLUME`). Get the images (GHCR pull of the release named in
   the release manifest, or `docker build` as in `infra/README.md`). Start **only** the databases:
   `docker compose --env-file infra/platform.env -f infra/compose.yml up -d --wait db waf-db`
   (waf-db's init script creates the four LOGIN roles from the restored secrets).
7. **Load the dumps** (the databases are new and empty; each restore is one transaction):
   ```bash
   S=/root/dr/var/backups/platform/staging
   docker exec -i platform-db-1 sh -c 'pg_restore --exit-on-error --single-transaction --no-owner -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < $S/hub.dump
   docker exec -i platform-waf-db-1 pg_restore --exit-on-error --single-transaction --no-owner -U waf -d waf < $S/waf.dump
   ```
   Load **before** `migrate` / `panels-migrate` run (otherwise the migrations create empty tables
   that collide with the dump).
8. **Compose up.** `up migrate panels-migrate` (both are no-ops at the restored revision;
   panels-migrate re-applies the grants), then the rest of the stack, or `infra/deploy/deploy.sh
   <tag>` (its own backup step then takes the first backup of the new host).
9. **Verification.** Smoke checks (`infra/deploy/smoke.sh`; `/healthz`, `/readyz`, `/waf-health`,
   login pages over WireGuard + mTLS); `scripts/restore_test.sh` style counts on the live databases
   compared with the restore-verify counts of the same snapshot; `wg show wg0 latest-handshakes`;
   tunnel connected (site reachable through Cloudflare). Then `install.sh --enable` and one manual
   `backup.sh run` + `restore-verify.sh` on the new host.
10. **Close the gap (owner).** Everything between the snapshot time and the outage is lost:
    keep the shop closed or products inactive until reconciled; compare payments/orders received
    after the snapshot time with `delivery_links`; disable `pool` stock items that were delivered in
    the gap (they show as `available` again); check `jobs` in state queued/running (the RQ queue was
    not restored; re-run product actions where needed, `job-debug` skill); re-publish the WAF config
    (new serial). Record the achieved RPO and RTO.
11. **Clean up** `/root/dr` (`rm -rf`; it holds every secret in clear).

Partial restore (one database, e.g. after a bad migration): restore the dump into a scratch
database first (`scripts/restore_test.sh` or `restore-verify.sh --snapshot <id>`), stop the writers,
take a fresh backup, then restore over the live database **only with the owner's explicit approval**
(`dropdb`/`createdb` + `pg_restore --single-transaction`). Single files:
`restic restore <id> --include <path> --target /root/dr`, then copy.

## 10. Key-loss scenarios

| Lost | Effect | Recovery |
|---|---|---|
| Repository password, VPS file only | backups fine | copy from the password manager |
| Repository password, **both places** | **every snapshot is unreadable; no recovery exists** | immediately `restic init` a new repository (new password, stored twice) and take a backup while the host still runs; old repository is useless |
| S3 keys | bucket unreachable, data intact | provider console: new key pair, update file + password manager |
| Provider account / bucket deleted | off-site copy gone | local copies (3 h) only; new bucket + `init` + backup at once; consider versioning/object lock (G3) |
| VPS (disk, provider, compromise) | service down | section 9 with the password manager entries |
| Password manager | no off-site restore possible if the VPS is lost at the same time | keep an export of the "platform backup" entry in a second safe place (e.g. sealed paper copy) - owner decision O2 |
| `APP_ENCRYPTION_KEY` / panel Fernet keys | encrypted columns unreadable / TOTP re-enrolment | they are in the snapshot (`.env`, `infra/secrets`); no separate copy needed while the repository is usable |
| Offline CA keys (`infra/pki`) | no new client certificates / CRL updates | not on the VPS: the owner backs up the CA machine; otherwise new CA + re-issue every device certificate |

## 11. Who does what

| Role | Responsibility |
|---|---|
| Owner | provider + bucket + scoped key, versioning/object lock, password manager entries (two places), install, enabling timers, DR execution, restores over live data, rotation after a compromise, reviewing failed-backup alerts |
| systemd timers | hourly backup, weekly check, weekly restore verification; OnFailure hook |
| Monitoring (D9) | alert rules on the metrics and the `ALERT` journal lines -> Alertmanager -> Telegram |
| Agents (devops-engineer etc.) | maintain `infra/backup/`, run the local drill (`infra/backup/drill/drill.sh`) after changes, review DR readiness; never run anything on the production host |

## 12. Drill evidence (2026-12-08, local Docker, compose project `v2bak`)

`DRILL_DIR=<scratch outside the repo> RESTIC_BIN=<restic> infra/backup/drill/drill.sh` - repeatable,
throwaway secrets only, cleans up every `v2bak` resource. Setup: S3 stand-in `rclone serve s3`
(rclone 1.69; MinIO images were not resolvable through this environment's registry mirror - restic
uses the same S3 protocol for both), PostgreSQL 16.16 as in v2 (uid 70, read-only root, file
secrets, waf-db init script), hub schema from this repository's `migrations/` (head 0011), waf-db via
`python -m panels.migrate` (waf_0001, infra_0001), synthetic rows (`seed_*.sql`: hub 25 users,
12 products, 3000 stock items, 800 links, 6250 audit events; waf-db 20000 events, 500 payloads,
200 reputation rows, 30 config versions/snapshots, audit rows). The restic password file sat
**inside** a backed-up directory on purpose.

| Step | Result | Time |
|---|---|---|
| `backup.sh init` | repository created (format 2) | 2.2-2.9 s |
| `backup.sh run --dry-run` | plan only, nothing written | 1.9 s |
| `backup.sh run` (1st) | hub 1.47 MB + waf 0.11 MB dumped, snapshot of 19 files, 1.62 MB new -> 0.34 MB uploaded | 2.8 s |
| `backup.sh run` (2nd, after 251 more rows, `PLATFORM_DEPLOY_TAG`) | 0.32 MB uploaded | 2.5 s |
| `backup.sh check` (5%) | no errors | 0.7 s |
| simulated host loss | db + waf-db containers and volumes, local dumps, status, cache and config tree deleted; only the "password manager" copy of the three repository files kept | - |
| `restore-verify.sh` | password/env/credentials **not** in the snapshot; checksums equal manifest; both dumps restored into network-less throwaway containers; all required tables non-empty; 5 append-only triggers present; UPDATE probe rejected in both; config file counts | 11.1-12.6 s (restic restore 0.6-0.8 s, container start ~1.5 s each, pg_restore 0.2-0.3 s each) |
| full DR restore into new containers | compose up 3.0 s, restic restore 0.6 s, pg_restore hub 0.3 s / waf 0.2 s, hub migrate no-op 0.9 s, panels-migrate (grants) 0.5 s | **5.6 s** |
| loss -> data fully restored (incl. restore-verify) | | **17.8-19.2 s** |
| comparison | 21 of 23 compared tables equal in row count **and** per-table md5 of all rows; the other two are `waf.events` / `waf.payloads` (data excluded by design, restored empty); 15 config files byte-identical; grants: `waf_panel` SELECT config_versions = t, `event_sink` INSERT events = t, `infra_admin` on waf.users = f | |

Failure-path checks (same session): missing container -> exit 2, `ALERT` line, `last_run.ok=false`
with stage/error, metric 0; container from another compose project refused; env file mode 0640
refused; inline `RESTIC_PASSWORD` refused; unknown key refused; a backup path that is the password
file refused; unknown snapshot id -> `snapshot_not_found`; truncated dump -> `pg_restore` error,
exit 1; empty required table -> `empty:<table>`, exit 1; OnFailure hook writes its metric lines.
`systemd-analyze verify` on all units (paths stubbed): clean. `scripts/restore_test.sh`: default
live-scratch mode (hub and waf) and throwaway mode pass.

Drill scale caveat: the data set is small. Production timings scale with database size (pg_dump /
pg_restore roughly linear); re-measure with `restore-verify.sh` on the real host - its duration is in
status and metrics every week.

## 13. Integration changes needed in other work streams

| File (owner stream) | Change |
|---|---|
| `infra/host/platform-status.sh` + `platform-status.env.example` | read `/var/lib/platform/backup/status.json` (new `BACKUP_STATUS_FILE`, validated with `jq` or strict regexes) and add to `backups.json`: `last_offsite_ok`, `last_offsite_snapshot`, `last_check_ok`, `last_restore_ok` (bool), `last_restore_duration_s`, `last_run_ok`, `last_run_error`; set `BACKUP_SOURCES="hub:/var/backups/platform/local:hub_*.dump waf:/var/backups/platform/local:waf_*.dump"`. `last_restore_test` keeps working unchanged (stamp file) |
| `panels/infra_status/host_status.py::_backups` + contract section 6 | forward the new fields (allow-list; ints/strings/bools validated); infra-admin backups card: show off-site age, check age, restore-verify result and duration |
| `infra/deploy/lib.sh` (`CFG_RESTIC_BACKUP_CMD`) + `deploy.conf.example` | default `/usr/local/lib/platform-backup/backup.sh run` instead of `/opt/5sim-api/infra/backup/backup.sh run` (root must not execute from the checkout); pass `LOCK_WAIT=600`; `PLATFORM_DEPLOY_TAG` is already passed and now becomes the snapshot tag `deploy:<tag>` |
| `infra/host/bootstrap-debian13.sh` | optional step `backup-tools` = `infra/backup/install.sh` (no `--enable`) |
| monitoring (D9): node-exporter service + `infra/monitoring/prometheus/rules/` | node-exporter with `--collector.textfile.directory=/var/lib/node_exporter/textfile` (host dir mounted read-only); alert rules from section 7; existing `BackupTooOld` (26 h, `platform_backup_last_time_seconds`) fits the old daily model - for RPO 1 h use the off-site metric (2.5 h) |
| `infra/README.md` | link this document; replace the "TARGET=waf scripts/backup.sh" data-safety note with "infra/backup (hourly, off-site)" |
| `infra/compose.yml` | none required; its comment "waf_db_data ... not yet in scripts/backup.sh" is outdated (now covered) |

## 14. Gaps

- **G1** No real S3 provider account/bucket yet (owner): choose provider and region, create a
  bucket-scoped key, run the install section.
- **G2** The off-host copy of the repository password exists only once it is in the password manager
  (and, per O2, a second safe place). Until then a lost VPS means lost backups.
- **G3** Bucket versioning / object lock not configured (provider-dependent); without it a
  compromised host can delete the repository.
- **G4** Never run under real systemd here (units statically verified only); first install on the
  VPS should watch one timer run in the journal.
- **G5** The drill used rclone instead of MinIO and a small data set; production RTO must be read
  from the weekly restore-verify.
- **G6** restic release signature (GPG) not verified in the drill (key server blocked by the egress
  policy); SHA-256 against the release's `SHA256SUMS` only. Production uses the Debian package.
