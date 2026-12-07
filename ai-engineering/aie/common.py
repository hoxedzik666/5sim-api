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
REPO_ROOT = Path(os.environ.get("AIE_REPO_ROOT", AIE_ROOT.parent)).resolve()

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
    if not allow_outside and REPO_ROOT not in (p, *p.parents):
        raise AieError(f"path {p} is outside the repository; pass --allow-outside for authorized data")
    if must_exist and not p.exists():
        raise AieError(f"file not found: {p}")
    return p


def read_text(path: Path) -> str:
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


SECRET_PATTERNS = [
    (re.compile(r"(?i)\b(authorization|cookie|set-cookie|x-api-key|proxy-authorization)\s*[:=]\s*\S.*"), r"\1: [REDACTED]"),
    (re.compile(r"(?i)\b(password|passwd|secret|token|api_key|apikey|access_key)\s*[=:]\s*[^\s&\"',;]+"), r"\1=[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[REDACTED_PRIVATE_KEY]"),
]


def redact(text: str) -> str:
    """Mask credentials before anything is printed (log lines, container logs, events)."""
    for pattern, repl in SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def emit(text: str) -> None:
    sys.stdout.write(text if text.endswith("\n") else text + "\n")
