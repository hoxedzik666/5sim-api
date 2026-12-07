"""``aie test``: run the WAF Lua unit tests, the agent-system evaluations, or both."""

from __future__ import annotations

import argparse
import sys

from ..common import AIE_ROOT, REPO_ROOT, AieError, emit, run, which

SUITES = ("lua", "evals", "all")


def run_lua() -> int:
    for cand in ("luajit", "lua5.1"):
        if which(cand):
            proc = run([cand, str(REPO_ROOT / "waf" / "tests" / "run.lua")], timeout=300)
            emit(f"$ {cand} waf/tests/run.lua\n{proc.stdout}{proc.stderr}")
            return 0 if proc.returncode == 0 else 1
    raise AieError("luajit or lua5.1 is required for the Lua tests")


def run_evals(extra: list[str]) -> int:
    proc = run([sys.executable, "-m", "pytest", "-q", str(AIE_ROOT / "evaluations"), *extra], timeout=1200,
               cwd=REPO_ROOT)
    emit(f"$ python -m pytest -q ai-engineering/evaluations\n{proc.stdout}{proc.stderr}")
    return 0 if proc.returncode == 0 else 1


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("test", help="run the Lua unit tests and/or the agent-system evaluations")
    p.add_argument("suite", choices=SUITES, nargs="?", default="all")
    p.add_argument("-k", help="pytest -k expression (evals only)")
    p.set_defaults(func=cmd_test)


def cmd_test(a: argparse.Namespace) -> int:
    rc = 0
    if a.suite in ("lua", "all"):
        rc |= run_lua()
    if a.suite in ("evals", "all"):
        rc |= run_evals(["-k", a.k] if a.k else [])
    return rc
