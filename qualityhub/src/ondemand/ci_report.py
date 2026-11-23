"""Build the QualityHub report inside the qualityhub-run CI job.

python -m ondemand.ci_report <history dir> [plan file] [ai_final.json] [generate.json]   (QH_PLAN_JOB set for a validate run; QH_REQUEST_ID and optional QH_TITLE from the environment)
"""

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from ondemand import ai_rules
from ondemand.expectations import load_expectations
from ondemand.report_builder import ReportMeta, build_report
from ondemand.plan_report import build_plan_report
from ondemand.results import _parse


def _read(path: Path | None):
    try:
        return json.loads(path.read_text()) if path else None
    except (OSError, ValueError):
        return None


def _newest_run(history: Path) -> dict | None:
    entries = _read(history / "index.json")
    dated = [(when, e) for e in entries if (when := _parse(e.get("recorded_at")))] if isinstance(entries, list) else []
    return max(dated, key=lambda pair: pair[0])[1] if dated else None


def _record_ai_only_run(history: Path) -> dict:
    """A run with no catalog test records nothing itself; this entry lets QualityHub find the page."""
    entries = _read(history / "index.json")
    entries = entries if isinstance(entries, list) else []
    run = {"run_id": f"{os.environ.get('QH_REQUEST_ID', 'qh')}-ai", "recorded_at": datetime.now(timezone.utc).isoformat(),
           "total": 0, "passed": 0, "failed": 0, "skipped": 0, "duration_seconds": None}
    (history / run["run_id"]).mkdir(parents=True, exist_ok=True)
    (history / "index.json").write_text(json.dumps([*entries, run]))
    return run


UNCLEAR = "Unclear, needs a look"


def _fallback_ai_final(plan, out_dir: Path) -> dict:
    """The verdict step did not finish: every planned AI row stays on the page, unclear unless it already has a result."""
    body = (plan.get("plan") if isinstance(plan, dict) else None) or {}
    rows = ai_rules.ai_rows(body.get("scenarios") or [])
    part = os.environ.get("QH_AI_PART")
    if part in ("1", "2"):
        rows = ai_rules.split_ai_rows(rows)[int(part) - 1]
    results = _read(out_dir / "run" / "ai_results.json")
    done = {r.get("id"): r for r in results if isinstance(r, dict)} if isinstance(results, list) else {}
    final = []
    for r in rows:
        got = done.get(r.get("id")) or {}
        if str(got.get("status") or "").startswith(("Passed", "Skipped")):
            final.append(got)
        else:
            final.append({"id": r.get("id"), "title": r.get("title"), "priority": r.get("priority") or "P3",
                          "status": UNCLEAR, "how": "AI-written test", "reason": "AI verdict step did not finish",
                          "attempts": [], "evidence": []})
    cost = _read(out_dir / "cost.json")
    entries = cost.get("entries") if isinstance(cost, dict) else None
    spent = sum(e.get("usd") or 0 for e in entries if isinstance(e, dict)) if isinstance(entries, list) else 0
    return {"rows": final, "summary": None, "cost_usd": spent}


def main(argv: list[str]) -> int:
    history = Path(argv[0])
    ai_final = _read(Path(argv[2])) if len(argv) > 2 else None
    ai_final = ai_final if isinstance(ai_final, dict) else None
    if ai_final is None and len(argv) > 3 and isinstance(_read(Path(argv[3])), list) and os.environ.get("QH_PLAN_JOB"):
        ai_final = _fallback_ai_final(_read(Path(argv[1])), Path(argv[2]).parent)
    run = _newest_run(history)
    if run is None and os.environ.get("QH_PLAN_JOB") and ai_final:
        history.mkdir(parents=True, exist_ok=True)
        run = _record_ai_only_run(history)
    if run is None:
        print("No canary run recorded, no report built.")
        return 0
    meta = ReportMeta(public_id=os.environ.get("QH_REQUEST_ID", "QualityHub run"),
                      subtitle=os.environ.get("QH_TITLE", ""), generated_at=run.get("recorded_at"),
                      duration_seconds=run.get("duration_seconds"))
    if os.environ.get("QH_PLAN_JOB"):
        plan_file = Path(argv[1]) if len(argv) > 1 else None
        try:
            plan = json.loads(plan_file.read_text()) if plan_file else None
        except (FileNotFoundError, ValueError):
            plan = None
        run_dir = history / run["run_id"]
        index = build_plan_report(plan, run_dir, run_dir / "report", meta, plan_missing=plan is None,
                                  ai_final=ai_final, ai_dir=Path(argv[2]).parent if ai_final else None)
        print(f"QualityHub plan report: {index}")
        return 0
    index = build_report(history / run["run_id"], meta, load_expectations(), None)
    print(f"QualityHub report: {index}" if index else "No results.json, no report built.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
