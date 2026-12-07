"""``aie diag``: environment dependencies, local service health and a combined Markdown report.

HTTP checks are limited to loopback addresses so the tool can never probe other systems.
"""

from __future__ import annotations

import argparse
import importlib.util
import ipaddress
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from ..common import AieError, Report, emit, run, which

BINARIES = {
    "docker": "aie docker *, compose --validate",
    "luajit": "aie waf *, lua check (fallback syntax)",
    "luac5.1": "aie lua check (globals)",
    "openresty": "nginx lint --engine-test",
    "git": "aie check (drift review)",
}
PY_MODULES = {"yaml": "aie sync/check/compose audit (PyYAML)", "pytest": "aie test evals"}
DEFAULT_URLS = ["http://127.0.0.1:5000/healthz", "http://127.0.0.1:5000/readyz", "http://127.0.0.1:8080/waf-health"]


def check_local_url(url: str) -> None:
    parts = urllib.parse.urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise AieError(f"{url}: only http(s) URLs")
    host = parts.hostname
    if host != "localhost":
        try:
            if not ipaddress.ip_address(host).is_loopback:
                raise AieError(f"{url}: diagnostics only probe loopback addresses")
        except ValueError as exc:
            raise AieError(f"{url}: use an IP address or localhost") from exc


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return None


def probe(url: str, timeout: float = 3.0) -> tuple[int | None, str]:
    check_local_url(url)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)  # loopback, never via a proxy
    try:
        with opener.open(url, timeout=timeout) as resp:  # noqa: S310 - scheme and host checked above
            return resp.status, resp.read(200).decode("utf-8", "replace").strip()
    except urllib.error.HTTPError as exc:
        return exc.code, str(exc.reason)
    except (urllib.error.URLError, OSError) as exc:
        return None, str(getattr(exc, "reason", exc))


def deps_report() -> Report:
    rep = Report("diag deps", "this machine")
    for binary, used_by in BINARIES.items():
        path = which(binary)
        rep.data.setdefault("binaries", {})[binary] = path
        if not path:
            rep.add("missing-binary", "info", f"{binary} not found; affects: {used_by}", binary)
    if which("docker"):
        proc = run(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=10)
        if proc.returncode != 0:
            rep.add("docker-daemon", "info", "docker CLI present but the daemon is not reachable", "docker")
        rep.data["docker_daemon"] = proc.returncode == 0
    for mod, used_by in PY_MODULES.items():
        ok = importlib.util.find_spec(mod) is not None
        rep.data.setdefault("python", {})[mod] = ok
        if not ok:
            rep.add("missing-module", "medium" if mod == "yaml" else "info", f"python module {mod} missing; affects: {used_by}", mod)
    return rep


def services_report(urls: list[str]) -> Report:
    rep = Report("diag services", ", ".join(urls))
    for url in urls:
        code, body = probe(url)
        rep.data.setdefault("checks", []).append({"url": url, "status": code, "body": body[:80]})
        if code is None:
            rep.add("unreachable", "medium", f"{url}: {body}", url)
        elif code >= 400:
            rep.add("unhealthy", "high", f"{url}: HTTP {code} {body[:80]}", url)
    return rep


def register(sub: argparse._SubParsersAction) -> None:
    from ..cli import add_output_args

    p = sub.add_parser("diag", help="environment and service diagnostics")
    dsub = p.add_subparsers(dest="diag_cmd", required=True)
    q = dsub.add_parser("deps", help="which binaries and Python modules the tools can use")
    add_output_args(q)
    q.set_defaults(func=cmd_deps)
    q = dsub.add_parser("services", help="HTTP health of local services (loopback only)")
    q.add_argument("--url", action="append", help=f"URL to probe (repeatable; default {', '.join(DEFAULT_URLS)})")
    add_output_args(q)
    q.set_defaults(func=cmd_services)
    q = dsub.add_parser("report", help="Markdown report: deps, services, configuration audit")
    q.add_argument("--url", action="append")
    q.set_defaults(func=cmd_report)


def cmd_deps(a: argparse.Namespace) -> int:
    rep = deps_report()
    emit(rep.render(a.format))
    return 1 if rep.failed(a.fail_on) else 0


def cmd_services(a: argparse.Namespace) -> int:
    rep = services_report(a.url or DEFAULT_URLS)
    emit(rep.render(a.format))
    return 1 if rep.failed(a.fail_on) else 0


def cmd_report(a: argparse.Namespace) -> int:
    from .config_audit import run_all

    parts = [f"# Diagnostics report\n\nGenerated {datetime.now(timezone.utc).isoformat(timespec='seconds')}\n"]
    for rep in (deps_report(), services_report(a.url or DEFAULT_URLS), *run_all()):
        parts.append(f"## {rep.tool}: {rep.target}\n")
        rows = [f"| {f.severity} | {f.rule} | {f.location} | {f.message.replace('|', '/')} |" for f in rep.findings]
        parts.append("| severity | rule | where | finding |\n|---|---|---|---|\n" + "\n".join(rows) if rows else "No findings.")
        if rep.notes:
            parts.append("\n".join(f"- {n}" for n in rep.notes))
        parts.append("")
    emit("\n".join(parts))
    emit("<!-- data -->\n" + json.dumps({"generated_by": "aie diag report"}))
    return 0
