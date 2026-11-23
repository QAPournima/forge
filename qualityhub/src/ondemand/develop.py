"""Fix-first Slack flow: develop a ticket, open a merge request, then test it.

A failed test continues as the usual bug, fix, and retest. Nothing is pushed
to a live Git host.
"""

import re

from ondemand.bugfix import draft_url

TRIGGER = re.compile(r"^\s*/?qualityhub\s+develop\b(.*)$", re.IGNORECASE | re.DOTALL)
USAGE = "Usage: `qualityhub develop <ticket key>`"


def plan_post(ticket: str, summary: str) -> str:
    subject = summary or ticket
    return "\n".join([
        f"*Fix first for {ticket}*",
        "Develop the ticket, open a merge request, then test that change.",
        "",
        "*Plan*",
        f"• {subject}.",
        "• The change stays local until you approve the merge request.",
        "• After the MR, QualityHub can validate it. A failure can become a bug, a fix, and a retest.",
    ])


def change_post(ticket: str, note: str = "") -> str:
    adjusted = f"Adjusted for your note: {note}\n\n" if note else ""
    return (
        f"{adjusted}*Change for {ticket}*\n"
        "• Drafted from the plan. Nothing is pushed.\n"
        "• The next step opens the merge request after you approve."
    )


def mr_post(ticket: str, url: str) -> str:
    return (
        f"*Merge request*\n"
        f"• <{url}|{ticket}> is a local draft. It is not opened on a live git host.\n"
        "• Test these changes? Yes starts QualityHub validate. A failure continues to create bug, fix, and retest."
    )


def review_blocks(dev_id: int, step: str) -> list[dict]:
    value = str(dev_id)
    if step == "plan":
        ask = "Review this development plan. Approve to draft the change, Change to add details, or Skip."
        yes = "Approve plan"
    else:
        ask = "Review this change. Approve to open the merge request, Change to add details, or Skip."
        yes = "Approve change"
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": ask}},
        {"type": "actions", "elements": [
            _button("develop_yes", yes, value),
            _button("develop_change", "Change", value),
            _button("develop_skip", "Skip", value),
        ]},
    ]


def test_blocks(dev_id: int, ticket: str, url: str) -> list[dict]:
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": mr_post(ticket, url)}},
        {"type": "actions", "elements": [
            _button("develop_test", "Yes, run tests", str(dev_id)),
            _button("develop_no", "No thanks", str(dev_id)),
        ]},
    ]


def mr_for(ticket: str) -> str:
    """The draft pull request stored with a dummy ticket, or a local URL."""
    try:
        from ondemand.demo_sources import read as read_demo
        found = read_demo(ticket) or {}
    except Exception:
        found = {}
    url = (found.get("pull_request") or {}).get("url")
    if url:
        return str(url)
    return draft_url(ticket)


def _button(action: str, label: str, value: str) -> dict:
    return {
        "type": "button",
        "action_id": action,
        "value": value,
        "text": {"type": "plain_text", "text": label},
    }


ACTIONS = {"develop_yes", "develop_change", "develop_skip", "develop_test", "develop_no"}
REVIEW_STATUSES = ("plan", "change")
NOTE_STATUSES = {"plan": "note_plan", "change": "note_change"}
OPEN_STATUSES = ("plan", "change", "note_plan", "note_change", "offer_test")
