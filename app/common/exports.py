"""Helpers for user-downloadable exports."""
from typing import Any

# Leading characters that make spreadsheet apps evaluate a cell as a formula (CSV/formula injection).
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "|")


def csv_safe(value: Any) -> Any:
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value
