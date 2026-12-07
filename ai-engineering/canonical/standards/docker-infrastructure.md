# Standard: Docker infrastructure

Status: **binding** for `Dockerfile`, `docker-compose*.yml`, `waf/docker/` and any future service.
Owners: `infrastructure-architect` (topology), `docker-engineer` (files), `docker-security-engineer`
(audit). Checked by `aie compose audit`, `aie dockerfile audit` and `aie config audit`.

## 1. Current topology (from the repository, 2026-12-07)

| Service | Image | Network | Published | Health | Notes |
|---|---|---|---|---|---|
| migrate | operations-hub (x-app) | internal | - | - | one-shot `flask db upgrade`, restart "no" |
| web (panel) | x-app | internal | 127.0.0.1:5000 | image HEALTHCHECK /healthz | behind VPN/allowlist |
| shop (public) | x-app, HUB_ROLE=shop | internal | 127.0.0.1:5001 | image HEALTHCHECK | behind the reverse proxy / WAF |
| worker, worker-telegram, scheduler | x-app | internal | - | disabled (no HTTP) | |
| db | postgres:16-alpine | internal | - | pg_isready | volume postgres_data |
| redis | redis:7-alpine | internal | - | redis-cli ping | password required, volume redis_data |
| waf (overlay `waf/docker/compose.waf.yml`) | waf-gateway (OpenResty) | internal | 127.0.0.1:8080 | wget /waf-health | read_only, tmpfs, limits, monitor mode |

Known gaps reported by `aie config audit` (accepted for now, owner decision pending): no resource
limits and no log rotation on the base stack services, writable root filesystems for x-app services,
a single flat `internal` network for all tiers.

## 2. Required for every service

1. Image pinned to a version tag (digest when the update process supports it); no `latest` for third-party images.
2. Runs as a non-root user (Dockerfile `USER` or compose `user:`).
3. `cap_drop: [ALL]` and `security_opt: ["no-new-privileges:true"]`; add capabilities back one by one with a comment.
4. Never: `privileged: true`, the Docker socket (`/var/run/docker.sock`) mounted, `network_mode: host`, `pid: host`, `ipc: host`.
5. Healthcheck for every long-running service, or `healthcheck: disable: true` with a comment why; `depends_on` with `condition: service_healthy` / `service_completed_successfully`.
6. Resource limits: memory, CPU and pids (`deploy.resources.limits.pids`; Compose v5 rejects `pids_limit` next to `deploy.resources.limits`) (new services must have them; the base stack gap is tracked above).
7. Logging with rotation (`json-file` with `max-size` and `max-file`, or the host's journald).
8. `read_only: true` with `tmpfs` for writable paths where the software allows it.
9. Secrets only via `env_file`/`${VAR}` or Docker secrets; never literals in compose, `ENV` or `ARG`.
10. Ports published only for entry points and bound to `127.0.0.1` unless the service is the public edge.

## 3. Networks

Target segmentation (proposal, not yet applied): `edge` (gateway + WAF), `app` (WAF + shop/web),
`data` (app services + db + redis, `internal: true`). Until it is applied, the flat `internal`
network means any compromised container reaches Postgres and Redis - one reason Redis requires a
password. Changes to networks follow the `docker-network-review` workflow.

## 4. Volumes and data

| Volume | Holds | Backup |
|---|---|---|
| postgres_data | the database | `scripts/backup.sh`, restore check `scripts/restore_test.sh` |
| redis_data | queues, rate-limit state (AOF) | not backed up (rebuildable) - owner to confirm |
| hub_backups | database backups | copy off-host (owner) |
| ./sessions (bind) | encrypted Telegram session backups (ADR-011) | sensitive; never read or commit |

## 5. Dockerfiles

Multi-stage builds; pinned bases; `apt-get install --no-install-recommends` and cache cleanup in the
same layer; no `curl | sh`; `COPY` of explicit paths (the `.dockerignore` keeps `.env`, `sessions/`,
`backups/` and dumps out of the context); `HEALTHCHECK`; non-root `USER`. The WAF image runs its Lua
test suite in a test stage before the runtime stage is built.

## 6. Operations agents may and may not run

Read-only through `aie docker *` (fixed argv allow-list: ps, logs, inspect, network ls/inspect,
volume ls/inspect, image ls). Builds and `up` of local stacks are allowed in development. Anything
that removes, prunes, recreates with data loss, restarts production or changes exposure needs the
owner's approval (`.claude/settings.json` asks for those commands; policy section 2).

## 7. Multi-file Compose

Relative paths in overlays are resolved from the **first** `-f` file's directory (the repository
root here). Run overlays from the repository root:
`docker compose -f docker-compose.yml -f waf/docker/compose.waf.yml config --quiet`.
