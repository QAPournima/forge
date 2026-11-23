"""QualityHub validate, step 2: write one scenario function per planned row.

Reads plan.json (and context.json, cost.json) next to it, writes <out_dir>/generated/*.py, generate.json and cost.json.
Runs in its own process: it is the only step that needs the LLM key, so the test run never sees it.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
from pathlib import Path

from ticket_ci import generator
from ticket_ci.budget import Budget, cap_from_env, part_from_env


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def part_rows(rows: list[dict], part: int) -> list[dict]:
    """The eligible rows of one run: P1 first, part 1 takes the larger half."""
    ordered = sorted((r for r in rows if isinstance(r, dict) and generator.eligible(r)),
                     key=lambda r: str(r.get("priority") or "P3"))
    cut = math.ceil(len(ordered) / 2)
    return ordered[:cut] if part == 1 else ordered[cut:]


def part_plan(body: dict, part: int) -> dict:
    """One part of a split run: its half of the rows, and every setup check (each part gates its own rows)."""
    return {"scenarios": part_rows(body.get("scenarios") or [], part), "setup": body.get("setup") or []}


def main(argv: list[str], env=os.environ) -> int:
    parser = argparse.ArgumentParser(prog="ticket_ci.qh_generate")
    parser.add_argument("plan")
    parser.add_argument("out")
    parser.add_argument("--part", type=int, choices=(1, 2))
    args = parser.parse_args(argv)
    plan_path, out = Path(args.plan), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    plan = _read_json(plan_path)
    context = _read_json(plan_path.with_name("context.json"))
    cost_path = plan_path.with_name("cost.json")
    budget = Budget.load(cost_path, cap_from_env(env), part=args.part or part_from_env(env))
    if args.part:
        body = plan.get("plan") if "scenarios" not in plan and isinstance(plan.get("plan"), dict) else plan
        plan = part_plan(body, args.part)
    results = generator.generate_scenarios(plan, context, out_dir=out, budget=budget, env=env)
    (out / "generate.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    if not cost_path.exists():
        budget._write()
    if cost_path.resolve() != (out / "cost.json").resolve():
        shutil.copyfile(cost_path, out / "cost.json")
    count = lambda status: sum(1 for r in results if r["status"] == status)  # noqa: E731
    print(f"Generated {count('written')}, rejected {count('rejected')}, skipped {count('skipped')}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
