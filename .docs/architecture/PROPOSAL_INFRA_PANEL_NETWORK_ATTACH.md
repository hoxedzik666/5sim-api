# Proposal: attaching containers to networks from the Infra panel

**Status: PROPOSED, not implemented. Needs an owner decision (see section 6).** Nothing in the
code, Compose files or socket-proxy rules has been changed for this proposal.

Request (owner, 2026-12-12): "in infra.internal, add containers to networks" — a button in the
Infra admin panel that connects a container to a Docker network.

## 1. Where things stand

- The Networks page (`panels/infra_admin/templates/infra/networks.html`, view `networks()` in
  `panels/infra_admin/views.py`) already lists every network with its members and marks drift
  against the design table in `INFRA_V2.md` section 2.2 (missing member, unexpected member,
  `internal` or subnet mismatch). It is read-only; the INFRA_V2 page table lists no action for it.
- `infra-admin` never talks to Docker. `infra-status` is the only client of `socket-proxy`, and
  `infra/socket-proxy/haproxy.cfg` allows exactly `GET` on `_ping`, `version`, `containers/json`,
  `containers/<id>/json|stats`, `networks[/<id>]`, plus `POST containers/<id>/restart` only when
  `ALLOW_RESTARTS=1` (D1, D2; threat model C1).
- New containers already have a path: App onboarding renders a frozen bundle
  (`infra/apps/<id>.override.yml` with networks, `CHECKLIST.md`, ...) that the owner applies on the
  host through the deploy runbook. "The panel never applies anything" (D1).
- Pull, up and rollback run only from `infra/deploy/*` started by the approved `deploy.yml` (D11).

## 2. Why a live "connect" button is high risk

Network membership is the segmentation control of this stack, not a convenience:

| Connect | Effect |
|---|---|
| `waf-gateway` to `admin-hub` or `mgmt` | the public plane reaches the admin UIs; `deny_paths` does not cover every panel route (threat model C2) |
| `shop` to `data-hub` | the public shop reaches `web:5000` directly (seen in the live test of 2026-12-09) |
| anything to `socket` | that container reaches `socket-proxy`, i.e. the Docker API |
| anything to `edge` or `egress-*` | outbound internet from a tier designed without it (exfiltration path) |
| anything to `waf-control` | direct access to `waf-db` and `waf-redis` |

Further problems specific to Docker:

1. `POST /networks/{id}/connect` names the container in the JSON body. HAProxy can match the network
   in the path but cannot reliably validate the body, so the proxy cannot enforce which container
   may join which network: all of that would rest on `infra-status` alone.
2. A runtime connect is not in Compose. The next `deploy.sh` (or `compose up`) recreates the
   container without it, and until then the host differs from the reviewed files in git. That
   breaks D11 (reproducible, approved deployments) and makes drift reports lie in both directions.
3. A stolen owner session plus a TOTP code (or a bug in `infra-status`) would turn one click into a
   segmentation bypass, the most damaging single action in the panel after a socket mount.

## 3. Options

### A. Network change request with a bundle (recommended)

Same model as App onboarding, applied to networks:

- Networks page: "Propose change" per network -> pick a service and *connect* or *disconnect*.
- The request is validated against rules (below), stored as a draft, approved by the **owner with
  step-up**, then frozen as a bundle: `infra/networks/<request-id>.override.yml` (the `networks:`
  change for that one service), the updated row of the INFRA_V2 section 2.2 table, `CHECKLIST.md`
  (what the change exposes, how to verify with `aie compose audit` and the smoke checks, how to
  revert) and `MANIFEST.txt` with SHA-256 sums.
- The owner commits the bundle and deploys through the normal D11 path. The Networks page then shows
  the new member as expected, not as drift.
- Validation rules: never `socket`, `edge`, `waf-control`, `mgmt-ingress`; never a public-plane
  service (`waf-gateway`, `shop`, `cloudflared`) on an admin, mgmt or data network; never a
  management service on an `app-*-public` network; a connect that would put a public and an admin
  service on one network is refused; at most one change per request.
- No Docker write access anywhere. socket-proxy rules stay as they are.

### B. Drift repair only, live, off by default (optional add-on)

For the case "a container lost a network it is supposed to have" (for example after a manual
`docker network disconnect`):

- `infra-status` gets `POST /v1/networks/<network>/repair` with a service name. It connects only a
  pair (service, network) that the design table lists as expected and that is currently missing,
  resolved from an allow-list built into `infra-status` (never from request input). Disconnect is
  never offered.
- `haproxy.cfg` gains one rule: `POST /networks/<id>/connect` only when `ALLOW_NETWORK_REPAIR=1`
  (default `0`, same pattern as `ALLOW_RESTARTS`).
- Panel: a "Repair" button only next to a `missing` member; owner + step-up; audit event
  `network.repaired`; rate limit like restarts.
- The services that may never be repaired this way match the restart deny-list: `cloudflared`,
  `socket-proxy`, `infra-status`, any `db*`, `waf-redis`, `waf-db`.

Residual risk: the body check lives in `infra-status`; a bug there would allow any connect. Keep
the allow-list a constant in code with a test that it equals the design table.

### C. Free-form connect of any container to any network (rejected)

Collapses the segmentation described in section 2 and bypasses D1 and D11. Not recommended under
any switch.

## 4. Implementation outline (if A is approved)

| Part | Files | Gates |
|---|---|---|
| Model and migration for `network_requests` (draft, approved, applied, cancelled; frozen bundle and hash) | `panels/infra_admin/models.py`, `panels/infra_admin/migrations/` | panel migrations test |
| Validation rules and bundle renderer | `panels/infra_admin/onboarding.py` (reuse), new `network_requests.py` | unit tests for every refused pair in section 3A |
| Views and templates: propose, approve (owner + step-up), download zip, mark applied | `panels/infra_admin/views*.py`, `templates/infra/networks*.html`, `panels/i18n/{pl,en}.json` | RBAC test (every route has `require`), CSRF, i18n coverage |
| Docs | `INFRA_V2.md` page table, `.docs/instructions.md` | - |
| Review | - | `infra-security-reviewer`, `aie compose audit`, `infra/test/run.sh all` |

B adds: `panels/infra_status` repair endpoint and allow-list, `infra/socket-proxy/haproxy.cfg` rule,
`ALLOW_NETWORK_REPAIR` in `infra/compose.yml` (default `0`), tests in `panels/infra_status/tests` and
`infra/test/run.sh` (repair allowed for an expected pair, refused for every other pair and when the
switch is off).

## 5. Out of scope

- Creating or deleting networks, changing subnets or `internal`: stays in Compose and the runbook.
- The lab-only drift on `edge` (`cloudflared` absent in lab mode, `test-client` from the test
  overlay) is expected in v2test and not a reason for this feature.

## 6. Owner decisions needed

1. Option A (bundle, no Docker write): yes or no.
2. Option B (live repair of expected members only, `ALLOW_NETWORK_REPAIR=0` by default): yes or no.
   If yes, this extends D1/D2 and needs a new D-number in `INFRA_V2.md` section 11.
3. Confirm that option C stays rejected.
