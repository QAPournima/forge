"""Run approved tickets in order. Each branch stacks on the previous ticket.

Nothing here talks to a git host. The MR URL is a local draft record.
"""

from __future__ import annotations

import re

RETRY_LIMIT = 5


def run_sequence(qh_id: str, tickets: list[dict], base_branch: str = "main",
                 verify=None, prd_url: str = "") -> dict:
    ordered = sorted(tickets, key=lambda item: int(item.get("order_index") or 0))
    parent = base_branch or "main"
    done = []
    check = verify or (lambda _ticket: True)
    for ticket in ordered:
        branch = f"forge/{qh_id}/{ticket['ticket_key']}"
        attempts = []
        passed = False
        error = ""
        for _attempt in range(RETRY_LIMIT):
            try:
                passed = bool(check(ticket))
                error = "" if passed else "verification_cmd failed"
            except Exception as exc:
                passed = False
                error = f"{type(exc).__name__}: {exc}"
            attempts.append(error or "passed")
            if passed:
                break
        record = {
            "ticket_key": ticket["ticket_key"],
            "order_index": ticket["order_index"],
            "branch": branch,
            "parent": parent,
            "mr_url": _draft(ticket["ticket_key"]),
            "prd_url": prd_url,
            "acceptance_criteria_ids": list(ticket.get("acceptance_criteria_ids") or []),
            "attempts": len(attempts),
            "passed": passed,
        }
        if not passed:
            return {
                "ok": False,
                "blocker": record | {"error": error},
                "tickets": done,
                "stopped_before": ticket["order_index"] + 1,
            }
        done.append(record)
        parent = branch
    return {"ok": True, "blocker": None, "tickets": done, "stopped_before": None}


def format_sequence(result: dict) -> str:
    lines = ["*Sequential MRs*"]
    for ticket in result.get("tickets") or []:
        lines.append(
            f"• [{ticket['order_index']}] `{ticket['branch']}` from `{ticket['parent']}` "
            f"→ {ticket['mr_url']}"
        )
    blocker = result.get("blocker")
    if blocker:
        nxt = result.get("stopped_before")
        lines.append(
            f"• Blocked on {blocker['ticket_key']} after {blocker['attempts']} tries. "
            f"Ticket {nxt} did not start. {blocker.get('error') or ''}"
        )
    return "\n".join(lines)


def _draft(ticket_key: str) -> str:
    number = re.sub(r"\D", "", ticket_key) or "1"
    return f"https://github.com/example/shop/pull/{number}"
