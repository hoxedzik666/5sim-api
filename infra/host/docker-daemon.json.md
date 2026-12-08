# docker-daemon.json (PROPOSED — installed as /etc/docker/daemon.json by bootstrap-debian13.sh)

JSON has no comments, so the reasons live here.

| Key | Why |
|---|---|
| `userland-proxy: false` | published ports use iptables DNAT only, so mgmt-gateway sees the WireGuard peer's 10.66.0.x source (per-peer `allow` lines, INFRA_V2 8) |
| `live-restore: true` | containers keep running while dockerd restarts (unattended Docker upgrades, daemon reloads) |
| `ip: 127.0.0.1` | a port published without an address binds to loopback, never 0.0.0.0 |
| `log-driver: journald`, `tag: {{.Name}}` | container logs go to the host journal (D9: the log shipper reads the journal; retention = journald caps in `journald-platform.conf`). **Overridden per service while `infra/compose.yml` sets `x-logging: driver: json-file`** — see the required changes in `.docs/operations/deploy-and-rollback.md` |
| `no-new-privileges: true` | default for every container (compose sets it per service as well) |
| `default-address-pools` 10.200.0.0/16 in /24s | dynamically created networks never take 172.30.0.0/16 (the fixed platform subnets, INFRA_V2 2.2) or 10.66.0.0/24 (WireGuard) |

Changing `userland-proxy`, `ip`, `log-driver` or `default-address-pools` needs a dockerd restart;
with live-restore enabled first, running containers survive it (bootstrap asks before restarting).
