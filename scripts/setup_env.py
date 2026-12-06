#!/usr/bin/env python3
"""Create or complete .env from .env.example with freshly generated secrets (run BEFORE the first boot).

    python3 scripts/setup_env.py                       # production profile, ./.env from ./.env.example
    python3 scripts/setup_env.py --profile dev         # local dev (docker-compose.dev.yml)
    python3 scripts/setup_env.py --dry-run             # show what would change, write nothing

Rules:
  * Every existing non-empty value in .env is kept. Only empty or missing variables are filled.
  * Generated: FLASK_SECRET_KEY, APP_ENCRYPTION_KEY (a valid Fernet key), POSTGRES_PASSWORD and, for the
    production profile only, REDIS_PASSWORD.
  * Values are never printed: the report lists variable names only.
  * The file is written atomically with mode 0600; a symlinked .env is refused.

Standard library only, so it runs before the virtualenv or the containers exist.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import os
import re
import secrets
import stat
import sys
from collections.abc import Callable
from pathlib import Path

PROFILES = ("production", "dev")

_LINE_RE = re.compile(r"^(?P<prefix>\s*(?:export\s+)?)(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*=(?P<value>.*)$")


def _fernet_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


GENERATORS: dict[str, Callable[[], str]] = {
    "FLASK_SECRET_KEY": lambda: secrets.token_urlsafe(48),
    "APP_ENCRYPTION_KEY": _fernet_key,
    "POSTGRES_PASSWORD": lambda: secrets.token_urlsafe(32),
    "REDIS_PASSWORD": lambda: secrets.token_urlsafe(32),
}

ROTATION_WARNINGS = {
    "FLASK_SECRET_KEY": "rotating FLASK_SECRET_KEY signs everyone out and, without APP_ENCRYPTION_KEY, "
                        "makes stored secrets (integration tokens, authenticator seeds) unreadable",
    "APP_ENCRYPTION_KEY": "rotating APP_ENCRYPTION_KEY makes secrets encrypted with the old key unreadable "
                          "(add the new key and run `flask security rotate-encryption` instead)",
    "POSTGRES_PASSWORD": "rotating POSTGRES_PASSWORD on an existing database volume breaks the connection "
                         "(the volume keeps the old password)",
    "REDIS_PASSWORD": "rotating REDIS_PASSWORD on a running Redis breaks the connection until Redis restarts",
}

EPILOG = """profiles:
  production  fills REDIS_PASSWORD too: docker-compose.yml starts Redis with --requirepass and refuses
              to start without it. Also sets FLASK_ENV=production and FLASK_DEBUG=0 when empty.
  dev         leaves REDIS_PASSWORD empty: docker-compose.dev.yml runs Redis WITHOUT a password on
              127.0.0.1, and a password the server does not expect breaks the connection.

PANEL_PASSWORD is always left empty: create the first admin with the /setup wizard
(`flask setup code` prints the one-time code) or `flask users create-admin`.
"""


def _unquote(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    if " #" in value:  # inline comment after an unquoted value
        value = value.split(" #", 1)[0].rstrip()
    return value


def parse(lines: list[str]) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in lines:
        match = _LINE_RE.match(line.rstrip("\n"))
        if match and not line.lstrip().startswith("#"):
            values[match["key"]] = _unquote(match["value"])
    return values


def _read(path: Path) -> list[str] | None:
    if path.is_symlink():
        raise SystemExit(f"refusing to use {path}: it is a symlink")
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8").splitlines(keepends=True)


def plan(profile: str, env_lines: list[str] | None, example_lines: list[str],
         force: set[str]) -> tuple[list[str], dict[str, list[str]]]:
    """Return the new file lines and a report {"generated": [...], "kept": [...], "set": [...], "added": [...]}."""
    wanted: dict[str, Callable[[], str]] = {k: g for k, g in GENERATORS.items() if k != "REDIS_PASSWORD" or profile == "production"}
    defaults: dict[str, str] = {}
    if profile == "production":
        defaults = {"FLASK_ENV": "production", "FLASK_DEBUG": "0"}

    base = list(env_lines) if env_lines is not None else list(example_lines)
    report: dict[str, list[str]] = {"generated": [], "kept": [], "set": [], "added": []}

    # Variables in the example that the current .env lacks are appended (with the example's value).
    if env_lines is not None:
        present = set(parse(base))
        missing = [ln for ln in example_lines if (m := _LINE_RE.match(ln.rstrip("\n"))) and not ln.lstrip().startswith("#")
                   and m["key"] not in present]
        if missing:
            if base and not base[-1].endswith("\n"):
                base[-1] += "\n"
            base.append("\n# Added by scripts/setup_env.py from .env.example\n")
            base.extend(ln if ln.endswith("\n") else ln + "\n" for ln in missing)
            report["added"] = [m["key"] for ln in missing if (m := _LINE_RE.match(ln.rstrip("\n")))]

    out: list[str] = []
    seen: set[str] = set()
    for line in base:
        match = _LINE_RE.match(line.rstrip("\n"))
        if not match or line.lstrip().startswith("#"):
            out.append(line)
            continue
        key, current = match["key"], _unquote(match["value"])
        newline = "\n" if line.endswith("\n") else ""
        if key in seen:  # duplicate assignment: leave it as it is
            out.append(line)
            continue
        seen.add(key)
        if key in wanted and (not current or key in force):
            out.append(f"{match['prefix']}{key}={wanted[key]()}{newline}")
            report["generated"].append(key)
        elif key in defaults and not current:
            out.append(f"{match['prefix']}{key}={defaults[key]}{newline}")
            report["set"].append(key)
        else:
            if key in wanted:
                report["kept"].append(key)
            out.append(line)

    for key in wanted:  # neither in .env nor in the example
        if key not in seen:
            if out and not out[-1].endswith("\n"):
                out[-1] += "\n"
            out.append(f"{key}={wanted[key]()}\n")
            report["generated"].append(key)
    return out, report


def write_atomic(path: Path, lines: list[str]) -> None:
    if path.is_symlink():
        raise SystemExit(f"refusing to write {path}: it is a symlink")
    tmp = path.with_name(f".{path.name}.tmp-{secrets.token_hex(4)}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.writelines(lines)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def _gitignore_covers_env(root: Path) -> bool:
    gitignore = root / ".gitignore"
    if not gitignore.exists():
        return False
    entries = {ln.strip() for ln in gitignore.read_text(encoding="utf-8").splitlines()}
    return bool(entries & {".env", "/.env", ".env*"})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], epilog=EPILOG,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", choices=PROFILES, default="production")
    parser.add_argument("--env-file", default=".env", type=Path)
    parser.add_argument("--example", default=".env.example", type=Path)
    parser.add_argument("--dry-run", action="store_true", help="report what would change; write nothing")
    parser.add_argument("--force-key", action="append", default=[], metavar="NAME",
                        choices=sorted(GENERATORS), help="regenerate NAME even if it already has a value (repeatable)")
    args = parser.parse_args(argv)

    example_lines = _read(args.example)
    if example_lines is None:
        print(f"error: {args.example} not found", file=sys.stderr)
        return 2
    env_lines = _read(args.env_file)
    force = set(args.force_key)
    if args.profile == "dev" and "REDIS_PASSWORD" in force:
        print("error: --force-key REDIS_PASSWORD makes no sense with --profile dev (dev Redis has no password)",
              file=sys.stderr)
        return 2
    for key in sorted(force):
        if env_lines is not None and parse(env_lines).get(key):
            print(f"warning: {ROTATION_WARNINGS[key]}", file=sys.stderr)

    lines, report = plan(args.profile, env_lines, example_lines, force)
    verb = "would" if args.dry_run else "did"
    print(f"{args.env_file}: {'create' if env_lines is None else 'update'} (profile {args.profile}, {verb} write)")
    for label, title in (("generated", "generated"), ("set", "set to profile default"), ("kept", "kept existing value"),
                         ("added", "added from example")):
        if report[label]:
            print(f"  {title}: {', '.join(report[label])}")
    if not args.dry_run:
        write_atomic(args.env_file, lines)
        print("  written with mode 0600; values are not shown. Next: start the stack, then `flask setup code`.")
    root = args.env_file.resolve().parent
    if (root / ".git").exists() and not _gitignore_covers_env(root):
        print("warning: .env is not listed in .gitignore - add it before committing", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
