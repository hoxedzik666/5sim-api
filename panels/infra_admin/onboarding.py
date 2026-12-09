"""App onboarding requests: validation, subnet allocation and the reviewed bundle (pure functions
plus the database helpers used by the views).

D1 keeps socket-proxy read-only plus restart, so the panel cannot create containers, and it must not
try. It produces files for the owner instead:

- `infra/apps/<id>.override.yml` - Compose override following `infra/compose.yml`: hardening block
  (anchors do not cross files, so it is restated), `app-<id>-public` / `admin-<id>` / `data-<id>`
  (+ `egress-<id>`) internal networks with fixed subnets and bridge names, labels `platform.plane` /
  `platform.app`, CPU/memory/pids limits, healthcheck, depends_on, and no published ports;
- `waf/apps/<id>.app.json` - the apps.json entry (mode `monitor`, same validation as the gateway);
- `infra/gateway/upstreams.<id>.conf` - the nginx upstream block for the public gateway;
- `CHECKLIST.md` - the docker-service-onboarding workflow (steps, owner gates, verification);
- `MANIFEST.txt` - SHA-256 of each file.

Every value placed in a generated file comes from a strict server-side pattern (no free text), and
strings are emitted as JSON strings, which YAML reads as double-quoted scalars.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa

from panels.common.extensions import db
from panels.infra_admin.design import NETWORKS, RESTART_ALLOW, NetworkDesign
from panels.infra_admin.models import OnboardingRequest

# id: lowercase letters and digits, 2..8 characters (Linux bridge names are at most 15 characters:
# "br-<id>-pub"), no dashes so service, upstream, secret and volume names derive without escaping.
APP_ID_RE = re.compile(r"\A[a-z][a-z0-9]{1,7}\Z")
RESERVED_IDS = frozenset({
    "hub", "waf", "infra", "mgmt", "platform", "default", "edge", "status", "socket", "admin", "data", "app",
    "egress", "panel", "panels", "db", "redis", "web", "shop", "worker", "scheduler", "migrate", "cloudflared",
    "gateway", "proxy", "host", "none", "bridge", "internal",
})
# Image reference: [registry[:port]/]path[:tag][@sha256:<64 hex>], tag or digest required, no `latest`.
_COMPONENT = r"[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*"
_REGISTRY = r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*(?::\d{1,5})?/)"
IMAGE_RE = re.compile(
    rf"\A(?P<name>{_REGISTRY}?{_COMPONENT}(?:/{_COMPONENT}){{0,4}})"
    r"(?::(?P<tag>[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}))?"
    r"(?:@(?P<digest>sha256:[a-f0-9]{64}))?\Z"
)
HEALTH_PATH_RE = re.compile(r"\A/[A-Za-z0-9._~/-]{0,126}\Z")
HOST_RE = re.compile(r"\A([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?\Z")
_CPUS_RE = re.compile(r"\A\d(?:\.\d{1,2})?\Z")
MAX_HOSTS = 10
# public_paths: same limits as waf.apps (MAX_PATHS, MAX_PATH_LEN) and configdoc._paths.
MAX_PATHS = 100
MAX_PATH_LEN = 256
_BAD_PATH = re.compile(r"[\s\x00-\x1f\x7f]")
SLOT_MIN, SLOT_MAX = 1, 59
#: Slots taken by the platform itself: slot 1 = 172.30.20-23.0/24, the monitoring networks
#: (infra/compose.monitoring.yml: mon-*, D9). Never handed to an app.
RESERVED_SLOTS = frozenset({1})
WAF_LIMITS = {"rps": 20, "burst": 40, "conn": 30, "body_kb": 64}


@dataclass(frozen=True)
class Spec:
    """A validated onboarding request (form values after server-side checks)."""

    app_id: str
    image: str
    port: int
    health_path: str
    hosts: tuple[str, ...]
    public_paths: tuple[str, ...]
    needs_egress: bool
    needs_database: bool
    cpu_milli: int
    memory_mb: int
    pids: int

    @staticmethod
    def of(row: OnboardingRequest) -> Spec:
        return Spec(app_id=row.app_id, image=row.image, port=row.port, health_path=row.health_path,
                    hosts=tuple(row.hosts), public_paths=tuple(row.public_paths),
                    needs_egress=row.needs_egress, needs_database=row.needs_database,
                    cpu_milli=row.cpu_milli, memory_mb=row.memory_mb, pids=row.pids)


def _int_field(raw: str, lo: int, hi: int) -> int | None:
    raw = raw.strip()
    if not re.fullmatch(r"\d{1,6}", raw):
        return None
    value = int(raw)
    return value if lo <= value <= hi else None


def validate(form: Any) -> tuple[Spec | None, dict[str, str]]:
    """Check a submitted form; returns (spec, {}) or (None, {field: i18n key})."""
    errors: dict[str, str] = {}
    app_id = str(form.get("app_id", "")).strip()
    if not APP_ID_RE.match(app_id):
        errors["app_id"] = "onboard.error.app_id"
    elif app_id in RESERVED_IDS or app_id in RESTART_ALLOW:
        errors["app_id"] = "onboard.error.app_id_reserved"

    image = str(form.get("image", "")).strip()
    m = IMAGE_RE.match(image) if len(image) <= 255 else None
    if not m or not (m.group("tag") or m.group("digest")):
        errors["image"] = "onboard.error.image"
    elif m.group("tag") == "latest" and not m.group("digest"):
        errors["image"] = "onboard.error.image_latest"

    port = _int_field(str(form.get("port", "")), 1024, 65535)
    if port is None:
        errors["port"] = "onboard.error.port"

    health_path = str(form.get("health_path", "")).strip()
    if not HEALTH_PATH_RE.match(health_path) or "//" in health_path or "/../" in f"{health_path}/" or "/./" in f"{health_path}/":
        errors["health_path"] = "onboard.error.health_path"

    hosts_raw = [h.strip().lower().rstrip(".") for h in re.split(r"[\s,]+", str(form.get("hosts", ""))) if h.strip()]
    hosts = tuple(dict.fromkeys(hosts_raw))
    if not hosts or len(hosts) > MAX_HOSTS:
        errors["hosts"] = "onboard.error.hosts"
    elif any(len(h) > 253 or not HOST_RE.match(h) or h.endswith(".internal") for h in hosts):
        errors["hosts"] = "onboard.error.host"

    paths = tuple(dict.fromkeys(p for p in re.split(r"\s+", str(form.get("public_paths", ""))) if p))
    if not paths or len(paths) > MAX_PATHS or any(
            not p.startswith("/") or len(p) > MAX_PATH_LEN or ".." in p or _BAD_PATH.search(p) for p in paths):
        errors["public_paths"] = "onboard.error.public_paths"

    cpus = str(form.get("cpus", "")).strip()
    cpu_milli = round(float(cpus) * 1000) if _CPUS_RE.match(cpus) else None
    if cpu_milli is None or not 100 <= cpu_milli <= 4000:
        errors["cpus"] = "onboard.error.cpus"
    memory_mb = _int_field(str(form.get("memory_mb", "")), 64, 4096)
    if memory_mb is None:
        errors["memory_mb"] = "onboard.error.memory"
    pids = _int_field(str(form.get("pids", "")), 32, 1024)
    if pids is None:
        errors["pids"] = "onboard.error.pids"

    if errors:
        return None, errors
    assert port is not None and cpu_milli is not None and memory_mb is not None and pids is not None
    return Spec(app_id=app_id, image=image, port=port, health_path=health_path, hosts=hosts, public_paths=paths,
                needs_egress=form.get("needs_egress") == "1", needs_database=form.get("needs_database") == "1",
                cpu_milli=cpu_milli, memory_mb=memory_mb, pids=pids), {}


# ── subnets ─────────────────────────────────────────────────────────────────────────────────────
def slot_octet(slot: int) -> int:
    """Third octet of the first /24 of a slot: 20, 24, 28, ... (the hub uses 172.30.10-13)."""
    return 16 + 4 * slot


def app_networks(spec: Spec, slot: int) -> list[NetworkDesign]:
    """Networks one onboarded app adds (INFRA_V2 2.2: app-<n>-public, admin-<n>, data-<n>, egress-<n>)."""
    base, web = slot_octet(slot), f"{spec.app_id}-web"
    data_members = [web, f"{spec.app_id}-db"] if spec.needs_database else [web]
    nets = [
        NetworkDesign(f"app-{spec.app_id}-public", f"172.30.{base}.0/24", True, frozenset({"waf-gateway", web})),
        NetworkDesign(f"data-{spec.app_id}", f"172.30.{base + 1}.0/24", True, frozenset(data_members)),
    ]
    if spec.needs_egress:
        nets.append(NetworkDesign(f"egress-{spec.app_id}", f"172.30.{base + 2}.0/24", False, frozenset({web})))
    nets.append(NetworkDesign(f"admin-{spec.app_id}", f"172.30.{base + 3}.0/24", True, frozenset({"mgmt-gateway", web})))
    return nets


_BRIDGE_SUFFIX = {"app": "pub", "data": "dat", "egress": "egr", "admin": "adm"}


def bridge_name(net: str, app_id: str) -> str:
    return f"br-{app_id}-{_BRIDGE_SUFFIX[net.split('-', 1)[0]]}"


def live_requests() -> list[OnboardingRequest]:
    return list(db.session.scalars(sa.select(OnboardingRequest).where(OnboardingRequest.status != "cancelled")))


def conflicts(spec: Spec) -> dict[str, str]:
    """App id / hosts already used by a live request."""
    errors: dict[str, str] = {}
    for row in live_requests():
        if row.app_id == spec.app_id:
            errors["app_id"] = "onboard.error.app_id_taken"
        if set(row.hosts) & set(spec.hosts):
            errors["hosts"] = "onboard.error.host_taken"
    return errors


def free_slot() -> int | None:
    used = {row.subnet_slot for row in live_requests()}
    return next((s for s in range(SLOT_MIN, SLOT_MAX + 1) if s not in used and s not in RESERVED_SLOTS), None)


def expected_networks() -> list[NetworkDesign]:
    """The design table plus the networks of every applied onboarding request."""
    out = list(NETWORKS)
    applied = db.session.scalars(sa.select(OnboardingRequest).where(OnboardingRequest.status == "applied")
                                 .order_by(OnboardingRequest.id))
    for row in applied:
        out.extend(app_networks(Spec.of(row), row.subnet_slot))
    return out


# ── bundle ──────────────────────────────────────────────────────────────────────────────────────
def _q(value: str) -> str:
    """A YAML double-quoted scalar (JSON string syntax is valid YAML)."""
    return json.dumps(value)


def _cpus(milli: int) -> str:
    return f"{milli / 1000:.2f}"


def compose_override(spec: Spec, slot: int, ref: str) -> str:
    a = spec.app_id
    web, dbs = f"{a}-web", f"{a}-db"
    m = IMAGE_RE.match(spec.image)
    pinned = bool(m and m.group("digest"))
    nets = app_networks(spec, slot)
    lines = [
        f"# {ref}",
        "# PROPOSED until the owner applies it. The infra admin never applies anything (D1: no Docker",
        "# create rights). Review, then from the repository root:",
        f"#   docker compose -f infra/compose.yml -f infra/apps/{a}.override.yml config   # must succeed",
        f"#   docker compose -f infra/compose.yml -f infra/apps/{a}.override.yml up -d {web}",
        "# Relative paths resolve from infra/ (the directory of the first -f file).",
        "",
        "# Same values as x-hardening in infra/compose.yml (YAML anchors do not cross files).",
        f"x-{a}-hardening: &{a}-hardening",
        "  restart: unless-stopped",
        "  cap_drop: [ALL]",
        "  security_opt: [\"no-new-privileges:true\"]",
        "  read_only: true",
        "  tmpfs:",
        "    - /tmp:size=64m,mode=1777",
        "  logging:",
        "    driver: json-file",
        "    options:",
        "      max-size: \"10m\"",
        "      max-file: \"5\"",
        "",
        "services:",
        f"  {web}:",
        f"    <<: *{a}-hardening",
        f"    image: {_q(spec.image)}",
        "    pull_policy: missing             # pinned by digest: pulled once, never replaced silently"
        if pinned else
        "    pull_policy: never               # tag only: load or build the image locally; a mutable tag is never pulled",
        "    user: \"10001:10001\"              # non-root; confirm the uid the image expects",
        "    # No `ports:` on purpose: public traffic enters only through waf-gateway (app-" + a + "-public),",
        "    # the admin UI only through mgmt-gateway (admin-" + a + ").",
        "    networks:",
    ]
    lines += [f"      {n.name}: {{}}" for n in nets]
    lines += [
        "    healthcheck:",
        "      # The image must contain wget; otherwise replace the command with the image's own probe.",
        f"      test: [\"CMD\", \"wget\", \"-q\", \"-O\", \"/dev/null\", {_q(f'http://127.0.0.1:{spec.port}{spec.health_path}')}]",
        "      interval: 30s",
        "      timeout: 5s",
        "      retries: 3",
        "      start_period: 20s",
        "    deploy:",
        "      resources:",
        "        limits:",
        f"          cpus: \"{_cpus(spec.cpu_milli)}\"",
        f"          memory: {spec.memory_mb}m",
        f"          pids: {spec.pids}",
        "    labels:",
        "      platform.plane: application",
        f"      platform.app: {a}",
    ]
    if spec.needs_database:
        lines += [
            "    depends_on:",
            f"      {dbs}:",
            "        condition: service_healthy",
            "",
            f"  {dbs}:",
            f"    <<: *{a}-hardening",
            "    image: postgres:16-alpine",
            "    user: \"70:70\"",
            "    environment:",
            f"      POSTGRES_DB: {a}",
            f"      POSTGRES_USER: {a}",
            f"      POSTGRES_PASSWORD_FILE: /run/secrets/{a}_db_password",
            f"    secrets: [{a}_db_password]",
            "    tmpfs:",
            "      - /tmp:size=64m,mode=1777",
            "      - /var/run/postgresql:size=1m,mode=1777",
            "    volumes:",
            f"      - {a}_db_data:/var/lib/postgresql/data",
            f"    networks: [data-{a}]",
            "    healthcheck:",
            "      test: [\"CMD-SHELL\", \"pg_isready -U \\\"$$POSTGRES_USER\\\" -d \\\"$$POSTGRES_DB\\\"\"]",
            "      interval: 10s",
            "      timeout: 5s",
            "      retries: 10",
            "    deploy:",
            "      resources:",
            "        limits:",
            "          cpus: \"0.50\"",
            "          memory: 512m",
            "          pids: 256",
            "    labels:",
            "      platform.plane: data",
            f"      platform.app: {a}",
        ]
    lines += [
        "",
        "  # Existing services: only the additions (Compose merges them into infra/compose.yml).",
        "  waf-gateway:",
        "    networks:",
        f"      app-{a}-public: {{}}",
        "    depends_on:",
        f"      {web}:                     # nginx resolves upstream names at start",
        "        condition: service_healthy",
        "  mgmt-gateway:",
        "    networks:",
        f"      admin-{a}: {{}}",
        "",
        "networks:",
    ]
    for n in nets:
        lines += [
            f"  {n.name}:",
            f"    internal: {'true' if n.internal else 'false'}"
            + ("" if n.internal else "                    # outbound calls of the app only"),
            "    driver_opts:",
            f"      com.docker.network.bridge.name: {bridge_name(n.name, a)}",
            "    ipam:",
            "      config:",
            f"        - subnet: {n.subnet}",
        ]
    if spec.needs_database:
        lines += [
            "",
            "volumes:",
            f"  {a}_db_data:                    # BACK UP (add to the backup sources and platform-status BACKUP_SOURCES)",
            "",
            "secrets:",
            f"  {a}_db_password:               # created by the owner: one value, no trailing newline, never by an agent",
            f"    file: ./secrets/{a}_db_password",
        ]
    return "\n".join(lines) + "\n"


def apps_entry(spec: Spec) -> dict[str, Any]:
    return {
        "id": spec.app_id,
        "hosts": list(spec.hosts),
        "upstream": f"{spec.app_id}_web",
        "mode": "monitor",
        "public_paths": list(spec.public_paths),
        "deny_paths": ["/admin"],
        "never_deceive": [],
        "deception_profile": "soft-200",
        "ratelimit_profile": "cheap-429",
        "llm": False,
        "fake_passwd": False,
        "limits": dict(WAF_LIMITS),
        "allowlist": [],
    }


def upstream_block(spec: Spec, ref: str) -> str:
    a = spec.app_id
    return (
        f"# {ref}\n"
        f"# Append to infra/gateway/upstreams.conf. app \"{a}\" on app-{a}-public.\n"
        f"upstream {a}_web {{\n"
        f"    server {a}-web:{spec.port};\n"
        "    keepalive 16;                # INFRA_V2 6.8 keepalive pool\n"
        "}\n"
    )


def checklist(spec: Spec, slot: int, ref: str) -> str:
    a = spec.app_id
    base = slot_octet(slot)
    egress = (f"- [ ] `egress-{a}` is NOT internal: confirm the app really calls out and add the nftables "
              "egress rule for its bridge (`br-" + a + "-egr`).\n") if spec.needs_egress else ""
    database = (
        f"- [ ] Owner creates `infra/secrets/{a}_db_password` (one value, no trailing newline, mode 0444 in the "
        "0700 directory). Agents never create secrets.\n"
        f"- [ ] Add `{a}` to `BACKUP_SOURCES` in `/etc/platform/platform-status.env` and to the backup job; the "
        f"`{a}_db_data` volume holds data.\n"
    ) if spec.needs_database else ""
    paths = ", ".join(f"`{p}`" for p in spec.public_paths)
    egress_net = f"`egress-{a}` 172.30.{base + 2}.0/24 (not internal), " if spec.needs_egress else ""
    return f"""# Onboarding checklist: app `{a}`

{ref}

Workflow: `docker-service-onboarding` (.claude/skills/docker-service-onboarding/SKILL.md). The infra
admin only prepared these files; every step below is done by the owner (or the named agent role)
outside the panel. Mark the request **applied** in the panel only after the deploy succeeded.

## Placement (infrastructure-architect)
- Service `{a}-web` on plane `application`, app label `{a}`.
- Networks: `app-{a}-public` 172.30.{base}.0/24 (waf-gateway + {a}-web), `data-{a}` 172.30.{base + 1}.0/24,
  {egress_net}`admin-{a}` 172.30.{base + 3}.0/24 (mgmt-gateway + {a}-web).
- No published ports; no Docker socket; no host networking; no privileged mode.

## Steps
1. **infrastructure-architect**: confirm tier, networks, volumes and the data the app handles; add the
   networks to the table in `infra/README.md` and to INFRA_V2 2.2.
2. **docker-engineer**: check the image (pinned, non-root, healthcheck path `{spec.health_path}` on port
   {spec.port}, works with `read_only: true` and `/tmp` on tmpfs); copy `infra/apps/{a}.override.yml`.
3. **network-architect**: check membership against the reachability table (the public gateway and the
   admin UI never share a network; app-{a} cannot reach other apps, status or socket).
4. **docker-security-engineer**: run `python3 ai-engineering/bin/aie compose audit infra/compose.yml`
   with the override (`--fail-on high`) and review privileges, capabilities and secrets.
5. **observability-engineer**: logs are rotated (json-file 10m x 5) and the healthcheck reflects readiness.
6. **WAF**: add the entry from `waf/apps/{a}.app.json` in the WAF panel (Apps) or to `waf/apps/apps.json`
   and import it; it starts in mode `monitor`. `public_paths` is the gateway's allow-list
   ({paths}); every other path gets the 404 decoy in every mode. **Never clear it: an empty
   list leaves every path public** (the WAF panel treats clearing it as weakening: owner + step-up).
   Review it, `deny_paths` (default `/admin`) and `never_deceive` before any mode change (owner +
   step-up). Publish (owner + step-up).
7. **Gateway**: append `infra/gateway/upstreams.{a}.conf` to `infra/gateway/upstreams.conf`.
8. **Admin UI** (only if the app has one): map `{a}-admin.internal` to `{a}-web` in `infra/mgmt/nginx.conf`.
9. **Cloudflare**: add the public hostnames ({", ".join(spec.hosts)}) to the tunnel ingress (infra/CLOUDFLARE.md).
{egress}{database}
## Owner gates (stop and ask the owner)
- [ ] New base image or registry: `{spec.image}` - approved by the owner.
- [ ] Any Docker socket mount, privileged mode, host networking or public port: none in this bundle; keep it so.

## Verification
- [ ] `aie dockerfile audit` (if a Dockerfile is added) and `aie compose audit --fail-on high` pass.
- [ ] `docker compose -f infra/compose.yml -f infra/apps/{a}.override.yml config` succeeds and keeps
      `mgmt-gateway` on `mgmt-ingress`, `mgmt`, `admin-hub` and `waf-gateway` on its existing networks.
- [ ] `{a}-web` reaches `healthy`; the Networks page of the infra admin shows no drift for `{a}`.
- [ ] Local start with healthy status, or marked not run.
"""


def render_bundle(spec: Spec, slot: int, request_id: int, approved_by: str, approved_at: str) -> dict[str, str]:
    """{path: content} of the reviewed bundle (deterministic for the same inputs)."""
    ref = f"Onboarding request #{request_id} for app \"{spec.app_id}\", approved by {approved_by} at {approved_at}."
    a = spec.app_id
    files = {
        f"infra/apps/{a}.override.yml": compose_override(spec, slot, ref),
        f"waf/apps/{a}.app.json": json.dumps(apps_entry(spec), indent=2, sort_keys=False) + "\n",
        f"infra/gateway/upstreams.{a}.conf": upstream_block(spec, ref),
        "CHECKLIST.md": checklist(spec, slot, ref),
    }
    manifest = "".join(f"{hashlib.sha256(body.encode()).hexdigest()}  {path}\n" for path, body in sorted(files.items()))
    files["MANIFEST.txt"] = manifest
    return files


def bundle_digest(files: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def bundle_zip(files: dict[str, str], top: str) -> bytes:
    """Deterministic zip (fixed timestamps, sorted names, files 0644)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(files):
            info = zipfile.ZipInfo(f"{top}/{path}", date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, files[path])
    return buf.getvalue()


def transition(row_id: int, from_status: tuple[str, ...], values: dict[str, Any]) -> bool:
    """Compare-and-set status change; False when the row is no longer in `from_status`. Caller commits."""
    result = db.session.execute(
        sa.update(OnboardingRequest)
        .where(OnboardingRequest.id == row_id, OnboardingRequest.status.in_(from_status))
        .values(**values)
    )
    return getattr(result, "rowcount", 0) == 1


def view(row: OnboardingRequest) -> dict[str, Any]:
    """Audit before/after of a request (no bundle text)."""
    return {"app_id": row.app_id, "image": row.image, "port": row.port, "health_path": row.health_path,
            "hosts": list(row.hosts), "public_paths": list(row.public_paths),
            "needs_egress": row.needs_egress, "needs_database": row.needs_database,
            "cpus": _cpus(row.cpu_milli), "memory_mb": row.memory_mb, "pids": row.pids,
            "subnet_slot": row.subnet_slot, "status": row.status}
