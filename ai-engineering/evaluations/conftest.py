"""Shared fixtures for the agent-system evaluation suite (run: python3 ai-engineering/bin/aie test evals)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

AIE_ROOT = Path(__file__).resolve().parents[1]
REPO = AIE_ROOT.parent
if str(AIE_ROOT) not in sys.path:
    sys.path.insert(0, str(AIE_ROOT))

from aie.canonical import load_system  # noqa: E402

AIE = [sys.executable, str(AIE_ROOT / "bin" / "aie")]


@pytest.fixture(scope="session")
def repo() -> Path:
    return REPO


@pytest.fixture(scope="session")
def system():
    s = load_system()
    assert not s.errors, s.errors
    return s


def run_aie(*args: str, env: dict[str, str] | None = None, cwd: Path | None = None,
            timeout: float = 120) -> subprocess.CompletedProcess[str]:
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    return subprocess.run([*AIE, *args], capture_output=True, text=True, cwd=cwd or REPO, env=full_env,  # noqa: S603
                          timeout=timeout, check=False)


@pytest.fixture(scope="session")
def aie():
    return run_aie


def frontmatter(text: str) -> tuple[dict, str]:
    import yaml

    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    assert m, "missing YAML frontmatter"
    return yaml.safe_load(m.group(1)), m.group(2)


def contract_commands() -> list[str]:
    import yaml

    data = yaml.safe_load((AIE_ROOT / "canonical" / "tool-contracts" / "tools.yaml").read_text(encoding="utf-8"))
    return [t["command"] for t in data["tools"]]
