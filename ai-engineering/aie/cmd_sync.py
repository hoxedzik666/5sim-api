"""``aie sync`` / ``aie check`` / ``aie list``: canonical system -> native adapters."""

from __future__ import annotations

import argparse
import json

from .adapters import sync
from .canonical import load_system
from .common import emit


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("sync", help="render canonical agents and skills into .claude, .codex and .agents")
    p.add_argument("--adopt", action="store_true",
                   help="take over existing files not yet in the manifest (first migration only; review the diff)")
    p.add_argument("--force", action="store_true",
                   help="also overwrite or remove generated files that were edited by hand (their edits are lost)")
    p.set_defaults(func=cmd_sync)
    p = sub.add_parser("check", help="fail when adapters drift from the canonical source or it is invalid")
    p.set_defaults(func=cmd_check)
    p = sub.add_parser("list", help="list canonical agents, skills, workflows and adapter variants")
    p.add_argument("--format", choices=("text", "json"), default="text")
    p.set_defaults(func=cmd_list)


def _summary(res) -> str:
    return (f"written {len(res.written)}, unchanged {len(res.unchanged)}, removed {len(res.removed)}, "
            f"drift {len(res.drift)}, refused {len(res.refused)}")


def cmd_sync(args: argparse.Namespace) -> int:
    res = sync(adopt=args.adopt, force=args.force)
    for rel in res.written:
        emit(f"write   {rel}")
    for rel in res.removed:
        emit(f"remove  {rel}")
    for rel in res.refused:
        emit(f"REFUSED {rel}: hand-written (not generated: rename the canonical item or use --adopt) or hand-edited "
             "since the last sync (move the edit into the canonical source, then use --force)")
    emit(_summary(res))
    return 1 if res.refused else 0


def cmd_check(args: argparse.Namespace) -> int:
    system = load_system()
    if system.errors:
        for e in system.errors:
            emit(f"invalid: {e}")
        return 1
    res = sync(check=True, system=system)
    for rel in res.drift:
        emit(f"drift   {rel}")
    for rel in res.refused:
        emit(f"clash   {rel}: hand-written, or hand-edited since the last sync")
    for v in system.variants.values():
        emit(f"variant {v.id}: {v.status}")
    emit(_summary(res))
    return 1 if res.drift or res.refused else 0


def cmd_list(args: argparse.Namespace) -> int:
    system = load_system()
    data = {
        "agents": {a.name: {"domain": a.domain, "access": a.access, "skills": a.skills} for a in system.agents.values()},
        "skills": sorted(s.name for s in system.skills.values() if s.kind == "skill"),
        "workflows": sorted(s.name for s in system.skills.values() if s.kind == "workflow"),
        "variants": {v.id: v.status for v in system.variants.values()},
        "errors": system.errors,
    }
    if args.format == "json":
        emit(json.dumps(data, indent=2))
        return 0
    for name, a in data["agents"].items():
        emit(f"agent    {name:28} {a['domain']:13} {a['access']}")
    for s in data["skills"]:
        emit(f"skill    {s}")
    for w in data["workflows"]:
        emit(f"workflow {w}")
    for e in system.errors:
        emit(f"ERROR    {e}")
    return 1 if system.errors else 0
