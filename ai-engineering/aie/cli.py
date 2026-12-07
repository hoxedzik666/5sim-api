"""Command-line entry point. Each tool module exposes ``register(subparsers)``.

Exit codes: 0 ok, 1 findings at or above --fail-on / failed check, 2 usage or input error.
"""

from __future__ import annotations

import argparse
import importlib
import sys

from .common import AieError, escape_control, redact

MODULES = [
    "aie.cmd_sync",
    "aie.tools.docker_cli",
    "aie.tools.compose_audit",
    "aie.tools.dockerfile_audit",
    "aie.tools.nginx_lint",
    "aie.tools.lua_check",
    "aie.tools.waf_cli",
    "aie.tools.log_analyze",
    "aie.tools.diagnostics",
    "aie.tools.config_audit",
    "aie.tools.testing",
    "aie.tools.bench",
]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="aie", description="Project AI-engineering toolkit (agents, skills, safe tools)")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    for name in MODULES:
        importlib.import_module(name).register(sub)
    return parser


def add_output_args(p: argparse.ArgumentParser, *, fail_on: bool = True) -> None:
    p.add_argument("--format", choices=("text", "json"), default="text", help="output format (default text)")
    if fail_on:
        p.add_argument("--fail-on", choices=("critical", "high", "medium", "low", "info"), default="high",
                       help="exit 1 when a finding is at least this severe (default high)")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except AieError as exc:
        sys.stderr.write(escape_control(redact(f"aie: error: {exc}")) + "\n")
        return 2
    except KeyboardInterrupt:  # pragma: no cover
        return 130
