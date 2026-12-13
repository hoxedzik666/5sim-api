"""Shared helpers: errors, repository paths, safe file access and report output."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess  # nosec B404 - every call uses a fixed argv list, never a shell
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

AIE_ROOT = Path(__file__).resolve().parent.parent  # ai-engineering/
# Fixed on purpose (no environment override): the repository boundary and the Lua scripts aie runs
# (waf/tools, waf/tests) must not be redirectable by whoever invokes the tool.
REPO_ROOT = AIE_ROOT.parent.resolve()

MAX_INPUT_BYTES = 20 * 1024 * 1024  # refuse to load larger files into memory
SEVERITIES = ("critical", "high", "medium", "low", "info")


class AieError(Exception):
    """A user-facing error: bad input, missing file, refused operation. Exit code 2."""


@dataclass
class Finding:
    rule: str
    severity: str
    message: str
    location: str = ""
    hint: str = ""

    def __post_init__(self) -> None:
        if self.severity not in SEVERITIES:
            raise ValueError(f"unknown severity {self.severity!r}")


@dataclass
class Report:
    tool: str
    target: str
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)

    def add(self, rule: str, severity: str, message: str, location: str = "", hint: str = "") -> None:
        self.findings.append(Finding(rule, severity, message, location, hint))

    def worst(self) -> str | None:
        for sev in SEVERITIES:
            if any(f.severity == sev for f in self.findings):
                return sev
        return None

    def failed(self, fail_on: str = "high") -> bool:
        """True when a finding is at least as severe as ``fail_on``."""
        limit = SEVERITIES.index(fail_on)
        return any(SEVERITIES.index(f.severity) <= limit for f in self.findings)

    def to_dict(self) -> dict[str, Any]:
        return {"tool": self.tool, "target": self.target, "findings": [asdict(f) for f in self.findings],
                "notes": self.notes, "data": self.data}

    def render(self, fmt: str = "text") -> str:
        if fmt == "json":
            return json.dumps(self.to_dict(), indent=2, ensure_ascii=False, sort_keys=True)
        lines = [f"{self.tool}: {self.target}"]
        for f in sorted(self.findings, key=lambda x: SEVERITIES.index(x.severity)):
            loc = f" [{f.location}]" if f.location else ""
            lines.append(f"  {f.severity.upper():8} {f.rule}{loc}: {f.message}")
            if f.hint:
                lines.append(f"           hint: {f.hint}")
        if not self.findings:
            lines.append("  no findings")
        for note in self.notes:
            lines.append(f"  note: {note}")
        return "\n".join(lines)


def resolve_input(path: str | os.PathLike[str], *, must_exist: bool = True, allow_outside: bool = False) -> Path:
    """Resolve a user-supplied path. By default it must stay inside the repository."""
    if not str(path).strip():
        raise AieError("empty path")
    p = Path(path)
    if not p.is_absolute():
        p = Path.cwd() / p
    p = p.resolve()
    if is_sensitive_path(p):
        raise AieError(f"refusing to read {p.name!r} (sensitive): secrets and data files (.env, sessions/, backups/, dumps) are "
                       "never read by aie, even with --allow-outside")
    if not allow_outside and REPO_ROOT not in (p, *p.parents):
        raise AieError(f"path {p} is outside the repository; pass --allow-outside for authorized data")
    if must_exist and not p.exists():
        raise AieError(f"file not found: {p}")
    return p


SENSITIVE_NAME = re.compile(r"^(\.env(\..+)?|.*\.session(-journal)?|appdb_dump_.*\.sql)$")
SENSITIVE_DIRS = {"sessions", "backups"}
ALLOWED_ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template"}


def is_sensitive_path(p: Path) -> bool:
    """Project rule (AGENTS.md): .env, sessions/, backups/ and database dumps are never opened."""
    if p.name not in ALLOWED_ENV_TEMPLATES and SENSITIVE_NAME.match(p.name):
        return True
    try:
        rel_parts = p.relative_to(REPO_ROOT).parts
    except ValueError:
        rel_parts = p.parts
    return any(part in SENSITIVE_DIRS for part in rel_parts[:-1])


def read_text(path: Path) -> str:
    if is_sensitive_path(path.resolve()):
        raise AieError(f"refusing to read {path.name!r} (sensitive): secrets and data files are never read by aie")
    if not path.is_file():
        raise AieError(f"not a file: {path}")
    if path.stat().st_size > MAX_INPUT_BYTES:
        raise AieError(f"{path} is larger than {MAX_INPUT_BYTES} bytes")
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise AieError(f"{path} is not UTF-8 text: {exc}") from exc


def load_json(path: Path) -> Any:
    try:
        return json.loads(read_text(path))
    except json.JSONDecodeError as exc:
        raise AieError(f"{path}: invalid JSON at line {exc.lineno} column {exc.colno}: {exc.msg}") from exc


def load_yaml(path: Path) -> Any:
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - environment problem
        raise AieError("PyYAML is required: pip install -r ai-engineering/requirements.txt") from exc
    try:
        return yaml.safe_load(read_text(path))
    except yaml.YAMLError as exc:
        raise AieError(f"{path}: invalid YAML: {exc}") from exc


def which(binary: str) -> str | None:
    return shutil.which(binary)


def run(argv: Sequence[str], *, timeout: float = 60, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run a fixed argv (no shell). Raises AieError when the binary is missing or times out."""
    if not argv or not isinstance(argv[0], str):
        raise AieError("empty command")
    exe = which(argv[0])
    if exe is None:
        raise AieError(f"required binary not found on PATH: {argv[0]}")
    try:
        return subprocess.run([exe, *argv[1:]], capture_output=True, text=True, timeout=timeout,  # noqa: S603
                              cwd=cwd, check=False)
    except subprocess.TimeoutExpired as exc:
        raise AieError(f"{argv[0]} timed out after {timeout}s") from exc


_NOT_A_SECRET = r"(?!(?:\d+(?:\.\d+)?|true|false|null|\[REDACTED\])(?:[\s,}\]]|$))"
XMR_MIN_RUN = 90  # same value as M.XMR_MIN_RUN in waf/lua/waf/payload_cache.lua
_ENC_ROUTE_LETTER = {"64": "d", "44": "d", "6f": "o", "4f": "o"}
SECRET_PATTERNS = [
    # Header lines: everything after the header name.
    (re.compile(r"(?i)\b(authorization|proxy-authorization|cookie|set-cookie|x-api-key|api-key|x-auth-token)\s*:\s*\S.*"),
     r"\1: [REDACTED]"),
    # key=value / key: value / "key": "value" where the key contains a secret-ish word (SECRET_KEY,
    # TELEGRAM_BOT_TOKEN, POSTGRES_PASSWORD, access_token, api-key, FERNET_KEY, session_string ...).
    (re.compile(r"(?i)(?<![\w.-])(?!server[_-]tokens\b)([\w.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|fernet"
                r"|session|credential)[\w.-]*)([\"']?\s*[:=]\s*[\"']?)" + _NOT_A_SECRET + r"[^\s&\"',;]+"),
     r"\1\2[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY( BLOCK)?-----.*?-----END [A-Z ]*PRIVATE KEY( BLOCK)?-----", re.S),
     "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"(?i)\bbearer\s+(?!\[REDACTED\])[A-Za-z0-9._~+/=-]+"), "Bearer [REDACTED]"),
    (re.compile(r"\bbot\d{5,}:[A-Za-z0-9_-]{20,}"), "bot[REDACTED]"),            # Telegram bot API URLs
    (re.compile(r"(://[^:/@\s]+:)[^@\s/]+(@)"), r"\1[REDACTED]\2"),          # user:password@host DSNs
    # Bearer-token routes: Delivery Hub one-time links /d/<token> and XMR order links /o/<token> (spec 05
    # section 2.2), also percent-encoded ('/' as %2F, the letter as %64 %44 %6F %4F, each '%' optionally
    # followed by "25" repeats). Every match becomes "/d/[REDACTED]" or "/o/[REDACTED]"; the suffix after
    # the token (/claim, /cancel, /refund-address) is kept. Mirrors redact_token_routes in
    # waf/lua/waf/payload_cache.lua - keep both in sync (vectors: evaluations/tools/test_tools.py).
    (re.compile(r"(?:/|%(?:25)*+2[fF])(?:([dDoO])|%(?:25)*+(?:(6[4fF]|4[4fF])))(?:/|%(?:25)*+2[fF])[^/?#\s\"'<>]+"),
     lambda m: "/" + (m.group(1).lower() if m.group(1) else _ENC_ROUTE_LETTER[m.group(2).lower()]) + "/[REDACTED]"),
    # Monero addresses (95 or 106 base58 characters, spec 05 section 2.3): any ASCII alphanumeric run of
    # XMR_MIN_RUN+ characters, also after a lowercase transform. Mirrors XMR_RUN in payload_cache.lua.
    (re.compile(rf"(?<![A-Za-z0-9])[A-Za-z0-9]{{{XMR_MIN_RUN},}}"), "[REDACTED_XMR]"),
]


def redact(text: str) -> str:
    """Mask credentials before anything is printed (log lines, container logs, events)."""
    for pattern, repl in SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    return text


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def escape_control(text: str) -> str:
    """Show terminal control characters from logs or events as \\xNN so they cannot rewrite the terminal."""
    return _CONTROL.sub(lambda m: f"\\x{ord(m.group()):02x}", text)


def emit(text: str) -> None:
    """Every line aie prints goes through redact() and escape_control(): tools echo file content."""
    text = escape_control(redact(text))
    sys.stdout.write(text if text.endswith("\n") else text + "\n")
