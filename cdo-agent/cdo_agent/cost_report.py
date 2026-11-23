"""Spend report from state/_costs.jsonl.

    .venv/bin/python -m cdo_agent.cost_report [--days N] [--costs PATH]
"""

from __future__ import annotations

import argparse
import json
import math
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _day(entry: dict) -> date | None:
    """The call's day: `date`, or the day part of `at`/`ts` (old lines may lack one of them)."""
    for field in ("date", "at", "ts"):
        raw = entry.get(field)
        if isinstance(raw, str):
            try:
                return datetime.fromisoformat(raw[:10]).date()
            except ValueError:
                continue
    return None


def _add(table: dict, name: str, cost: float) -> None:
    row = table.setdefault(name, {"cost": 0.0, "calls": 0})
    row["cost"] = round(row["cost"] + cost, 4)
    row["calls"] += 1


def summarise(costs_path: Path, days: int, today: date) -> dict:
    """Spend over the last `days` days (1 = today only). Lines that can't be read are counted in `skipped`."""
    report = {"days": days, "total": 0.0, "calls": 0, "skipped": 0, "by_step": {}, "by_model": {}, "by_ticket": {}}
    path = Path(costs_path)
    if not path.is_file():
        return report
    first = today - timedelta(days=days - 1)
    for raw in path.read_text(errors="replace").splitlines():
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
            cost = entry["cost_usd"]
            day = _day(entry)
            if isinstance(cost, bool) or not isinstance(cost, (int, float)) or not math.isfinite(cost) or cost < 0:
                raise ValueError("bad cost")
            if day is None:
                raise ValueError("no date")
        except (ValueError, KeyError, TypeError):
            report["skipped"] += 1
            continue
        if not first <= day <= today:
            continue
        cost = float(cost)
        report["total"] = round(report["total"] + cost, 4)
        report["calls"] += 1
        _add(report["by_step"], str(entry.get("step") or "unknown"), cost)
        _add(report["by_model"], str(entry.get("model") or "unknown"), cost)
        _add(report["by_ticket"], str(entry.get("key") or "unknown"), cost)
    return report


def _table(title: str, rows: dict) -> list[str]:
    lines = [f"{title}:"]
    for name, row in sorted(rows.items(), key=lambda kv: (-kv[1]["cost"], kv[0])):
        lines.append(f"  {name:<28} ${row['cost']:>8.2f}  {row['calls']:>4} calls")
    return lines if rows else [f"{title}: none"]


def render(r: dict) -> str:
    head = f"Claude spend, last {r['days']} day(s): ${r['total']:.2f} in {r['calls']} calls"
    if r["skipped"]:
        head += f" ({r['skipped']} unreadable lines skipped)"
    return "\n".join([head, "", *_table("By step", r["by_step"]), "", *_table("By model", r["by_model"]), "",
                      *_table("By ticket", r["by_ticket"])])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="messaging-cdo-agent: spend per step, model and ticket")
    parser.add_argument("--days", type=int, default=7, help="how many days back, today included (default 7)")
    parser.add_argument("--costs", default=str(ROOT / "state" / "_costs.jsonl"), help="cost log to read")
    args = parser.parse_args(argv)
    if args.days < 1:
        print("Error: --days must be 1 or more.")
        return 2
    print(render(summarise(Path(args.costs), args.days, date.today())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
