"""QualityHub validate, last AI step: classify pending AI-written rows, summarise failures, write ai_final.json.

Runs in its own process (it needs the LLM key; the test run never has it).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from ticket_ci import models
from ticket_ci.ai_run import UNCLEAR
from ticket_ci.budget import STAGE_CAPS, Budget, cap_from_env, part_from_env
from ticket_ci.generator import eligible
from ticket_ci.planner import _default_client, _estimate_input_tokens, _extract_json, _neutralise, _reply_text
from ticket_ci.qh_generate import part_rows

FAILED = "Failed (product bug)"
BUDGET_STATUS = "Skipped: AI budget reached"
BY_HAND = "By hand (limit)"
RUN_DIR = "run"  # the folder pytest gets as CANARY_OUT_DIR; control files live next to it
ERROR_MAX = 1500
CALL_TIMEOUT_S = 60
CLASSIFY_MAX_TOKENS = 300
SUMMARY_MAX_TOKENS = 600
RESULT_KINDS = ("app", "data", "external", "test")
CLASSIFY_PROMPT = (Path(__file__).parent / "prompts" / "classify.md").read_text(encoding="utf-8")
SUMMARY_PROMPT = (Path(__file__).parent / "prompts" / "summary.md").read_text(encoding="utf-8")


def limit_status(limit: dict) -> str:
    reason = str((limit or {}).get("reason") or "").strip()
    if (limit or {}).get("kind") == "data":
        return f"Skipped: Limitation to run with data – please provide the required test data for testing ({reason})"
    return f"Skipped: Won't be able to cover this validation due to a limitation not reachable by the QA AI agent ({reason})"


def _create(client):
    return getattr(client, "with_options", lambda **kw: client)(max_retries=0).messages.create


def _call(client, budget: Budget, stage: str, system: str, user: str, max_tokens: int, note: str) -> dict | None:
    """One model call; None when the budget refuses, the call fails or the reply is not JSON."""
    model = models.model_for(stage)
    est = models.cost(model, _estimate_input_tokens(system + user), max_tokens)
    if not budget.can_spend(stage, est, STAGE_CAPS[stage]):
        return None
    try:
        resp = _create(client)(model=model, max_tokens=max_tokens, system=system,
                               messages=[{"role": "user", "content": user}], timeout=CALL_TIMEOUT_S)
    except Exception:  # noqa: BLE001 -- a failed call leaves the row unclear
        return None
    budget.add(stage, model, models.cost(model, resp.usage.input_tokens, resp.usage.output_tokens), note)
    try:
        return _extract_json(_reply_text(resp))
    except ValueError:
        return None


def _errors(entry: dict) -> list[str]:
    return [_neutralise((a.get("error") or "")[:ERROR_MAX]) for a in entry.get("attempts") or []]


def classify(entry: dict, *, client, budget: Budget) -> dict:
    if entry.get("status") != "pending_verdict":
        return entry
    kind = entry.get("kind")
    errs = _errors(entry)
    user = (f"BEGIN_UNTRUSTED_ROW\nTitle: {_neutralise(entry.get('title'))}\nExpected: {_neutralise(entry.get('expected'))}\n"
            f"Where it failed: {'at the check' if kind == 'at_check' else 'before the check'}\n"
            + "".join(f"Attempt {n} error: {e}\n" for n, e in enumerate(errs, 1)) + "END_UNTRUSTED_ROW")
    reply = _call(client, budget, "classify", CLASSIFY_PROMPT, user, CLASSIFY_MAX_TOKENS, f"classify {entry.get('id')}")
    result = (reply or {}).get("result")
    reason = " ".join(str((reply or {}).get("reason") or "").split())
    if result == "wrong_result":
        attempts = entry.get("attempts") or []
        both_at_check = kind == "at_check" and len(attempts) >= 2 and all(a.get("reached") for a in attempts)
        entry["status"] = FAILED if both_at_check else UNCLEAR
    elif result == "blocked":
        k = (reply or {}).get("kind")
        entry["status"] = f"Skipped: {k if k in RESULT_KINDS else 'test'} – {reason or 'could not reach the check'}"
    else:
        entry["status"] = UNCLEAR
    return entry


def summarise(entries: list[dict], plan: dict, *, client, budget: Budget) -> dict | None:
    bad = [e for e in entries if e.get("status") in (FAILED, UNCLEAR)]
    if not bad:
        return None
    parts = plan.get("plan") or plan
    blocks = []
    for e in bad:
        evidence = _neutralise(json.dumps(e.get("evidence") or [], ensure_ascii=False))[:ERROR_MAX]
        errs = "".join(f"  error: {x}\n" for x in _errors(e))
        blocks.append(f"BEGIN_UNTRUSTED_ROW\n{_neutralise(e.get('id'))} [{e['status']}] {_neutralise(e.get('title'))}\n{errs}  evidence: {evidence}\nEND_UNTRUSTED_ROW")
    user = f"BEGIN_UNTRUSTED_HYPOTHESIS\n{_neutralise(parts.get('hypothesis'))}\nEND_UNTRUSTED_HYPOTHESIS\n\n" + "\n".join(blocks)
    reply = _call(client, budget, "summary", SUMMARY_PROMPT, user, SUMMARY_MAX_TOKENS, "summary")
    if not reply or not isinstance(reply.get("summary"), str):
        return None
    asked = reply.get("downgrade")
    asked = {x for x in asked if isinstance(x, str)} if isinstance(asked, list) else set()
    applied = []
    for e in bad:
        if e["status"] == FAILED and e.get("id") in asked:
            e["status"] = UNCLEAR
            applied.append(e["id"])
    return {"summary": reply["summary"], "downgrade": applied}


def _plan_rows(plan: dict) -> list[dict]:
    return list((plan.get("plan") or plan).get("scenarios") or [])


def _row(row: dict, status: str, how: str, reason: str = "") -> dict:
    out = {"id": row["id"], "title": row.get("title") or row["id"], "priority": row.get("priority") or "P3",
           "status": status, "how": how, "attempts": [], "evidence": []}
    if reason:
        out["reason"] = reason
    return out


def merge_rows(results: list[dict], generate: list[dict], plan: dict, part: int | None = None) -> list[dict]:
    rows = list(results)
    seen = {r["id"] for r in rows}
    meta = {s["id"]: s for s in _plan_rows(plan)}

    def add(row: dict) -> None:
        if row["id"] not in seen:
            seen.add(row["id"])
            rows.append(row)

    for g in generate:
        if g.get("status") in ("rejected", "skipped") and g.get("id") not in seen:
            m = meta.get(g["id"], {"id": g["id"]})
            status = (f"Skipped: test could not be written safely – {g.get('reason') or 'rejected'}"
                      if g["status"] == "rejected" else BUDGET_STATUS)
            add(_row(m, status, "AI-written test"))
    for g in generate:  # written but never run (the test process died, was stopped or hit its limit)
        if g.get("status") == "written" and g.get("id") not in seen:
            add(_row(meta.get(g["id"], {"id": g["id"]}), UNCLEAR, "AI-written test", "the AI test did not run"))
    for s in (part_rows(_plan_rows(plan), part) if part else [r for r in _plan_rows(plan) if eligible(r)]):
        add(_row(s, UNCLEAR, "AI-written test", "the AI test was not written"))  # generation never reached this row
    for s in _plan_rows(plan):
        if s.get("test") and not isinstance(s.get("limit"), dict):  # catalog rows are reported from their own results
            continue
        if isinstance(s.get("limit"), dict):
            add(_row(s, limit_status(s["limit"]), BY_HAND))
        elif s.get("category") == "signal":
            add(_row(s, "Skipped: backend signal check not automated yet", BY_HAND))
    return rows


def _read(path: Path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def main(argv: list[str], env=os.environ) -> int:
    exit_code = "--exit-code" in argv  # CI: a failed row fails the job
    argv = [a for a in argv if a != "--exit-code"]
    out, plan_path, gen_path = Path(argv[0]), Path(argv[1]), Path(argv[2])
    out.mkdir(parents=True, exist_ok=True)
    plan = _read(plan_path, {})
    generate = _read(gen_path, [])
    results = _read(out / RUN_DIR / "ai_results.json", [])  # the test run writes there; cost.json and ai_final.json stay in out
    budget = Budget.load(out / "cost.json", cap_from_env(env), part=part_from_env(env))
    pending = [e for e in results if e.get("status") == "pending_verdict"]
    summary = None
    if pending or any(e.get("status") in (FAILED, UNCLEAR) for e in results):
        try:
            client = _default_client(env)
        except Exception as exc:  # noqa: BLE001 -- no key or gateway: rows stay unclear, the run still reports
            print(f"No AI client: {exc}", file=sys.stderr)
            client = None
        meta = {s["id"]: s for s in _plan_rows(plan)}
        for e in pending:
            e.setdefault("expected", meta.get(e["id"], {}).get("expected"))
            classify(e, client=client, budget=budget)
        summary = summarise(results, plan, client=client, budget=budget)
    part = int(env.get("QH_AI_PART") or 0) or None
    rows = merge_rows(results, generate, plan, part)
    (out / "ai_final.json").write_text(
        json.dumps({"rows": rows, "summary": summary, "cost_usd": budget.spent}, indent=2), encoding="utf-8")
    if not (out / "cost.json").exists():
        budget._write()
    print(f"{len(rows)} AI rows, ${budget.spent:.2f} spent")
    return 1 if exit_code and any(r.get("status") == FAILED for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
