"""``aie config audit``: one command for every static configuration check in the repository.

Compose files, Dockerfiles, the WAF nginx configuration, the WAF ruleset and the WAF Lua code. Each
part is skipped with a note when its input or required binary is missing.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ..common import REPO_ROOT, AieError, Report, emit
from . import compose_audit, dockerfile_audit, lua_check, nginx_lint, waf_cli

# Every Compose file that describes a real stack (root docker-compose.yml is include-only since
# infrastructure v2: it pulls in infra/compose.yml + infra/local/compose.local.yml, both listed here so
# each is reported once under its own name; an included file missing from this list is still audited).
# Test-only stand-ins (infra/test/, infra/backup/drill/, infra/deploy/tests/mock/) are not listed.
COMPOSE = [
    "docker-compose.yml",
    "infra/compose.yml",
    "infra/local/compose.local.yml",
    "infra/compose.monitoring.yml",
    "infra/legacy/docker-compose.v1.yml",
    "docker-compose.dev.yml",
    "waf/docker/compose.waf.yml",
    "waf/docker/compose.enforce-demo.yml",
]
DOCKERFILES = ["Dockerfile", "waf/docker/Dockerfile"]
NGINX = ["waf/conf/nginx.conf"]
RULES = ["waf/rules/core.json"]
LUA_DIRS = ["waf/lua"]


def run_all() -> list[Report]:
    reports: list[Report] = []
    queue = [(REPO_ROOT / rel).resolve() for rel in COMPOSE if (REPO_ROOT / rel).exists()]
    done: set[Path] = set()
    while queue:  # includes are queued, not merged, so every file is reported once under its own name
        path = queue.pop(0)
        if path in done:
            continue
        done.add(path)
        try:
            rep = compose_audit.audit(path, follow_includes=False)
        except AieError as exc:  # one unreadable file must not hide the audit of the others
            rep = Report("compose audit", str(path))
            rep.add("compose-unaudited", "high", f"compose file not audited: {exc}", str(path.relative_to(REPO_ROOT)))
        reports.append(rep)
        queue.extend(REPO_ROOT / rel for rel in rep.data.get("includes", []))
    for rel in DOCKERFILES:
        if (REPO_ROOT / rel).exists():
            reports.append(dockerfile_audit.audit(REPO_ROOT / rel))
    for rel in NGINX:
        if (REPO_ROOT / rel).exists():
            reports.append(nginx_lint.lint(REPO_ROOT / rel))
    for rel in RULES:
        if (REPO_ROOT / rel).exists():
            try:
                reports.append(waf_cli.rules_validate(REPO_ROOT / rel))
            except AieError as exc:
                skipped = Report("waf rules-validate", rel)
                skipped.add("rules-unvalidated", "high", f"rules not validated: {exc}", rel)
                reports.append(skipped)
    lua = Report("lua check", ", ".join(LUA_DIRS))
    if lua_check._syntax_tool() is None:  # a gate must not pass because it could not look
        lua.add("lua-unavailable", "high", "no luac/luajit found: Lua syntax and global checks did not run",
                ", ".join(LUA_DIRS), "install luajit or lua5.1 (CI: apt-get install luajit lua5.1)")
    for rel in LUA_DIRS:
        for f in sorted((REPO_ROOT / rel).rglob("*.lua")):
            lua_check.check_file(f, lua, set())
    reports.append(lua)
    return reports


def register(sub: argparse._SubParsersAction) -> None:
    from ..cli import add_output_args

    p = sub.add_parser("config", help="repository-wide configuration audit")
    csub = p.add_subparsers(dest="config_cmd", required=True)
    q = csub.add_parser("audit", help="compose, Dockerfile, nginx, WAF rules and Lua checks in one run")
    add_output_args(q)
    q.set_defaults(func=cmd_audit)


def cmd_audit(a: argparse.Namespace) -> int:
    reports = run_all()
    if a.format == "json":
        emit(json.dumps([r.to_dict() for r in reports], indent=2))
    else:
        emit("\n\n".join(r.render() for r in reports))
    failed = [r for r in reports if r.failed(a.fail_on)]
    emit(f"\n{len(reports)} checks, {sum(len(r.findings) for r in reports)} findings, "
         f"{len(failed)} at or above {a.fail_on}")
    return 1 if failed else 0
