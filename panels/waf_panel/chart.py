"""Server-rendered stacked bar chart, traffic by action (infra/panels/design-system.md section 4; pure).

Series order is fixed (allow, log, deceive). Each segment is the full bar width (hover target) with
an SVG <title>; the top segment has a 4 px rounded top; 2 px gaps between segments and bars; one
axis; direct labels on the last bar. The template prints the shapes; nothing here is user input.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

SERIES = ("allow", "log", "deceive")
WIDTH, HEIGHT = 790, 240
X0, X1, Y_TOP, Y_BASE = 48.0, 716.0, 12.0, 212.0
GAP_SEG, GAP_BAR, RADIUS = 2.0, 10.0, 4.0


@dataclass(frozen=True)
class Shape:
    kind: str  # rect | path
    series: str
    x: float = 0
    y: float = 0
    w: float = 0
    h: float = 0
    d: str = ""
    title: str = ""


def nice_max(value: float) -> tuple[float, float]:
    """(axis max, step) with 4 intervals of 1/2/2.5/5 x 10^k."""
    if value <= 0:
        return 4.0, 1.0
    raw = value / 4
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            step = m * mag
            return step * 4, step
    return value, value / 4


def _fmt(n: int) -> str:
    return f"{n:,}"


def _tick(v: float) -> str:
    if v >= 1000:
        k = v / 1000
        return f"{k:g}k"
    return f"{v:g}"


def build(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """rows: [{"label": "08", "hour": "08:00", "allow": n, "log": n, "deceive": n}] oldest first."""
    n = max(len(rows), 1)
    totals = [sum(int(r.get(s, 0)) for s in SERIES) for r in rows]
    top, step = nice_max(max(totals, default=0))
    scale = (Y_BASE - Y_TOP) / top
    slot = (X1 - X0) / n
    bar_w = max(slot - GAP_BAR, 2.0)
    grid = [{"y": round(Y_BASE - i * step * scale, 1), "label": _tick(i * step)} for i in range(5)]
    shapes: list[Shape] = []
    labels = []
    direct = []
    for i, r in enumerate(rows):
        x = round(X0 + i * slot + GAP_BAR / 2, 1)
        total = totals[i]
        y = Y_BASE
        present = [s for s in SERIES if int(r.get(s, 0)) > 0]
        for s in SERIES:
            v = int(r.get(s, 0))
            if v <= 0:
                continue
            h = max(v * scale, 1.0)
            y_top = y - h
            share = f"{100 * v / total:.1f}%" if total else "0%"
            title = f"{r['hour']} · {s}: {_fmt(v)} ({share})"
            if s == present[-1]:
                rr = min(RADIUS, h, bar_w / 2)
                d = (f"M{x},{y:.1f} L{x},{y_top + rr:.1f} Q{x},{y_top:.1f} {x + rr:.1f},{y_top:.1f} "
                     f"L{x + bar_w - rr:.1f},{y_top:.1f} Q{x + bar_w:.1f},{y_top:.1f} {x + bar_w:.1f},{y_top + rr:.1f} "
                     f"L{x + bar_w:.1f},{y:.1f} Z")
                shapes.append(Shape("path", s, d=d, title=title))
            else:
                shapes.append(Shape("rect", s, x=x, y=round(y_top, 1), w=round(bar_w, 1), h=round(h, 1), title=title))
            if i == len(rows) - 1:
                direct.append({"x": round(x + bar_w + 4, 1), "y": round(y - h / 2, 1), "text": s})
            y = y_top - GAP_SEG
        if n <= 12 or i % 2 == 0:
            labels.append({"x": round(x + bar_w / 2, 1), "text": r["label"]})
    table = [{**r, "total": totals[i]} for i, r in enumerate(rows)]
    return {"width": WIDTH, "height": HEIGHT, "x0": X0, "x1": X1, "grid": grid, "shapes": shapes,
            "labels": labels, "direct": direct, "table": table, "empty": not any(totals)}
