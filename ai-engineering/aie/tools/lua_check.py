"""``aie lua check``: syntax, global-variable and dangerous-call checks for Lua/OpenResty code.

Syntax uses ``luac5.1 -p``/``luac -p`` (or ``luajit -b`` as a fallback). Globals come from the
``luac -l`` bytecode listing (SETGLOBAL/GETGLOBAL), which is exact for Lua 5.1/LuaJIT code.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from ..common import AieError, Report, emit, read_text, resolve_input, run, which

STD_GLOBALS = {
    "_G", "_VERSION", "assert", "collectgarbage", "coroutine", "debug", "dofile", "error", "gcinfo", "getfenv",
    "getmetatable", "io", "ipairs", "load", "loadfile", "loadstring", "math", "module", "newproxy", "next", "os",
    "package", "pairs", "pcall", "print", "rawequal", "rawget", "rawlen", "rawset", "require", "select", "setfenv",
    "setmetatable", "string", "table", "tonumber", "tostring", "type", "unpack", "xpcall", "bit", "jit", "arg",
    "ngx", "ndk",
}
DANGEROUS = [
    (re.compile(r"\bos\.execute\s*\("), "os.execute runs a shell; never inside the WAF"),
    (re.compile(r"\bio\.popen\s*\("), "io.popen runs a shell; never inside the WAF"),
    (re.compile(r"\bngx\.location\.capture\w*\s*\(.*\bngx\.var\."), "subrequest built from request variables"),
]
# Globals that load code at runtime; detected from bytecode so a local named `load` is not flagged.
CODE_LOADERS = {"load", "loadstring", "loadfile", "dofile"}
LISTING = re.compile(r"^\s*\d+\s+\[(\d+)\]\s+(SETGLOBAL|GETGLOBAL)\s+.*;\s*(\S+)")


def _syntax_tool() -> list[str] | None:
    for cand in ("luac5.1", "luac"):
        if which(cand):
            return [cand, "-p"]
    if which("luajit"):
        return ["luajit", "-b"]
    return None


def check_file(path: Path, rep: Report, extra_globals: set[str]) -> None:
    rel = str(path)
    text = read_text(path)
    tool = _syntax_tool()
    if tool is None:
        rep.notes.append("no luac/luajit found: syntax and global checks skipped")
    else:
        argv = [*tool, str(path)] + (["/dev/null"] if tool[0] == "luajit" else [])
        proc = run(argv, timeout=30)
        if proc.returncode != 0:
            rep.add("syntax", "critical", proc.stderr.strip().splitlines()[-1][:300] if proc.stderr else "syntax error", rel)
            return
        if tool[0].startswith("luac"):
            listing = run([tool[0], "-l", "-p", str(path)], timeout=30).stdout
            for line in listing.splitlines():
                m = LISTING.match(line)
                if not m:
                    continue
                lineno, op, name = m.group(1), m.group(2), m.group(3)
                if op == "SETGLOBAL":
                    rep.add("global-write", "high", f"assignment to global '{name}' (use local; globals leak across requests)",
                            f"{rel}:{lineno}")
                elif name in CODE_LOADERS:
                    rep.add("dangerous-call", "high", f"global {name}() loads code at runtime; rules must be data",
                            f"{rel}:{lineno}")
                elif name not in STD_GLOBALS and name not in extra_globals:
                    rep.add("unknown-global", "medium", f"read of undefined global '{name}' (typo or missing local?)",
                            f"{rel}:{lineno}")
    for no, line in enumerate(text.splitlines(), 1):
        code = line.split("--", 1)[0]
        for pattern, why in DANGEROUS:
            if pattern.search(code):
                rep.add("dangerous-call", "high", why, f"{rel}:{no}")


def register(sub: argparse._SubParsersAction) -> None:
    from ..cli import add_output_args

    p = sub.add_parser("lua", help="Lua / OpenResty code checks")
    lsub = p.add_subparsers(dest="lua_cmd", required=True)
    q = lsub.add_parser("check", help="syntax, globals and dangerous calls")
    q.add_argument("paths", nargs="+", help="files or directories (searched for *.lua)")
    q.add_argument("--globals", default="", help="comma-separated extra allowed globals")
    add_output_args(q)
    q.set_defaults(func=cmd_check)


def collect(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for p in paths:
        path = resolve_input(p)
        files.extend(sorted(path.rglob("*.lua")) if path.is_dir() else [path])
    if not files:
        raise AieError("no .lua files found")
    return files


def cmd_check(a: argparse.Namespace) -> int:
    extra = {g.strip() for g in a.globals.split(",") if g.strip()}
    files = collect(a.paths)
    rep = Report("lua check", f"{len(files)} file(s)")
    for f in files:
        check_file(f, rep, extra)
    rep.data["files"] = [str(f) for f in files]
    emit(rep.render(a.format))
    return 1 if rep.failed(a.fail_on) else 0
