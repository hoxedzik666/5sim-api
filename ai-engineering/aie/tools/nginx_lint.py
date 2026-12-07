"""``aie nginx lint``: static checks of nginx/OpenResty configuration, including Lua integration.

Follows ``include`` directives (globs supported). Absolute container paths can be mapped to the
repository with ``--map /etc/openresty/waf=waf`` (that mapping is the default). When ``openresty`` or
``nginx`` is installed, ``--engine-test`` also runs ``-t`` against the file.
"""

from __future__ import annotations

import argparse
import glob
import ipaddress
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..common import REPO_ROOT, AieError, Report, emit, is_sensitive_path, read_text, redact, resolve_input, run, which

DEFAULT_MAPS = {"/etc/openresty/waf": str(REPO_ROOT / "waf")}
LUA_FILE_DIRECTIVES = {"init_by_lua_file", "init_worker_by_lua_file", "access_by_lua_file", "content_by_lua_file",
                       "rewrite_by_lua_file", "header_filter_by_lua_file", "body_filter_by_lua_file", "log_by_lua_file",
                       "balancer_by_lua_file", "ssl_certificate_by_lua_file"}
LUA_BLOCKS = {d.replace("_file", "_block") for d in LUA_FILE_DIRECTIVES}
LUA_COMMENT = re.compile(r"--\[(=*)\[.*?\]\1\]|--[^\n]*", re.S)


def strip_lua_comments(code: str) -> str:
    """Drop Lua comments (approximate: ignores '--' inside strings) before scanning for API use."""
    return LUA_COMMENT.sub("", code)


@dataclass
class Directive:
    name: str
    args: list[str]
    file: str
    line: int
    context: list[str] = field(default_factory=list)  # enclosing block names, outermost first
    lua: str = ""  # body of *_by_lua_block


def tokenize(text: str, fname: str, rep: Report) -> list[Directive]:
    """Small nginx parser: statements end with ';', blocks with '{' '}', *_by_lua_block bodies kept raw."""
    out: list[Directive] = []
    stack: list[str] = []
    words: list[str] = []
    i, line, n = 0, 1, len(text)
    start_line = 1
    while i < n:
        c = text[i]
        if c == "\n":
            line += 1
            i += 1
        elif c.isspace():
            i += 1
        elif c == "#":
            while i < n and text[i] != "\n":
                i += 1
        elif c in "\"'":
            j = i + 1
            while j < n and text[j] != c:
                if text[j] == "\\":
                    j += 1
                if j < n and text[j] == "\n":
                    line += 1
                j += 1
            if j >= n:
                rep.add("syntax", "critical", "unterminated quoted string", f"{fname}:{line}")
                return out
            if not words:
                start_line = line
            words.append(text[i + 1:j])
            i = j + 1
        elif c == ";":
            if words:
                out.append(Directive(words[0], words[1:], fname, start_line, list(stack)))
            else:
                rep.add("syntax", "medium", "empty statement ';'", f"{fname}:{line}")
            words = []
            i += 1
        elif c == "{":
            if not words:
                rep.add("syntax", "critical", "block without a name", f"{fname}:{line}")
                return out
            d = Directive(words[0], words[1:], fname, start_line, list(stack))
            words = []
            if d.name in LUA_BLOCKS:  # raw Lua body: balance braces, do not parse as nginx
                depth, j = 1, i + 1
                while j < n and depth:
                    if text[j] == "{":
                        depth += 1
                    elif text[j] == "}":
                        depth -= 1
                    elif text[j] == "\n":
                        line += 1
                    j += 1
                if depth:
                    rep.add("syntax", "critical", f"unbalanced braces in {d.name}", f"{fname}:{d.line}")
                    return out
                d.lua = text[i + 1:j - 1]
                out.append(d)
                i = j
                continue
            out.append(d)
            stack.append(d.name)
            i += 1
        elif c == "}":
            if words:
                rep.add("syntax", "critical", f"missing ';' after '{' '.join(words)}'", f"{fname}:{start_line}")
                words = []
            if not stack:
                rep.add("syntax", "critical", "unexpected '}'", f"{fname}:{line}")
                return out
            stack.pop()
            i += 1
        else:
            j = i
            while j < n and not text[j].isspace() and text[j] not in ";{}#\"'":
                j += 1
            if not words:
                start_line = line
            words.append(text[i:j])
            i = j
    if words:
        rep.add("syntax", "critical", f"missing ';' after '{' '.join(words)}'", f"{fname}:{start_line}")
    if stack:
        rep.add("syntax", "critical", f"unclosed block(s): {' > '.join(stack)}", fname)
    return out


def _map_path(p: str, base: Path, maps: dict[str, str]) -> Path:
    for prefix, target in maps.items():
        if p == prefix or p.startswith(prefix.rstrip("/") + "/"):
            return Path(target) / p[len(prefix):].lstrip("/")
    return Path(p) if Path(p).is_absolute() else base / p


def load(path: Path, rep: Report, maps: dict[str, str], seen: set[Path] | None = None, ctx: list[str] | None = None) -> list[Directive]:
    seen = seen if seen is not None else set()
    if path in seen:
        rep.add("include-loop", "high", f"{path} included twice (loop?)")
        return []
    seen.add(path)
    out = []
    for d in tokenize(read_text(path), str(path.relative_to(REPO_ROOT)) if REPO_ROOT in path.parents else str(path), rep):
        d.context = (ctx or []) + d.context
        if d.name == "include" and d.args:
            target = _map_path(d.args[0], path.parent, maps)
            matches = sorted(glob.glob(str(target))) if any(ch in d.args[0] for ch in "*?[") else [str(target)]
            if d.args[0].endswith("mime.types"):
                continue  # stock file shipped with nginx
            literal = Path(os.path.abspath(target))
            if REPO_ROOT not in literal.parents or is_sensitive_path(literal):
                # decided on the path itself, before existence: never hint at files outside the repository
                rep.add("include-outside-repo", "high", f"include {d.args[0]} resolves outside the repository "
                        "or to a secrets file; not read (use --map for container paths)", f"{d.file}:{d.line}")
                continue
            if not matches or not Path(matches[0]).exists():
                rep.add("include-missing", "medium", f"include {d.args[0]} not found (use --map for container paths)",
                        f"{d.file}:{d.line}")
                continue
            for m in matches:
                resolved = Path(m).resolve()
                if REPO_ROOT not in resolved.parents or is_sensitive_path(resolved):
                    # never follow an include out of the repository (or into secrets): the file's text
                    # would end up in findings
                    rep.add("include-outside-repo", "high", f"include {d.args[0]} resolves outside the repository "
                            "or to a secrets file; not read (use --map for container paths)", f"{d.file}:{d.line}")
                    continue
                out.extend(load(resolved, rep, maps, seen, d.context))
            continue
        out.append(d)
    return out


def lint(path: Path, maps: dict[str, str] | None = None) -> Report:
    maps = {**DEFAULT_MAPS, **(maps or {})}
    rep = Report("nginx lint", str(path))
    ds = load(path, rep, maps)
    by_name: dict[str, list[Directive]] = {}
    for d in ds:
        by_name.setdefault(d.name, []).append(d)

    def where(d: Directive) -> str:
        return f"{d.file}:{d.line}"

    tokens = by_name.get("server_tokens", [])
    if not tokens or any(d.args[:1] != ["off"] for d in tokens):
        rep.add("server-tokens", "low", "server_tokens is not off (version disclosure)")
    for d in by_name.get("ssl_protocols", []):
        weak = {"SSLv2", "SSLv3", "TLSv1", "TLSv1.1"} & set(d.args)
        if weak:
            rep.add("weak-tls", "high", f"weak protocols enabled: {sorted(weak)}", where(d), "use TLSv1.2 TLSv1.3")
    for d in by_name.get("autoindex", []):
        if d.args[:1] == ["on"]:
            rep.add("autoindex", "medium", "directory listing enabled", where(d))
    if by_name.get("real_ip_header") and not by_name.get("set_real_ip_from"):
        rep.add("realip-untrusted", "high", "real_ip_header without set_real_ip_from: client IP cannot be trusted")
    for d in by_name.get("set_real_ip_from", []):
        try:
            net = ipaddress.ip_network(d.args[0], strict=False) if d.args else None
        except ValueError:
            net = None
            if d.args and not d.args[0].startswith("unix:"):
                rep.add("realip-invalid", "medium", f"set_real_ip_from {d.args[0]} is not a network", where(d))
        if net is not None and net.prefixlen == 0:
            rep.add("realip-any", "critical", "set_real_ip_from trusts every address: clients can spoof their IP", where(d))
    uses_lua = any(d.name in LUA_BLOCKS or d.name in LUA_FILE_DIRECTIVES for d in ds)
    package_paths = [a for d in by_name.get("lua_package_path", []) for a in d.args]
    if uses_lua and not package_paths:
        rep.add("lua-package-path", "medium", "Lua directives without lua_package_path; modules resolve from defaults")
    for d in ds:
        if d.name in LUA_FILE_DIRECTIVES and d.args:
            target = _map_path(d.args[0], path.parent, maps)
            if not target.exists():
                rep.add("lua-file-missing", "high", f"{d.name} {d.args[0]} does not exist", where(d))
    declared = {d.args[0] for d in by_name.get("lua_shared_dict", []) if d.args}
    lua_dirs = {_map_path(p.split("?")[0].rstrip("/"), path.parent, maps) for p in package_paths if "?" in p}
    used: dict[str, str] = {}
    for d in ds:
        for m in re.finditer(r"ngx\.shared\.([A-Za-z_]\w*)", strip_lua_comments(d.lua)):
            used.setdefault(m.group(1), where(d))
    for lua_dir in lua_dirs:
        lua_dir = Path(lua_dir).resolve()
        if REPO_ROOT not in (lua_dir, *lua_dir.parents):
            rep.notes.append(f"lua_package_path dir {lua_dir} is outside the repository: not scanned")
            continue
        for f in sorted(lua_dir.rglob("*.lua")) if lua_dir.is_dir() else []:
            code = strip_lua_comments(f.read_text(encoding="utf-8", errors="replace"))
            for m in re.finditer(r"ngx\.shared\.([A-Za-z_]\w*)", code):
                used.setdefault(m.group(1), str(f.relative_to(REPO_ROOT)) if REPO_ROOT in f.parents else str(f))
    for name, loc in sorted(used.items()):
        if name not in declared:
            rep.add("shared-dict-undeclared", "high", f"ngx.shared.{name} used but no lua_shared_dict {name}", loc)
    for name in sorted(declared - set(used)):
        rep.add("shared-dict-unused", "info", f"lua_shared_dict {name} declared but not referenced")
    for d in by_name.get("proxy_pass", []):
        scopes = set(d.context)
        timeout_set = any(t.context == d.context[:len(t.context)] for t in by_name.get("proxy_read_timeout", []))
        if not timeout_set:
            rep.add("proxy-timeouts", "low", f"proxy_pass in {'/'.join(scopes) or 'main'} without proxy_read_timeout",
                    where(d), "set proxy_connect/send/read_timeout explicitly")
    if not by_name.get("client_max_body_size"):
        rep.add("body-size", "info", "client_max_body_size not set (default 1m)")
    for d in by_name.get("listen", []):
        port = re.findall(r"(\d+)", d.args[0]) if d.args else []
        if port and int(port[-1]) < 1024:
            rep.add("privileged-port", "info", f"listen {d.args[0]} needs root or CAP_NET_BIND_SERVICE", where(d))
    rep.data["directives"] = len(ds)
    rep.data["shared_dicts"] = sorted(declared)
    return rep


def register(sub: argparse._SubParsersAction) -> None:
    from ..cli import add_output_args

    p = sub.add_parser("nginx", help="nginx / OpenResty configuration analysis")
    nsub = p.add_subparsers(dest="nginx_cmd", required=True)
    q = nsub.add_parser("lint", help="static lint of an nginx.conf and its includes")
    q.add_argument("file")
    q.add_argument("--map", action="append", default=[], metavar="CONTAINER_PATH=REPO_PATH",
                   help="map an absolute container path to a repository path (repeatable)")
    q.add_argument("--engine-test", action="store_true", help="also run openresty/nginx -t when installed")
    add_output_args(q)
    q.set_defaults(func=cmd_lint)


ENGINE_TEST_REFUSE = {"load_module", "init_by_lua_block", "init_by_lua_file", "init_by_lua",
                      "init_worker_by_lua_block", "init_worker_by_lua_file", "init_worker_by_lua"}


def _directive_names(path: Path, maps: dict[str, str]) -> set[str]:
    return {d.name for d in load(path, Report("nginx lint", str(path)), maps)}


def cmd_lint(a: argparse.Namespace) -> int:
    maps = {}
    for item in a.map:
        if "=" not in item:
            raise AieError(f"--map needs CONTAINER_PATH=REPO_PATH, got {item!r}")
        k, v = item.split("=", 1)
        maps[k] = str(resolve_input(v))
    path = resolve_input(a.file)
    if a.engine_test and any(n in ENGINE_TEST_REFUSE for n in _directive_names(path, maps)):
        # `nginx -t` loads modules and runs init_by_lua*: that is code execution, not a syntax check
        raise AieError("engine-test refused: the config loads modules or runs Lua at init; run `openresty -t` "
                       "inside the WAF image instead (docker build runs it in the test stage)")
    rep = lint(path, maps)
    if a.engine_test:
        engine = which("openresty") or which("nginx")
        if not engine:
            rep.notes.append("openresty/nginx not installed: engine test skipped")
        else:
            proc = run([Path(engine).name, "-t", "-c", str(path)], timeout=30)
            if proc.returncode != 0:
                rep.add("engine-test", "critical", redact(proc.stderr.strip())[:500])
    emit(rep.render(a.format))
    return 1 if rep.failed(a.fail_on) else 0
