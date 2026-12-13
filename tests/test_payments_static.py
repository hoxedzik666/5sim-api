"""Static checks of the payment code (docs/superpowers/specs/xmr/01-backend-data-model-and-services.md §6.9).

Money is `int` piconero or `Decimal`; a binary float anywhere on the path from a price to an invoice amount
can undercharge by one piconero, so the payment modules may not use one at all. The second test of 01 §6.9
(`test_payment_code_has_no_bare_commit_outside_allowlist`) arrives with task 4.5.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAYMENT_DIR = ROOT / "app" / "services" / "payments"
EXTRA_FILES = [ROOT / "app" / "services" / "orders.py"]


def payment_files() -> list[Path]:
    files = sorted(PAYMENT_DIR.rglob("*.py"))
    files += [f for f in EXTRA_FILES if f.exists()]
    return files


def float_violations(source: str, filename: str) -> list[str]:
    """Every forbidden construct in `source` as `file:line: what`."""
    tree = ast.parse(source, filename=filename)
    json_loads_names: set[str] = set()  # `from json import loads [as x]`
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "json":
            json_loads_names |= {alias.asname or alias.name for alias in node.names if alias.name == "loads"}
    found: list[str] = []

    def add(node: ast.AST, what: str) -> None:
        found.append(f"{filename}:{getattr(node, 'lineno', 0)}: {what}")

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, (float, complex)):
            add(node, f"float literal {node.value!r}")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "float":
                add(node, "float(...) call")
            is_json_loads = (
                (isinstance(func, ast.Attribute) and func.attr == "loads"
                 and isinstance(func.value, ast.Name) and func.value.id == "json")
                or (isinstance(func, ast.Name) and func.id in json_loads_names))
            if is_json_loads and not any(kw.arg == "parse_float" for kw in node.keywords):
                add(node, "json.loads without parse_float=")
        elif isinstance(node, ast.Import):
            if any(alias.name == "math" or alias.name.startswith("math.") for alias in node.names):
                add(node, "import math")
        elif isinstance(node, ast.ImportFrom) and node.module == "math":
            add(node, "from math import ...")
    return found


def test_no_float_in_payment_code():
    files = payment_files()
    assert PAYMENT_DIR / "policy.py" in files, "the check must cover the payment package"
    violations: list[str] = []
    for path in files:
        violations += float_violations(path.read_text(encoding="utf-8"), str(path.relative_to(ROOT)))
    assert not violations, "float in payment code:\n" + "\n".join(violations)


def test_float_checker_catches_each_forbidden_construct():
    """The check above is only worth something if it really finds what it forbids."""
    bad = (
        "import json\n"
        "import math\n"
        "from math import ceil\n"
        "from json import loads as jl\n"
        "x = 1.5\n"
        "y = float('2')\n"
        "z = json.loads('{}')\n"
        "w = jl('{}')\n"
        "ok = json.loads('{}', parse_float=str)\n"
    )
    found = float_violations(bad, "bad.py")
    assert sorted(line.split(":")[1] for line in found) == ["2", "3", "5", "6", "7", "8"]
    assert any("import math" in f for f in found)
    assert any("from math" in f for f in found)
    assert any("float literal" in f for f in found)
    assert any("float(...)" in f for f in found)
    assert sum("json.loads" in f for f in found) == 2  # json.loads and the aliased loads, not the parse_float one
    assert float_violations("from decimal import Decimal\nx = Decimal('1.5') * 2\n", "good.py") == []
