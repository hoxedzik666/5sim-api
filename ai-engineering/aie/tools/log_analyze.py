"""``aie logs analyze``: summarize nginx/OpenResty access and error logs (JSON or combined format).

Access logs: status mix, top paths (no query strings), 5xx and slow requests, upstream failures.
Error logs: levels, Lua runtime errors, upstream timeouts/refusals, WAF evaluation errors, WAF events.
Output is redacted; query strings are stripped before anything is shown.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter

from ..common import AieError, Report, emit, redact, resolve_input

COMBINED = re.compile(r'^(?P<ip>\S+) \S+ \S+ \[(?P<ts>[^\]]+)\] "(?P<method>[A-Z]+) (?P<path>\S+)[^"]*" (?P<status>\d{3}) (?P<bytes>\d+|-)')
ERROR = re.compile(r"^\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2} \[(?P<level>\w+)\]")
ERROR_SIGNS = [
    ("lua-runtime-error", "high", re.compile(r"runtime error|lua entry thread aborted")),
    ("waf-evaluation-error", "high", re.compile(r"waf: evaluation error|waf: ruleset not loaded")),
    ("upstream-timeout", "medium", re.compile(r"upstream timed out")),
    ("upstream-refused", "medium", re.compile(r"connect\(\) failed|no live upstreams")),
    ("shared-dict-full", "medium", re.compile(r"no memory|lua_shared_dict.*full")),
    ("worker-crash", "critical", re.compile(r"worker process \d+ exited on signal")),
]


DELIVERY_TOKEN = re.compile(r"^/d/[^/]+")


def _path(p: str) -> str:
    """Path without query string; Delivery Hub link tokens (/d/<token>) masked."""
    return DELIVERY_TOKEN.sub("/d/[REDACTED]", p.split("?", 1)[0])[:200]


def analyze(lines, kind: str, slow: float) -> Report:
    rep = Report("logs analyze", kind)
    status, paths, levels, signs = Counter(), Counter(), Counter(), Counter()
    five, slow_n, total, unparsed, waf_events = Counter(), 0, 0, 0, 0
    examples: dict[str, str] = {}
    for line in lines:
        line = line.rstrip("\n")
        if not line.strip():
            continue
        total += 1
        if kind in ("auto", "access-json") and line.lstrip().startswith("{"):
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                unparsed += 1
                continue
            if not isinstance(r, dict):
                unparsed += 1
                continue
            try:
                st = int(r.get("status", 0) or 0)
            except (TypeError, ValueError, OverflowError):
                unparsed += 1
                continue
            status[st // 100 * 100] += 1
            p = _path(str(r.get("path", r.get("uri", "?"))))
            paths[p] += 1
            if st >= 500:
                five[p] += 1
            try:
                if float(r.get("rt", 0) or 0) >= slow:
                    slow_n += 1
            except (TypeError, ValueError, OverflowError):
                pass
            continue
        m = COMBINED.match(line)
        if m and kind in ("auto", "combined"):
            st = int(m.group("status"))
            status[st // 100 * 100] += 1
            p = _path(m.group("path"))
            paths[p] += 1
            if st >= 500:
                five[p] += 1
            continue
        e = ERROR.match(line)
        if e and kind in ("auto", "error"):
            levels[e.group("level")] += 1
            if "waf_event " in line:
                waf_events += 1
            for rule, _sev, pattern in ERROR_SIGNS:
                if pattern.search(line):
                    signs[rule] += 1
                    examples.setdefault(rule, redact(line)[:300])
            continue
        unparsed += 1
    for rule, sev, _ in ERROR_SIGNS:
        if signs[rule]:
            rep.add(rule, sev, f"{signs[rule]} line(s), e.g. {examples[rule]}")
    requests = sum(status.values())
    if requests and status[500] / requests > 0.05:
        rep.add("high-5xx-rate", "high", f"{status[500]} of {requests} requests returned 5xx",
                hint="top: " + ", ".join(f"{p} x{n}" for p, n in five.most_common(5)))
    if slow_n:
        rep.add("slow-requests", "low", f"{slow_n} request(s) slower than {slow}s")
    if unparsed and unparsed == total:
        raise AieError("no line matched the access (JSON/combined) or error log formats")
    rep.data.update({"lines": total, "unparsed": unparsed, "status": {str(k): v for k, v in sorted(status.items())},
                     "top_paths": paths.most_common(10), "levels": dict(levels), "waf_events": waf_events})
    if requests:
        rep.notes.append(f"{requests} requests; status {dict(sorted(status.items()))}")
        rep.notes.append("top paths: " + ", ".join(f"{p} x{n}" for p, n in paths.most_common(5)))
    if levels:
        rep.notes.append(f"error log levels {dict(levels)}; WAF events {waf_events} (see `aie waf events`)")
    return rep


def register(sub: argparse._SubParsersAction) -> None:
    from ..cli import add_output_args

    p = sub.add_parser("logs", help="log analysis")
    lsub = p.add_subparsers(dest="logs_cmd", required=True)
    q = lsub.add_parser("analyze", help="summarize nginx/OpenResty access or error logs")
    q.add_argument("file")
    q.add_argument("--kind", choices=("auto", "access-json", "combined", "error"), default="auto")
    q.add_argument("--slow", type=float, default=1.0, help="slow request threshold in seconds (default 1.0)")
    q.add_argument("--allow-outside", action="store_true", help="allow log files outside the repository")
    add_output_args(q)
    q.set_defaults(func=cmd_analyze)


def cmd_analyze(a: argparse.Namespace) -> int:
    path = resolve_input(a.file, allow_outside=a.allow_outside)
    if a.slow <= 0:
        raise AieError("--slow must be positive")
    with path.open(encoding="utf-8", errors="replace") as fh:
        rep = analyze(fh, a.kind, a.slow)
    rep.target = f"{path} ({a.kind})"
    emit(rep.render(a.format))
    return 1 if rep.failed(a.fail_on) else 0
