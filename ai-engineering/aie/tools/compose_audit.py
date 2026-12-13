"""``aie compose audit``: static security and operability review of Docker Compose files.

Works without a Docker daemon (PyYAML, merge keys resolved, Compose's ``!reset``/``!override`` tags
read as plain values). A file with a top-level ``include:`` has its included Compose files audited too
(paths inside the repository only; ``env_file`` entries are never opened). With ``--validate`` and
Docker present it also runs ``docker compose -f FILE config --quiet`` for the engine's own schema check.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any

from ..common import REPO_ROOT, AieError, Report, emit, is_sensitive_path, read_text, redact, resolve_input, run, which

DATA_IMAGES = ("postgres", "mysql", "mariadb", "redis", "mongo", "elasticsearch", "opensearch", "rabbitmq",
               "memcached", "clickhouse", "influxdb", "valkey")
SECRET_KEY = re.compile(r"(?i)(password|passwd|secret|token|api_?key|private_?key|access_?key)")
DANGEROUS_CAPS = {"ALL", "SYS_ADMIN", "NET_ADMIN", "SYS_PTRACE", "SYS_MODULE", "DAC_READ_SEARCH", "NET_RAW"}


def _env_items(env: Any) -> list[tuple[str, str | None]]:
    if isinstance(env, dict):
        return [(str(k), None if v is None else str(v)) for k, v in env.items()]
    if isinstance(env, list):
        out = []
        for item in env:
            k, _, v = str(item).partition("=")
            out.append((k, v if "=" in str(item) else None))
        return out
    return []


def _is_secret_file_ref(key: str, value: str) -> bool:
    """`POSTGRES_PASSWORD_FILE=/run/secrets/db_password` points at a Docker secret: not a literal."""
    return key.upper().endswith("_FILE") and re.fullmatch(r"/run/secrets/[A-Za-z0-9_.-]+", value) is not None


def _ports(service: dict[str, Any]) -> list[tuple[str, str]]:
    """Return (host_ip, raw) for each published port. host_ip '' means all interfaces."""
    out = []
    for p in service.get("ports") or []:
        if isinstance(p, dict):
            if p.get("published") is None:
                continue
            out.append((str(p.get("host_ip") or ""), f"{p.get('host_ip', '')}:{p.get('published')}:{p.get('target')}"))
            continue
        raw = str(p)
        # "${WAF_PORT:-8080}:8080": the variable's own ":-" must not count as a host-ip separator.
        parts = re.sub(r"\$\{[^}]*\}", "VAR", raw).split(":")
        if len(parts) == 1 or len(parts) == 2:  # "8080" = random host port on all interfaces
            out.append(("", raw))
        else:
            out.append((":".join(parts[:-2]).strip("[]"), raw))
    return out


def _dockerfile_has_healthcheck(base: Path, service: dict[str, Any]) -> bool:
    build = service.get("build")
    if not build:
        return False
    ctx = build if isinstance(build, str) else build.get("context", ".")
    dockerfile = "Dockerfile" if isinstance(build, str) else build.get("dockerfile", "Dockerfile")
    path = (base / ctx / dockerfile) if not Path(dockerfile).is_absolute() else Path(dockerfile)
    if not path.exists():
        path = base / dockerfile
    try:
        return "HEALTHCHECK" in path.read_text(encoding="utf-8")
    except OSError:
        return False


def _compose_loader() -> Any:
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - environment problem
        raise AieError("PyYAML is required: pip install -r ai-engineering/requirements.txt") from exc

    class ComposeLoader(yaml.SafeLoader):
        """SafeLoader plus Compose's merge tags; the tagged node is read as its plain value."""

    def plain(loader: Any, node: Any) -> Any:
        if isinstance(node, yaml.MappingNode):
            return loader.construct_mapping(node, deep=True)
        if isinstance(node, yaml.SequenceNode):
            return loader.construct_sequence(node, deep=True)
        return loader.construct_scalar(node)

    for tag in ("!reset", "!override"):
        ComposeLoader.add_constructor(tag, plain)
    return yaml, ComposeLoader


def load_compose(path: Path) -> Any:
    yaml, loader = _compose_loader()
    try:
        return yaml.load(read_text(path), Loader=loader)  # noqa: S506 - SafeLoader subclass
    except yaml.YAMLError as exc:
        raise AieError(f"{path}: invalid YAML: {exc}") from exc


def _include_paths(include: Any) -> list[str]:
    """Compose `include:` entries: "file.yml" or {path: "file.yml" | [files...], project_directory, env_file}."""
    out: list[str] = []
    for item in include if isinstance(include, list) else []:
        paths = item.get("path") if isinstance(item, dict) else item
        for p in paths if isinstance(paths, list) else [paths]:
            if isinstance(p, str) and p.strip():
                out.append(p)
    return out


def _rel(p: Path) -> str:
    try:
        return str(p.relative_to(REPO_ROOT))
    except ValueError:
        return str(p)


def includes(path: Path, data: Any, rep: Report) -> list[Path]:
    """Resolve the files a Compose file includes. Unfollowable entries become findings or notes, not errors."""
    out: list[Path] = []
    for raw in _include_paths(data.get("include") if isinstance(data, dict) else None):
        if "$" in raw:
            rep.notes.append(f"include {raw}: contains a variable, not followed")
            continue
        p = (path.parent / raw).resolve()
        if REPO_ROOT not in p.parents or is_sensitive_path(p):
            rep.notes.append(f"include {raw}: outside the repository or a sensitive path, not followed")
        elif not p.is_file():
            rep.add("include-missing", "high", f"included file {raw} does not exist: the stack cannot start",
                    "include", "fix the path in include:")
        else:
            out.append(p)
    return out


def audit(path: Path, *, follow_includes: bool = True, _seen: frozenset[Path] = frozenset()) -> Report:
    data = load_compose(path)
    rep = Report("compose audit", str(path))
    has_services = isinstance(data, dict) and isinstance(data.get("services"), dict)
    has_include = isinstance(data, dict) and data.get("include") is not None
    if not has_services and not has_include:
        raise AieError(f"{path}: not a Compose file (no 'services' mapping and no 'include')")
    included = includes(path, data, rep)
    rep.data["includes"] = [_rel(p) for p in included]
    if not has_services:
        rep.notes.append(f"include-only file: no services of its own; includes {', '.join(rep.data['includes']) or 'nothing followable'}"
                         + ("" if follow_includes else " (audited separately)"))
    if follow_includes:
        seen = _seen | {path.resolve()}
        for inc in included:
            if inc in seen:
                rep.notes.append(f"include {_rel(inc)}: already included (cycle), not followed again")
                continue
            sub = audit(inc, follow_includes=True, _seen=seen)
            for f in sub.findings:
                rep.add(f.rule, f.severity, f.message, f"{_rel(inc)}:{f.location}" if f.location else _rel(inc), f.hint)
            rep.notes.extend(f"{_rel(inc)}: {n}" for n in sub.notes)
            rep.data.setdefault("included_topology", {})[_rel(inc)] = sub.data.get("topology")
    if not has_services:
        return rep
    base = path.parent
    is_overlay = all(not (s or {}).get("image") and not (s or {}).get("build") for s in data["services"].values())
    topology: dict[str, Any] = {"services": {}, "networks": sorted((data.get("networks") or {}).keys()),
                                "volumes": sorted((data.get("volumes") or {}).keys())}
    for name, svc in data["services"].items():
        svc = svc or {}
        loc = f"services.{name}"
        image = str(svc.get("image") or "")
        is_data = any(f"{d}:" in image + ":" or image.startswith(d) for d in DATA_IMAGES)
        topology["services"][name] = {"image": image or ("build" if svc.get("build") else ""),
                                      "networks": svc.get("networks") if isinstance(svc.get("networks"), list)
                                      else sorted((svc.get("networks") or {}).keys()),
                                      "ports": [raw for _, raw in _ports(svc)]}
        if svc.get("privileged"):
            rep.add("privileged", "critical", "privileged container", loc, "remove privileged; add single capabilities if needed")
        for vol in svc.get("volumes") or []:
            src = vol.get("source", "") if isinstance(vol, dict) else str(vol).split(":")[0]
            if "docker.sock" in str(src):
                rep.add("docker-socket", "critical", "Docker socket mounted: full control of the host", loc,
                        "use a read-only diagnostic proxy or `aie docker`, never the raw socket")
        for key in ("network_mode", "pid", "ipc"):
            if svc.get(key) == "host":
                rep.add(f"{key}-host", "high", f"{key}: host shares the host namespace", loc)
        for host_ip, raw in _ports(svc):
            if host_ip in ("", "0.0.0.0", "::"):  # noqa: S104 - we are detecting it, not binding
                sev = "high" if is_data else "medium"
                rep.add("port-all-interfaces", sev, f"port {raw} is published on all interfaces", loc,
                        "bind to 127.0.0.1 (\"127.0.0.1:8080:8080\") and expose publicly only through the proxy")
        if image and not svc.get("build"):
            tag = image.rsplit("/", 1)[-1]
            if "@sha256:" not in image and (":" not in tag or tag.endswith(":latest")):
                rep.add("unpinned-image", "medium", f"image {image} is not pinned to a version", loc)
        caps = {str(c).upper() for c in svc.get("cap_add") or []}
        if caps & DANGEROUS_CAPS:
            rep.add("dangerous-capability", "high", f"cap_add {sorted(caps & DANGEROUS_CAPS)}", loc)
        if not is_overlay and "ALL" not in {str(c).upper() for c in svc.get("cap_drop") or []} and not is_data:
            rep.add("no-cap-drop", "low", "capabilities not dropped (cap_drop: [ALL])", loc)
        sec = [str(s) for s in svc.get("security_opt") or []]
        if any("unconfined" in s for s in sec):
            rep.add("unconfined-profile", "high", f"security profile disabled: {sec}", loc)
        if not is_overlay and not any(s.startswith("no-new-privileges") for s in sec) and not is_data:
            rep.add("no-new-privileges", "low", "no-new-privileges not set", loc)
        if str(svc.get("user", "")) in ("root", "0", "0:0"):
            rep.add("runs-as-root", "medium", "explicit root user", loc)
        limits = ((svc.get("deploy") or {}).get("resources") or {}).get("limits")
        if not is_overlay and not limits and not svc.get("mem_limit"):
            rep.add("no-resource-limits", "low", "no memory/CPU limits", loc,
                    "deploy.resources.limits (memory, cpus, pids)")
        hc = svc.get("healthcheck")
        if isinstance(hc, dict) and hc.get("disable"):
            rep.notes.append(f"{name}: healthcheck disabled on purpose")
        elif not is_overlay and not hc and not _dockerfile_has_healthcheck(base, svc) and svc.get("restart") != "no":
            rep.add("no-healthcheck", "low", "no healthcheck in compose or the Dockerfile", loc)
        for key, value in _env_items(svc.get("environment")):
            if SECRET_KEY.search(key) and value and not value.startswith("${") and "$$" not in value \
                    and not _is_secret_file_ref(key, value):
                rep.add("literal-secret", "high", f"environment {key} has a literal value", loc,
                        "use env_file, ${VAR} substitution or Docker secrets")
        if not is_overlay and not svc.get("read_only") and not is_data:
            rep.add("writable-rootfs", "info", "root filesystem is writable (read_only: true + tmpfs if possible)", loc)
        if not is_overlay and not svc.get("logging") and svc.get("restart") != "no":
            rep.add("no-log-rotation", "info", "no logging options; set json-file max-size/max-file or daemon defaults", loc)
        for dep, cond in (svc.get("depends_on") or {}).items() if isinstance(svc.get("depends_on"), dict) else []:
            if not (cond or {}).get("condition"):
                rep.add("depends-without-condition", "info", f"depends_on {dep} has no condition", loc)
    rep.data["topology"] = topology
    return rep


def register(sub: argparse._SubParsersAction) -> None:
    from ..cli import add_output_args

    p = sub.add_parser("compose", help="Docker Compose analysis")
    csub = p.add_subparsers(dest="compose_cmd", required=True)
    q = csub.add_parser("audit", help="static security/operability audit of compose files")
    q.add_argument("files", nargs="+")
    q.add_argument("--validate", action="store_true", help="also run `docker compose config --quiet` if Docker exists")
    add_output_args(q)
    q.set_defaults(func=cmd_audit)


def cmd_audit(a: argparse.Namespace) -> int:
    failed = False
    for f in a.files:
        path = resolve_input(f)
        rep = audit(path)
        if a.validate:
            if which("docker"):
                proc = run(["docker", "compose", "-f", str(path), "config", "--quiet"], timeout=60)
                if proc.returncode != 0:
                    rep.add("compose-config", "high", redact(proc.stderr.strip())[:400])
            else:
                rep.notes.append("docker not found: engine validation skipped")
        emit(rep.render(a.format))
        failed = failed or rep.failed(a.fail_on)
    return 1 if failed else 0
