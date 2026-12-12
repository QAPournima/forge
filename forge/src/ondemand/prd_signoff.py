"""Compare every AC id on the approved spec with MRs and QA outcomes."""

from __future__ import annotations

import re


def cross_verify(ai_spec: dict, mrs: list[dict], scenarios: list[dict]) -> dict:
    spec = (ai_spec or {}).get("ai_execution_spec") or {}
    criteria = list(spec.get("acceptance_criteria") or [])
    rows = []
    missing = []
    for item in criteria:
        ac_id = str(item.get("id") or "")
        rule = str(item.get("description") or "")
        mr = next((entry for entry in mrs if ac_id in (entry.get("acceptance_criteria_ids") or [])), None)
        scenario = next((entry for entry in scenarios if ac_id == entry.get("ac_id") or ac_id in (entry.get("ac_ids") or [])), None)
        passed = bool(mr) and bool(scenario) and scenario.get("status") == "passed"
        if not passed:
            missing.append(ac_id)
        rows.append({
            "ac_id": ac_id,
            "rule": rule,
            "mr": (mr or {}).get("mr_url") or (mr or {}).get("ticket_key") or "—",
            "scenario": (scenario or {}).get("name") or "—",
            "result": "PASS" if passed else "FAIL",
        })
    return {
        "verdict": "VERIFIED" if criteria and not missing else "INCOMPLETE",
        "missing": missing,
        "rows": rows,
    }


def apply_signoff(body: str, result: dict) -> str:
    """Write the matrix and verdict into the human zone. The AI spec is left as approved."""
    matrix = "\n".join(
        f"| {row['ac_id']} | {row['rule']} | {row['mr']} | {row['scenario']} | {row['result']} |"
        for row in result.get("rows") or []
    ) or "| — | No criteria | — | — | FAIL |"
    updated = re.sub(
        r"(\*\*Status\*\* \| `)[^`]+(`)",
        lambda match: f"{match.group(1)}{result['verdict']}{match.group(2)}",
        body,
        count=1,
    )
    updated = re.sub(r"\| — \| Pending sign-off \| — \| — \| — \|", matrix, updated, count=1)
    updated = re.sub(
        r"(\*\*Final Sign-Off Verdict:\*\* `)[^`]+(`)",
        lambda match: f"{match.group(1)}{result['verdict']}{match.group(2)}",
        updated,
        count=1,
    )
    return updated


def signoff_text(result: dict, qh_id: str = "") -> str:
    if result.get("verdict") == "VERIFIED":
        where = f" for {qh_id}" if qh_id else ""
        return f"PRD sign-off is VERIFIED{where}. Every acceptance criterion has a ticket MR and a passing check."
    missing = ", ".join(result.get("missing") or []) or "none listed"
    return f"PRD sign-off is INCOMPLETE. Unverified: {missing}."
