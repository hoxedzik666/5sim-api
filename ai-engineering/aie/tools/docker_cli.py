"""``aie docker``: a read-only, allow-listed interface to the Docker CLI for agents.

Agents get container status, logs, networks, volumes, health and images without shell access to
Docker. Only the argv templates in ``ALLOWED`` can run; names and options are validated; log output is
capped and redacted. There is deliberately no exec, run, rm, stop, restart, prune or compose up/down.
"""

from __future__ import annotations

import argparse
import json
import re
from typing import Any

from ..common import AieError, Report, emit, redact, run

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
SINCE_RE = re.compile(r"^(\d{1,4}[smhd]|\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2})?Z?)?)$")
MAX_TAIL = 2000

# The complete set of Docker invocations this tool can make. Tests assert nothing else is possible.
ALLOWED = {
    ("ps",), ("logs",), ("inspect",), ("network", "ls"), ("network", "inspect"), ("volume", "ls"),
    ("volume", "inspect"), ("image", "ls"),
}


def validate_name(value: str, what: str = "name") -> str:
    if not NAME_RE.match(value or ""):
        raise AieError(f"invalid {what} {value!r}: letters, digits, '_', '.', '-' only, max 128, no leading '-'")
    return value


def is_allowed(args: tuple[str, ...] | list[str]) -> bool:
    """The subcommand must come first (no global flags before it) and match ALLOWED exactly."""
    args = tuple(args)
    return bool(args) and not args[0].startswith("-") and (args[:1] in ALLOWED or args[:2] in ALLOWED)


def docker_proc(*args: str, timeout: float = 30):
    if not is_allowed(args):
        raise AieError(f"docker {' '.join(args[:2])} is not an allowed read-only command")
    proc = run(["docker", *args], timeout=timeout)
    if proc.returncode != 0:
        raise AieError(f"docker {' '.join(args[:2])} failed: {redact(proc.stderr.strip())[:500]}")
    return proc


def docker(*args: str, timeout: float = 30) -> str:
    return docker_proc(*args, timeout=timeout).stdout


def _json_lines(text: str) -> list[dict[str, Any]]:
    out = []
    for line in text.splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise AieError(f"unexpected docker output: {line[:120]}") from exc
    return out


def containers(project: str | None = None) -> list[dict[str, Any]]:
    args = ["ps", "--all", "--no-trunc", "--format", "{{json .}}"]
    if project:
        args[2:2] = ["--filter", f"label=com.docker.compose.project={validate_name(project, 'project')}"]
    return _json_lines(docker(*args))


def cmd_status(a: argparse.Namespace) -> int:
    rows = containers(a.project)
    rep = Report("docker status", a.project or "all containers")
    for c in rows:
        name, state, status = c.get("Names", "?"), c.get("State", "?"), c.get("Status", "")
        ports = c.get("Ports", "")
        rep.data.setdefault("containers", []).append({"name": name, "image": c.get("Image"), "state": state,
                                                       "status": status, "ports": ports})
        if state not in ("running", "exited", "created"):
            rep.add("container-state", "high", f"{name} is {state} ({status})", name)
        if "unhealthy" in status:
            rep.add("container-unhealthy", "high", f"{name} is unhealthy", name)
        if "0.0.0.0:" in ports or ":::" in ports:
            rep.add("published-all-interfaces", "medium", f"{name} publishes on all interfaces: {ports}", name,
                    "bind to 127.0.0.1 unless the port must be public")
    if not rows:
        rep.notes.append("no containers")
    emit(rep.render(a.format))
    return 1 if rep.failed(a.fail_on) else 0


def cmd_logs(a: argparse.Namespace) -> int:
    name = validate_name(a.container, "container")
    if not 1 <= a.tail <= MAX_TAIL:
        raise AieError(f"--tail must be 1..{MAX_TAIL}")
    args = ["logs", "--tail", str(a.tail)]
    if a.since:
        if not SINCE_RE.match(a.since):
            raise AieError("--since must look like 15m, 2h, 1d or 2026-12-07T10:00")
        args += ["--since", a.since]
    args.append(name)
    proc = docker_proc(*args, timeout=30)
    # docker logs writes the container's stderr to our stderr; agents need both streams.
    emit(redact(proc.stdout + proc.stderr))
    return 0


def cmd_networks(a: argparse.Namespace) -> int:
    nets = _json_lines(docker("network", "ls", "--format", "{{json .}}"))
    rep = Report("docker networks", "local engine")
    names = [validate_name(n["Name"], "network") for n in nets]
    details = json.loads(docker("network", "inspect", *names)) if names else []
    for n in details:
        members = sorted(c.get("Name", "?") for c in (n.get("Containers") or {}).values())
        subnets = [cfg.get("Subnet") for cfg in (n.get("IPAM", {}).get("Config") or [])]
        rep.data.setdefault("networks", []).append({"name": n.get("Name"), "driver": n.get("Driver"),
                                                     "internal": n.get("Internal"), "subnets": subnets,
                                                     "containers": members})
        if n.get("Name") == "host" and members:
            rep.add("host-network", "high", f"containers on the host network: {', '.join(members)}", "host")
    emit(rep.render(a.format))
    return 1 if rep.failed(a.fail_on) else 0


def cmd_volumes(a: argparse.Namespace) -> int:
    vols = _json_lines(docker("volume", "ls", "--format", "{{json .}}"))
    used: dict[str, list[str]] = {}
    for c in containers():
        for mount in (c.get("Mounts") or "").split(","):
            if mount:
                used.setdefault(mount.strip(), []).append(c.get("Names", "?"))
    rep = Report("docker volumes", "local engine")
    for v in vols:
        name = v.get("Name", "?")
        users = used.get(name, [])
        rep.data.setdefault("volumes", []).append({"name": name, "driver": v.get("Driver"), "containers": users})
        if not users:
            rep.add("volume-unused", "info", f"{name} is not mounted by any container (do not delete without approval)", name)
    for mount, users in used.items():
        if "docker.sock" in mount:
            rep.add("docker-socket-mounted", "critical", f"Docker socket mounted into {', '.join(users)}", mount)
    emit(rep.render(a.format))
    return 1 if rep.failed(a.fail_on) else 0


def cmd_health(a: argparse.Namespace) -> int:
    rep = Report("docker health", a.project or "all containers")
    for c in containers(a.project):
        name = validate_name(c.get("Names", "").split(",")[0], "container")
        state = json.loads(docker("inspect", "--format", "{{json .State}}", name) or "{}")
        health = state.get("Health") or {}
        status = health.get("Status", "none")
        last = (health.get("Log") or [{}])[-1]
        rep.data.setdefault("containers", []).append({"name": name, "running": state.get("Running"),
                                                       "health": status, "restarts": state.get("RestartCount", 0),
                                                       "last_exit_code": last.get("ExitCode")})
        if status == "unhealthy":
            rep.add("unhealthy", "high", f"{name}: {redact(str(last.get('Output', '')).strip())[:200]}", name)
        elif status == "none" and state.get("Running"):
            rep.add("no-healthcheck", "low", f"{name} has no healthcheck", name)
        if (state.get("RestartCount") or 0) > 3:
            rep.add("restart-loop", "high", f"{name} restarted {state.get('RestartCount')} times", name)
    emit(rep.render(a.format))
    return 1 if rep.failed(a.fail_on) else 0


def cmd_images(a: argparse.Namespace) -> int:
    rep = Report("docker images", "local engine")
    for img in _json_lines(docker("image", "ls", "--format", "{{json .}}")):
        ref = f"{img.get('Repository')}:{img.get('Tag')}"
        rep.data.setdefault("images", []).append({"ref": ref, "id": img.get("ID"), "size": img.get("Size"),
                                                  "created": img.get("CreatedSince")})
        if img.get("Tag") == "latest":
            rep.add("latest-tag", "low", f"{ref} uses the latest tag; pin versions for reproducible deploys", ref)
        if img.get("Repository") == "<none>":
            rep.add("dangling", "info", f"dangling image {img.get('ID')} (cleanup needs approval)", img.get("ID", ""))
    emit(rep.render(a.format))
    return 1 if rep.failed(a.fail_on) else 0


def cmd_report(a: argparse.Namespace) -> int:
    worst = 0
    for fn in (cmd_status, cmd_health, cmd_networks, cmd_volumes, cmd_images):
        worst = max(worst, fn(a))
    return worst


def register(sub: argparse._SubParsersAction) -> None:
    from ..cli import add_output_args

    p = sub.add_parser("docker", help="read-only Docker diagnostics (no exec, no rm, no prune)")
    dsub = p.add_subparsers(dest="docker_cmd", required=True)
    for name, fn, helptext in (("status", cmd_status, "container states and published ports"),
                               ("health", cmd_health, "healthcheck status and restart counts"),
                               ("networks", cmd_networks, "networks, subnets and members"),
                               ("volumes", cmd_volumes, "volumes and which containers mount them"),
                               ("images", cmd_images, "local images, tags and sizes"),
                               ("report", cmd_report, "all of the above")):
        q = dsub.add_parser(name, help=helptext)
        q.add_argument("--project", help="compose project name filter")
        add_output_args(q)
        q.set_defaults(func=fn)
    q = dsub.add_parser("logs", help="last log lines of one container, redacted")
    q.add_argument("container")
    q.add_argument("--tail", type=int, default=200, help=f"lines, 1..{MAX_TAIL} (default 200)")
    q.add_argument("--since", help="e.g. 15m, 2h, 1d or 2026-12-07T10:00")
    q.set_defaults(func=cmd_logs)
