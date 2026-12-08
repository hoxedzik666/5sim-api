"""Rendering helpers for attacker-controlled text (INFRA_V2 6.7)."""

from __future__ import annotations

import re

_UNSAFE_CHARS = re.compile("[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


def inert(value: object) -> str:
    """C0/C1 controls, bidi overrides and zero-width characters become visible \\uXXXX escapes.

    Returns a plain str, so Jinja autoescaping still applies afterwards (never mark it safe).
    """
    text = "" if value is None else str(value)
    return _UNSAFE_CHARS.sub(lambda m: f"\\u{ord(m.group()):04x}", text)
