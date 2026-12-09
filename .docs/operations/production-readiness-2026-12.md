# Production readiness: infrastructure v2 (2026-12-09)

**Verdict: READY WITH CONDITIONS.**

The code and configuration of infrastructure v2 passed every check that can run without the real
VPS: a live local stack, a backup-and-restore drill, a bounded load test and an authorized
pentest. **Nothing has been deployed.** Going live is blocked until the conditions in section 3 are
done. Each one depends on something only the owner has (VPS, domain, bucket, secrets), and each must
be checked again on the VPS before the panels or the shop take real traffic.

The WAF stays in `monitor` mode by design (INFRA_V2 rollout). Switching any app to `enforce` is an
owner decision taken after a monitor soak on real traffic, not part of this verdict.

## 1. Evidence by objective

All runs were local: Docker on a 4 vCPU / 16 GB sandbox, Compose project `v2test`
(`infra/test/run.sh`), fake client addresses in 198.18.0.0/15, 198.51.100.0/24 and 203.0.113.0/24, and
throwaway secrets. Numbers show relative cost and order of saturation, not VPS capacity.

| Objective | Status | Evidence |
|---|---|---|
| Stack runs as designed | done locally | `run.sh test`: 60/0 before the latest fixes. On the current images every check has passed in at least one of two runs on reused state (section 4) |
| Network isolation | done locally | pentest: waf-gateway reaches only waf-redis and shop; shop reaches only db and redis; socket-proxy only from infra-status; `data-hub-shop` split (D3) |
| Management plane (D3) | done locally | mTLS: no certificate, revoked certificate, foreign CA and wrong SNI are all refused; TOTP is required; TLS 1.0/1.1 refused |
| Signed config (D4) | done locally | forged envelopes (unknown key, bad signature, garbage) are rejected and the previous config keeps serving; the gateway's Redis user cannot write the config key |
| WAF bypass prevention | done locally, monitor mode | path and host normalisation, request smuggling, oversized requests, real-IP spoofing all held; the one path-classifier gap (L1) is fixed (section 2) |
| Off-site backups (D10) | drilled locally | restic to S3-compatible storage with restore verification; drill PASSED (about 19 s from loss to restore, 21/23 tables equal, WAF events and payloads excluded by design). Details: `backup-and-restore.md` |
| Monitoring and alerting (D9) | static checks | Prometheus, Alertmanager, Loki and Grafana configs and rules validated; **no alert has reached a real Telegram chat** |
| CI/CD with rollback (D11) | mock-tested | deploy mock 61/0, including a health-gated start and automatic rollback; never run against the VPS or GHCR |
| DNS, TLS and origin protection | written | Cloudflare tunnel, origin firewall and PKI scripts; domain is the placeholder `shop.example.com` (D12) |
| Load test | done locally | about 115k requests, 0 errors, no restarts, no OOM kills, no lost events; WAF overhead p99 at most 1 ms; the shop's CPU saturates first |
| Authorized pentest | done locally | 0 critical, 0 high; 3 low and 4 informational findings, all low ones fixed |
| Admin panel attaches containers | done locally | infra-admin onboarding (subnet slots, design check); screenshots of all panels taken through the real mTLS path |
| No mock data | yes | the panels show real stack data only; load-test events are fake traffic and are cleared by `run.sh down --purge` |

## 2. Defects found and fixed in this round

| Finding | Fix | Commit |
|---|---|---|
| Every hub-admin form POST through mgmt-gateway failed with 400 "form expired": a gateway-wide `Referrer-Policy: no-referrer` against Flask-WTF `WTF_CSRF_SSL_STRICT` | `same-origin`; check 4.8b | be07c34 |
| `run.sh up` aborted after grafana.internal was added (hardcoded allow-line count) | count derived from the config | be07c34 |
| L1: `/static/%252e%252e/admin` and `/static/..;/admin` were proxied as `/static/` | path classifier decodes up to 3 rounds and drops `;params` | 974a1c6 |
| L2: panel cookies were `SameSite=Lax`, the design says `Strict` | `Strict` | 974a1c6 |
| L3: `Server: openresty` on both gateways | `more_clear_headers Server` | 974a1c6 |
| I2: `X-Original-URL` / `X-Rewrite-URL` were forwarded | blanked before proxying | 974a1c6 |
| F1: nothing trimmed `waf:events`; waf-redis (200 MB) would fill at about 250-330k events, and config publishing would stop with it | event-sink trims below the oldest pending entry; stream caps 120k / 50k | 9e4f1af (live: 44,888 entries trimmed) |

## 3. Conditions: owner steps that block going live

Runbook: `infra/README.md` "Bootstrap runbook".

1. **VPS (Debian 13)**: `infra/host/bootstrap-debian13.sh` (dry run first), nftables, Docker daemon
   settings, sshd on WireGuard only. Then check from outside that only Cloudflare reaches the
   origin and that 10.66.0.1 is closed.
2. **WireGuard and device certificates**: one peer and one client certificate per person or
   device. The server certificate must include `grafana.internal` (`infra/pki/pki.sh`).
3. **Domain and Cloudflare**: replace `PUBLIC_HOST`, create the tunnel token, add DNS records with
   no origin IP leak (`infra/CLOUDFLARE.md`).
4. **Secrets**: every file in `infra/README.md` "Secrets", plus the Ed25519 signing key generated
   off the repository (`WAF_KEY_ID`).
5. **Off-site backups**: an S3 bucket with versioning or object lock; the restic password kept in
   two safe places; `infra/backup/install.sh --enable`; then **one restore drill on the VPS**.
6. **GitHub**: a `production` environment with required reviewers, deploy SSH key and GHCR token as
   environment secrets; one deploy and one forced rollback against the VPS.
7. **Monitoring**: Telegram bot token and chat id, monitor database roles; **fire one test alert to
   the real chat**.
8. **First run on the VPS**: `run.sh`-equivalent checks against the real stack (the same
   reachability, mTLS and routing checks), then a WAF monitor soak on real traffic before any
   enforce decision.

## 4. Open items that do not block going live

| Item | Why it does not block | Suggested owner action |
|---|---|---|
| The strict suite has not had one clean pass on the current images | every check has passed in one of two runs; run 2 failed only on state left by run 1 (the suite publishes "deny /contact" and expects a fresh stack) | `run.sh down --purge && run.sh up && run.sh test` (deletes the test stack's volumes; needs approval) |
| I1: socket-proxy returns full container JSON (including `Env`) and allows restarting any container id | only infra-status reaches it, with a bearer token; infra-status filters responses and keeps the per-service restart allow-list | accept, or add a response-filtering layer later |
| L3 remainder: built-in 400/413/421 error bodies still say "openresty" | the header is gone; the body only appears on malformed requests | custom `error_page` bodies on both gateways |
| I3: bare-LF request lines accepted | nginx normalises before proxying; no smuggling was possible | none |
| F2: nginx 429 floods create no WAF event | visible in the access log (`action:"-"`) | alert on access-log 429 rate |
| F3 (hub): `app/common/ratelimit.py` `hit()` restarts its window on every request | a client over the limit stays blocked until it is quiet for a full window; the same function guards logins, where that lockout is wanted | owner decision: keep, or use a fixed window (`EXPIRE NX`) for shop pages only |
| Capacity: the shop CPU saturates first (about 1k req/s for /healthz, 230 req/s for /contact locally) | the measurements are local; size this on the VPS | `cpus: 2.0`, configurable gunicorn workers; cache settings and the PGP fingerprint on /contact |
| Alertmanager 0.30 Telegram robustness | known risk, untested against the real API | test alert (condition 7) |
| Hub redis `maxmemory 200mb` + `noeviction` | applied; a full Redis refuses new jobs instead of dropping them | owner may change it |

## 5. Not verified

- Anything on the real VPS, domain, Cloudflare account, S3 bucket, GitHub environment or Telegram
  chat: none of them exist yet.
- Real traffic patterns and false-positive rates (the WAF has only seen test traffic).
- The deploy pipeline against GHCR and the VPS (mock only).
- Performance on the VPS hardware.
- Reputation-poisoning protection through cross-site honeypot embeds (inactive in monitor mode).
