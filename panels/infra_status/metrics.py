"""Prometheus text exposition for ``GET /metrics`` (INFRA_V2_CONTRACTS D9).

Built from the same data as ``/v1/containers``, ``/v1/stats`` and ``/v1/host`` - the same allow-list
reductions in :mod:`inventory` and :mod:`host_status` - so nothing reaches Prometheus that the JSON
API would not return. Labels come from a fixed set (``service``, ``plane``, ``app``, ``health``,
``file``, ``database``, ``name``, ``peer``); every value is reduced to ``[A-Za-z0-9._-]{1,64}`` and
the number of series per family is capped, so a hostile label or a runaway Compose project cannot
blow up the time-series database. No container names, ids, images, IPs or public keys are labels.

Replicas of one Compose service are aggregated into one series per service (sums; the health
family counts containers per health state).

Hand-written exposition format 0.0.4 on purpose: no new dependency in the panels image.
"""

from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from . import inventory
from .docker_api import DockerClient, DockerError
from .host_status import HOST_FILES, read_host_file

log = logging.getLogger("panels.infra_status")

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
HEALTH_STATES = ("healthy", "unhealthy", "starting", "none")
MAX_SERVICES = 200
MAX_HOST_SERIES = 100
_LABEL_MAX = 64
_LABEL_BAD = re.compile(r"[^A-Za-z0-9._-]")
_PEER_NAME_RE = re.compile(r"\A[A-Za-z0-9._-]{1,64}\Z")


def label_value(value: Any, default: str = "") -> str:
    """Reduce any value to a safe, short label value (empty string when absent)."""
    if not isinstance(value, str) or not value:
        return default
    cleaned = _LABEL_BAD.sub("_", value)[:_LABEL_MAX]
    return cleaned or default


def _escape(value: str) -> str:
    # Values are already restricted by label_value; escaping stays as defence in depth.
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _fmt_number(value: float | int) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    text = repr(float(value))
    return text[:-2] if text.endswith(".0") else text


@dataclass
class Family:
    name: str
    kind: str  # gauge | counter
    help: str
    samples: list[tuple[tuple[tuple[str, str], ...], float | int]] = field(default_factory=list)

    def add(self, value: float | int | None, **labels: str) -> None:
        if value is None:
            return
        self.samples.append((tuple(sorted(labels.items())), value))

    def render(self) -> list[str]:
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} {self.kind}"]
        for labels, value in self.samples:
            if labels:
                body = ",".join(f'{key}="{_escape(val)}"' for key, val in labels)
                lines.append(f"{self.name}{{{body}}} {_fmt_number(value)}")
            else:
                lines.append(f"{self.name} {_fmt_number(value)}")
        return lines


@dataclass
class _Service:
    plane: str
    app: str
    containers: int = 0
    running: int = 0
    health: dict[str, int] = field(default_factory=lambda: dict.fromkeys(HEALTH_STATES, 0))
    restarts: int | None = None
    cpu_pct: float | None = None
    mem_bytes: int | None = None
    mem_limit: int | None = None
    mem_limit_complete: bool = True
    pids: int | None = None
    pids_limit: int | None = None
    pids_limit_complete: bool = True


def _add(current: float | int | None, value: float | int | None) -> Any:
    if value is None:
        return current
    return value if current is None else current + value


def _collect_one(client: DockerClient, ref: inventory.ContainerRef) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Runtime details and stats of one container; None parts when Docker failed for it."""
    try:
        details = inventory._runtime_details(client, ref.id)
    except DockerError as exc:
        log.warning("docker_error route=metrics reason=%s", exc.reason)
        return None, None
    try:
        stats = inventory._stats_row(client, ref)
    except DockerError as exc:
        log.warning("docker_error route=metrics reason=%s", exc.reason)
        stats = None
    return details, stats


def _parallel(func: Any, items: list[Any]) -> list[Any]:
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=min(inventory.MAX_WORKERS, len(items))) as pool:
        return list(pool.map(func, items))


def _services(client: DockerClient, project: str) -> tuple[dict[str, _Service], int]:
    refs = inventory.project_containers(client, project)
    results = _parallel(lambda ref: _collect_one(client, ref), refs)
    services: dict[str, _Service] = {}
    errors = 0
    for ref, (details, stats) in zip(refs, results, strict=True):
        name = label_value(ref.service, "unknown")
        svc = services.get(name)
        if svc is None:
            if len(services) >= MAX_SERVICES:
                errors += 1
                continue
            svc = services[name] = _Service(plane=label_value(ref.plane), app=label_value(ref.app))
        svc.containers += 1
        if ref.state == "running":
            svc.running += 1
        if details is None:
            errors += 1
        else:
            health = details.get("health")
            svc.health[health if health in HEALTH_STATES else "none"] += 1
            svc.restarts = _add(svc.restarts, details.get("restart_count"))
        if stats is None:
            if details is not None:
                errors += 1
            continue
        if ref.state != "running":
            continue
        svc.cpu_pct = _add(svc.cpu_pct, stats.get("cpu_pct"))
        svc.mem_bytes = _add(svc.mem_bytes, stats.get("mem_bytes"))
        svc.pids = _add(svc.pids, stats.get("pids"))
        if stats.get("mem_limit") is None:
            svc.mem_limit_complete = False
        svc.mem_limit = _add(svc.mem_limit, stats.get("mem_limit"))
        if stats.get("pids_limit") is None:
            svc.pids_limit_complete = False
        svc.pids_limit = _add(svc.pids_limit, stats.get("pids_limit"))
    return services, errors


def _container_families(services: dict[str, _Service]) -> list[Family]:
    total = Family("platform_service_containers", "gauge", "Containers of the Compose service (any state).")
    running = Family("platform_service_containers_running", "gauge", "Running containers of the Compose service.")
    health = Family(
        "platform_service_containers_health", "gauge",
        "Containers of the service per Docker health state (none = no healthcheck).",
    )
    restarts = Family(
        "platform_container_restarts_total", "counter",
        "Docker RestartCount summed over the service's containers (resets when a container is recreated).",
    )
    cpu = Family("platform_container_cpu_percent", "gauge", "CPU use in percent of one core, summed over the service's containers.")
    mem = Family("platform_container_memory_bytes", "gauge", "Memory use without page cache, summed over the service's containers.")
    mem_limit = Family("platform_container_memory_limit_bytes", "gauge", "Memory limit summed over the service's running containers.")
    pids = Family("platform_container_pids", "gauge", "Processes/threads summed over the service's containers.")
    pids_limit = Family("platform_container_pids_limit", "gauge", "pids limit summed over the service's running containers.")
    for name in sorted(services):
        svc = services[name]
        labels = {"service": name, "plane": svc.plane, "app": svc.app}
        total.add(svc.containers, **labels)
        running.add(svc.running, **labels)
        for state in HEALTH_STATES:
            health.add(svc.health[state], health=state, **labels)
        restarts.add(svc.restarts, **labels)
        cpu.add(svc.cpu_pct, **labels)
        mem.add(svc.mem_bytes, **labels)
        mem_limit.add(svc.mem_limit if svc.mem_limit_complete else None, **labels)
        pids.add(svc.pids, **labels)
        pids_limit.add(svc.pids_limit if svc.pids_limit_complete else None, **labels)
    return [total, running, health, restarts, cpu, mem, mem_limit, pids, pids_limit]


def _unique(label: str, seen: set[str]) -> str:
    candidate, n = label, 2
    while candidate in seen:
        candidate = f"{label[: _LABEL_MAX - 4]}-{n}"
        n += 1
    seen.add(candidate)
    return candidate


def _peer_label(peer: dict[str, Any], index: int) -> str:
    name = peer.get("name")
    if isinstance(name, str) and _PEER_NAME_RE.match(name):
        return name
    # Unnamed peer (not in wg-peers.map): a short, non-secret prefix of its PUBLIC key.
    key = peer.get("public_key")
    if isinstance(key, str) and key:
        return "pk-" + label_value(key[:8].replace("+", "-").replace("/", "_"), str(index))
    return f"peer-{index}"


def _host_families(directory: str) -> list[Family]:
    file_ok = Family("platform_host_status_file_ok", "gauge", "1 when the host status file exists and has a valid shape.")
    generated = Family("platform_host_status_generated_time_seconds", "gauge", "generated_at of the host status file (epoch).")
    backup_last = Family("platform_backup_last_time_seconds", "gauge", "mtime of the newest backup file per database (epoch).")
    backup_size = Family("platform_backup_last_size_bytes", "gauge", "Size of the newest backup file per database.")
    backup_files = Family("platform_backup_files", "gauge", "Backup files listed per database.")
    restore = Family("platform_backup_restore_test_time_seconds", "gauge", "Time of the last successful restore test (epoch).")
    cert = Family("platform_cert_not_after_time_seconds", "gauge", "Certificate notAfter / CRL nextUpdate (epoch).")
    peers = Family("platform_wireguard_peers", "gauge", "WireGuard peers configured on wg0.")
    handshake = Family(
        "platform_wireguard_peer_latest_handshake_time_seconds", "gauge", "Latest handshake per peer (epoch, 0 = never).",
    )
    rx = Family("platform_wireguard_peer_receive_bytes_total", "counter", "Bytes received from the peer.")
    tx = Family("platform_wireguard_peer_transmit_bytes_total", "counter", "Bytes sent to the peer.")

    docs = {kind: read_host_file(directory, kind) for kind in HOST_FILES}
    for kind in HOST_FILES:
        doc = docs[kind]
        file_ok.add(1 if doc is not None else 0, file=kind)
        if doc is not None:
            generated.add(doc.get("generated_at"), file=kind)

    backups = docs["backups"]
    if backups is not None:
        newest: dict[str, tuple[int, int | None]] = {}
        counts: dict[str, int] = {}
        for item in backups["backups"]:
            db = label_value(item.get("database"))
            mtime = item.get("mtime")
            if not db or mtime is None:
                continue
            if db not in counts and len(counts) >= MAX_HOST_SERIES:
                continue
            counts[db] = counts.get(db, 0) + 1
            if db not in newest or mtime > newest[db][0]:
                newest[db] = (mtime, item.get("size"))
        for db in sorted(newest):
            backup_last.add(newest[db][0], database=db)
            backup_size.add(newest[db][1], database=db)
            backup_files.add(counts[db], database=db)
        restore.add(backups.get("last_restore_test"))

    certs = docs["certs"]
    if certs is not None:
        seen: set[str] = set()
        for item in certs["certs"][:MAX_HOST_SERIES]:
            name = label_value(item.get("name"))
            if name and item.get("not_after") is not None:
                cert.add(item["not_after"], name=_unique(name, seen))

    wg = docs["wireguard"]
    if wg is not None:
        peer_list = wg["peers"]
        peers.add(len(peer_list))
        seen_peers: set[str] = set()
        for index, peer in enumerate(peer_list[:MAX_HOST_SERIES]):
            label = _unique(_peer_label(peer, index), seen_peers)
            handshake.add(peer.get("latest_handshake"), peer=label)
            rx.add(peer.get("rx"), peer=label)
            tx.add(peer.get("tx"), peer=label)
    return [file_ok, generated, backup_last, backup_size, backup_files, restore, cert, peers, handshake, rx, tx]


def render(client: DockerClient, project: str, host_status_dir: str) -> str:
    started = time.monotonic()
    docker_up = Family("platform_docker_up", "gauge", "1 when the Docker API (socket-proxy) answered during this scrape.")
    errors = Family("platform_infra_status_container_errors", "gauge", "Containers skipped in this scrape (Docker error or cap).")
    families: list[Family] = [docker_up, errors]
    try:
        services, failed = _services(client, project)
    except DockerError as exc:
        log.warning("docker_error route=metrics reason=%s", exc.reason)
        docker_up.add(0)
        errors.add(0)
    else:
        docker_up.add(1)
        errors.add(failed)
        families.extend(_container_families(services))
    families.extend(_host_families(host_status_dir))
    duration = Family("platform_infra_status_scrape_duration_seconds", "gauge", "Time spent building this response.")
    duration.add(round(time.monotonic() - started, 6))
    families.append(duration)
    return "\n".join(_lines(families)) + "\n"


def _lines(families: Iterable[Family]) -> Iterable[str]:
    for fam in families:
        yield from fam.render()


__all__ = ["CONTENT_TYPE", "label_value", "render"]
