"""Reduce Docker API data to the infra-status response shapes (contract section 6).

Everything here is an allow-list: only the fields named below are read from Docker objects and the
full objects are dropped inside the function that fetched them. Env, Cmd, Mounts, Config,
HostConfig and NetworkSettings are never copied anywhere.
"""

from __future__ import annotations

import ipaddress
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from .docker_api import DOCKER_ID_RE, DockerClient, DockerError

PROJECT_LABEL = "com.docker.compose.project"
SERVICE_LABEL = "com.docker.compose.service"
PLANE_LABEL = "platform.plane"
APP_LABEL = "platform.app"
# The only labels whose values are ever read into a response (contract section 6).
READ_LABELS = (PLANE_LABEL, APP_LABEL, SERVICE_LABEL)

# Small pool: the container has a 64-pid / 128 MiB budget and stats calls take ~1-2 s each.
MAX_WORKERS = 4
MAX_ITEMS = 500
_STR_CAP = 256
_STARTED_AT_RE = re.compile(r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|[+-]\d{2}:\d{2})\Z")
_NEVER_STARTED = "0001-01-01T00:00:00Z"
_STATES = frozenset({"created", "running", "paused", "restarting", "removing", "exited", "dead"})
_HEALTH = frozenset({"starting", "healthy", "unhealthy", "none"})
_UNLIMITED = 2**62


@dataclass(frozen=True)
class ContainerRef:
    id: str
    name: str | None
    service: str | None
    plane: str | None
    app: str | None
    state: str | None
    image: str | None


def _short_str(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    cleaned = "".join(ch for ch in value if ch.isprintable())
    return cleaned[:_STR_CAP] or None


def _non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _pick_labels(raw: Any) -> dict[str, str | None]:
    labels = raw if isinstance(raw, dict) else {}
    return {key: _short_str(labels.get(key)) for key in READ_LABELS}


def _belongs_to_project(raw_labels: Any, project: str) -> bool:
    return isinstance(raw_labels, dict) and raw_labels.get(PROJECT_LABEL) == project


def _container_ref(summary: Any, project: str) -> ContainerRef | None:
    """Keep only what is needed from one /containers/json entry; None if it is not ours."""
    if not isinstance(summary, dict):
        return None
    cid = summary.get("Id")
    if not isinstance(cid, str) or not DOCKER_ID_RE.match(cid):
        return None
    raw_labels = summary.get("Labels")
    # Defence in depth: the label filter is applied by Docker, but re-check it here.
    if not _belongs_to_project(raw_labels, project):
        return None
    labels = _pick_labels(raw_labels)
    names = summary.get("Names")
    name = _short_str(names[0]) if isinstance(names, list) and names else None
    if name is not None:
        name = name.lstrip("/") or None
    state = summary.get("State")
    return ContainerRef(
        id=cid,
        name=name,
        service=labels[SERVICE_LABEL],
        plane=labels[PLANE_LABEL],
        app=labels[APP_LABEL],
        state=state if isinstance(state, str) and state in _STATES else None,
        image=_short_str(summary.get("Image")),
    )


def project_containers(client: DockerClient, project: str, service: str | None = None) -> list[ContainerRef]:
    labels = [f"{PROJECT_LABEL}={project}"]
    if service is not None:
        labels.append(f"{SERVICE_LABEL}={service}")
    refs: list[ContainerRef] = []
    for summary in client.list_containers(labels)[:MAX_ITEMS]:
        ref = _container_ref(summary, project)
        if ref is None:
            continue
        if service is not None and ref.service != service:
            continue
        refs.append(ref)
    refs.sort(key=lambda r: (r.service or "", r.name or "", r.id))
    return refs


def _runtime_details(client: DockerClient, container_id: str) -> dict[str, Any]:
    """Read RestartCount, State.Health.Status and State.StartedAt; drop the rest immediately."""
    inspect = client.inspect_container(container_id)
    state = inspect.get("State")
    restart_count = _non_negative_int(inspect.get("RestartCount"))
    del inspect  # the full object (Env, Cmd, Mounts, Config, HostConfig, ...) goes no further
    health: str | None = None
    started_at: str | None = None
    if isinstance(state, dict):
        health_obj = state.get("Health")
        if isinstance(health_obj, dict):
            status = health_obj.get("Status")
            if isinstance(status, str) and status in _HEALTH:
                health = status
        started = state.get("StartedAt")
        if isinstance(started, str) and started != _NEVER_STARTED and _STARTED_AT_RE.match(started):
            started_at = started
    return {"restart_count": restart_count, "health": health, "started_at": started_at}


def _parallel(func: Any, items: list[Any]) -> list[Any]:
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(items))) as pool:
        return list(pool.map(func, items))


def containers(client: DockerClient, project: str) -> list[dict[str, Any]]:
    refs = project_containers(client, project)
    details = _parallel(lambda ref: _runtime_details(client, ref.id), refs)
    return [
        {
            "service": ref.service,
            "name": ref.name,
            "plane": ref.plane,
            "app": ref.app,
            "state": ref.state,
            "health": det["health"],
            "image": ref.image,
            "restart_count": det["restart_count"],
            "started_at": det["started_at"],
        }
        for ref, det in zip(refs, details, strict=True)
    ]


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value


def cpu_percent(stats: dict[str, Any]) -> float | None:
    """Same formula as `docker stats` on Linux."""
    cpu = stats.get("cpu_stats")
    pre = stats.get("precpu_stats")
    if not isinstance(cpu, dict) or not isinstance(pre, dict):
        return None
    cpu_usage = _dict(cpu.get("cpu_usage"))
    pre_usage = _dict(pre.get("cpu_usage"))
    total = _number(cpu_usage.get("total_usage"))
    pre_total = _number(pre_usage.get("total_usage"))
    system = _number(cpu.get("system_cpu_usage"))
    pre_system = _number(pre.get("system_cpu_usage"))
    if total is None or system is None:
        return None
    cpu_delta = total - (pre_total or 0)
    system_delta = system - (pre_system or 0)
    online = _non_negative_int(cpu.get("online_cpus"))
    if not online:
        percpu = cpu_usage.get("percpu_usage")
        online = len(percpu) if isinstance(percpu, list) and percpu else 1
    if system_delta <= 0 or cpu_delta <= 0:
        return 0.0
    return round(cpu_delta / system_delta * online * 100.0, 2)


def memory_bytes(stats: dict[str, Any]) -> int | None:
    """Usage minus page cache, like `docker stats` (cgroup v1 total_inactive_file, v2 inactive_file)."""
    mem = stats.get("memory_stats")
    if not isinstance(mem, dict):
        return None
    usage = _non_negative_int(mem.get("usage"))
    if usage is None:
        return None
    detail = _dict(mem.get("stats"))
    for key in ("total_inactive_file", "inactive_file", "cache"):
        value = _non_negative_int(detail.get(key))
        if value is not None:
            return usage - value if value < usage else usage
    return usage


def _limit(value: Any) -> int | None:
    number = _non_negative_int(value)
    if number is None or number == 0 or number >= _UNLIMITED:
        return None
    return number


def _stats_row(client: DockerClient, ref: ContainerRef) -> dict[str, Any]:
    row: dict[str, Any] = {
        "service": ref.service,
        "cpu_pct": None,
        "mem_bytes": None,
        "mem_limit": None,
        "pids": None,
        "pids_limit": None,
    }
    if ref.state != "running":
        return row
    stats = client.container_stats(ref.id)
    mem = _dict(stats.get("memory_stats"))
    pids = _dict(stats.get("pids_stats"))
    row.update(
        cpu_pct=cpu_percent(stats),
        mem_bytes=memory_bytes(stats),
        mem_limit=_limit(mem.get("limit")),
        pids=_non_negative_int(pids.get("current")),
        pids_limit=_limit(pids.get("limit")),
    )
    return row


def stats(client: DockerClient, project: str) -> list[dict[str, Any]]:
    refs = project_containers(client, project)
    return _parallel(lambda ref: _stats_row(client, ref), refs)


def _subnet(ipam: Any) -> str | None:
    if not isinstance(ipam, dict) or not isinstance(ipam.get("Config"), list):
        return None
    found: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in ipam["Config"]:
        if isinstance(item, dict) and isinstance(item.get("Subnet"), str):
            try:
                found.append(ipaddress.ip_network(item["Subnet"], strict=False))
            except ValueError:
                continue
    if not found:
        return None
    found.sort(key=lambda net: net.version)  # IPv4 first
    return str(found[0])


def _network_row(client: DockerClient, network_id: str, services: dict[str, str]) -> dict[str, Any]:
    inspect = client.inspect_network(network_id)
    name = _short_str(inspect.get("Name"))
    internal = inspect.get("Internal")
    subnet = _subnet(inspect.get("IPAM"))
    attached = inspect.get("Containers")
    member_ids = list(attached.keys()) if isinstance(attached, dict) else []
    del inspect, attached  # addresses, MACs and options are not returned
    members = sorted({services[cid] for cid in member_ids if cid in services})
    return {
        "name": name,
        "internal": internal if isinstance(internal, bool) else None,
        "subnet": subnet,
        "members": members,
    }


def networks(client: DockerClient, project: str) -> list[dict[str, Any]]:
    services = {ref.id: ref.service for ref in project_containers(client, project) if ref.service}
    ids: list[str] = []
    for summary in client.list_networks([f"{PROJECT_LABEL}={project}"])[:MAX_ITEMS]:
        if not isinstance(summary, dict):
            continue
        nid = summary.get("Id")
        if not isinstance(nid, str) or not DOCKER_ID_RE.match(nid):
            continue
        if not _belongs_to_project(summary.get("Labels"), project):
            continue
        ids.append(nid)
    rows = _parallel(lambda nid: _network_row(client, nid, services), ids)
    rows.sort(key=lambda row: row["name"] or "")
    return rows


class RestartLookupError(Exception):
    def __init__(self, outcome: str) -> None:
        super().__init__(outcome)
        self.outcome = outcome


def restart_service(client: DockerClient, project: str, service: str) -> None:
    """Restart the single container of `service` in `project`; raise RestartLookupError otherwise."""
    matches = project_containers(client, project, service=service)
    if not matches:
        raise RestartLookupError("unknown_service")
    if len(matches) > 1:
        raise RestartLookupError("ambiguous_service")
    client.restart_container(matches[0].id)


__all__ = [
    "DockerError",
    "RestartLookupError",
    "containers",
    "cpu_percent",
    "memory_bytes",
    "networks",
    "restart_service",
    "stats",
]
