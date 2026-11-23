"""Daily cost log (state/_costs.jsonl) and the spending bands the runner enforces."""

from __future__ import annotations

import json
import math
import sys
from datetime import date, datetime
from pathlib import Path

_LOWER = {"high": "medium", "medium": "low", "low": "low"}


def record(costs_path: Path, *, key: str, step: str, model: str, effort, cost_usd: float, now: datetime,
           extra: dict | None = None) -> None:
    """One line per call. `extra` adds route, usage and outcome fields; spent_today reads only date and cost_usd,
    so old lines without them still count."""
    line = {"at": now.isoformat(timespec="seconds"), "date": now.date().isoformat(), "key": key,
            "step": step, "model": model, "effort": effort, "cost_usd": round(cost_usd, 4), **(extra or {})}
    with open(costs_path, "a") as fh:
        fh.write(json.dumps(line) + "\n")


def spent_today(costs_path: Path, today: date) -> float:
    if not Path(costs_path).is_file():
        return 0.0
    total = 0.0
    for n, raw in enumerate(Path(costs_path).read_text(errors="replace").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
            if not isinstance(entry, dict):
                raise ValueError("not an object")
            if entry.get("date") != today.isoformat():
                continue
            cost = entry.get("cost_usd", 0)
            if isinstance(cost, bool) or not isinstance(cost, (int, float)):
                raise ValueError("cost_usd is not a number")
            cost_float = float(cost)
            if not math.isfinite(cost_float) or cost_float < 0:
                raise ValueError("cost_usd is NaN, infinite, or negative")
        except ValueError as exc:
            print(f"warning: skipping corrupt cost-log line {n} in {costs_path}: {exc}", file=sys.stderr)
            continue
        total += float(cost)
    return round(total, 4)


def band(spent: float, cap: float) -> str:
    share = spent / cap if cap else 1.0
    if share < 0.5:
        return "normal"
    if share < 0.75:
        return "lower_effort"
    if share < 0.9:
        return "no_new_investigations"
    return "blocked"


def lower(effort: str) -> str:
    return _LOWER.get(effort, effort)
