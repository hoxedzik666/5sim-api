"""The designed topology the panel compares the running stack with (pure, no I/O).

`NETWORKS` mirrors the network table of `infra/README.md` ("Services, networks and reachability"),
which is INFRA_V2 section 2.2 after owner decisions D4/D6/D7 (egress-cf and grafana removed,
waf-publisher and panels-migrate on waf-control, mgmt-ingress added) and is what `infra/compose.yml`
declares. Keep the three in step: a change to the topology is made in the design first.

Applied onboarding requests add their own networks (`onboarding.expected_networks`), so a new app
that the owner deployed from a reviewed bundle is not reported as drift.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

#: Default Compose project; the panel uses `PanelConfig.compose_project` (env COMPOSE_PROJECT, the
#: same value infra-status filters by), so a stack started under another name (v2test) still matches.
COMPOSE_PROJECT = "platform"


@dataclass(frozen=True)
class NetworkDesign:
    name: str
    subnet: str
    internal: bool
    members: frozenset[str]


def _net(name: str, subnet: str, internal: bool, members: Iterable[str]) -> NetworkDesign:
    return NetworkDesign(name, subnet, internal, frozenset(members))


NETWORKS: tuple[NetworkDesign, ...] = (
    _net("edge", "172.30.0.0/24", False, ["cloudflared", "waf-gateway"]),
    _net("app-hub-public", "172.30.10.0/24", True, ["waf-gateway", "shop"]),
    _net("admin-hub", "172.30.13.0/24", True, ["mgmt-gateway", "web"]),
    _net("data-hub", "172.30.11.0/24", True,
         ["migrate", "web", "worker", "worker-telegram", "scheduler", "db", "redis"]),
    _net("data-hub-shop", "172.30.14.0/24", True, ["shop", "db", "redis"]),
    _net("egress-hub", "172.30.12.0/24", False, ["web", "worker", "worker-telegram"]),
    _net("waf-gw", "172.30.8.0/24", True, ["waf-gateway", "waf-redis"]),
    _net("waf-mgmt", "172.30.9.0/24", True, ["mgmt-gateway", "waf-redis"]),   # ADR-018
    _net("waf-control", "172.30.2.0/24", True,
         ["waf-redis", "waf-db", "panels-migrate", "event-sink", "waf-publisher", "waf-panel", "infra-admin"]),
    _net("mgmt-ingress", "172.30.7.0/24", False, ["mgmt-gateway"]),
    _net("mgmt", "172.30.3.0/24", True, ["mgmt-gateway", "waf-panel", "infra-admin"]),
    _net("status", "172.30.5.0/24", True, ["infra-admin", "infra-status"]),
    _net("socket", "172.30.4.0/24", True, ["infra-status", "socket-proxy"]),
)

#: One-shot jobs: Docker lists only running containers as network members, so these are normally
#: absent after they completed. Their absence is shown, but it is not drift.
ONE_SHOT = frozenset({"migrate", "panels-migrate"})

#: Restart allow-list of infra-status (contract section 6, a code constant there; the environment may
#: only narrow it, in which case infra-status answers 403 and the panel shows that). The panel offers
#: the Restart button only for these; infra-status remains the enforcing side.
RESTART_ALLOW = frozenset({
    "waf-gateway", "shop", "web", "worker", "worker-telegram", "scheduler", "waf-panel", "event-sink",
    "waf-publisher",
})

#: Planes in display order (compose label `platform.plane`), i18n key suffixes.
PLANES = ("public", "application", "data", "waf-control", "management")


def short_name(docker_name: str | None, project: str = COMPOSE_PROJECT) -> str | None:
    """`platform_edge` -> `edge` (Compose prefixes network names with the project name)."""
    if not docker_name:
        return docker_name
    prefix = f"{project}_"
    return docker_name[len(prefix):] if docker_name.startswith(prefix) else docker_name


@dataclass
class NetworkView:
    name: str
    subnet: str | None
    internal: bool | None
    members: list[str]
    expected: NetworkDesign | None
    present: bool = True
    missing: list[str] = field(default_factory=list)
    one_shot_absent: list[str] = field(default_factory=list)
    unexpected: list[str] = field(default_factory=list)
    internal_mismatch: bool = False
    subnet_mismatch: bool = False

    @property
    def drift(self) -> bool:
        return (not self.present or self.expected is None or bool(self.missing) or bool(self.unexpected)
                or self.internal_mismatch or self.subnet_mismatch)


def drift(actual: Iterable[dict[str, Any]], expected: Iterable[NetworkDesign] = NETWORKS,
          project: str = COMPOSE_PROJECT) -> list[NetworkView]:
    """Compare infra-status `/v1/networks` rows (already normalised) with the design.

    Every designed network appears once (missing ones with present=False), followed by networks the
    design does not know (expected=None). Members are service names.
    """
    design = {n.name: n for n in expected}
    seen: dict[str, NetworkView] = {}
    extra: list[NetworkView] = []
    for row in actual:
        name = short_name(row.get("name"), project) or "?"
        members = sorted({m for m in row.get("members") or [] if isinstance(m, str)})
        view = NetworkView(name=name, subnet=row.get("subnet"), internal=row.get("internal"), members=members,
                           expected=design.get(name))
        exp = view.expected
        if exp is None:
            extra.append(view)
            continue
        absent = exp.members - set(members)
        view.missing = sorted(absent - ONE_SHOT)
        view.one_shot_absent = sorted(absent & ONE_SHOT)
        view.unexpected = sorted(set(members) - exp.members)
        view.internal_mismatch = view.internal is not exp.internal
        view.subnet_mismatch = view.subnet is not None and view.subnet != exp.subnet
        seen[name] = view
    out: list[NetworkView] = []
    for name, exp in design.items():
        if name in seen:
            out.append(seen[name])
        else:
            out.append(NetworkView(name=name, subnet=None, internal=None, members=[], expected=exp, present=False,
                                   missing=sorted(exp.members - ONE_SHOT),
                                   one_shot_absent=sorted(exp.members & ONE_SHOT)))
    out.extend(sorted(extra, key=lambda v: v.name))
    return out
