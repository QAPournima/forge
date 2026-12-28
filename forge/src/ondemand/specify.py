"""Specification-first Slack flow.

A specification becomes a PRD, then tickets, then code and a pull request.
QA runs on that change. A bug is fixed and the loop runs again. The platform
orchestrates those agents. Nothing is pushed to a live git host.
"""

import re

import yaml

from ondemand.bugfix import draft_url

TRIGGER = re.compile(r"^\s*/?qualityhub\s+specify\b(.*)$", re.IGNORECASE | re.DOTALL)
USAGE = "Usage: `qualityhub specify <specification>`"


def _marker_in(text: str, marker: str) -> bool:
    """True when the key or title is a whole phrase, not a prefix of a longer key."""
    marker = marker.strip().lower()
    if not marker:
        return False
    return re.search(rf"(?<![a-z0-9]){re.escape(marker)}(?![a-z0-9])", text) is not None


def lookup(text: str) -> dict | None:
    """A demo specification whose key or title appears in the message."""
    from ondemand.demo_sources import DUMMY_DIR

    if not text or not DUMMY_DIR.is_dir():
        return None
    lowered = text.lower()
    for path in sorted(DUMMY_DIR.glob("SPEC-*.yaml")):
        raw = yaml.safe_load(path.read_text()) or {}
        if raw.get("kind") != "specification":
            continue
        markers = [str(raw.get("key") or ""), str(raw.get("title") or "")]
        if any(_marker_in(lowered, marker) for marker in markers):
            tickets = raw.get("tickets") or []
            return {
                "key": str(raw.get("key") or ""),
                "title": str(raw.get("title") or ""),
                "prd": [str(line) for line in (raw.get("prd") or []) if str(line).strip()],
                "tickets": [
                    {"key": str(item.get("key") or ""), "summary": str(item.get("summary") or "")}
                    for item in tickets if isinstance(item, dict)
                ],
                "pull_request": str(raw.get("pull_request") or ""),
            }
    return None


def prd_post(brief: str, note: str = "", page_url: str = "") -> str:
    adjusted = f"Adjusted for your note: {note}\n\n" if note else ""
    link = ["", f"• PRD page: <{page_url}|open>"] if page_url else []
    demo = lookup(brief)
    if demo:
        lines = "\n".join(f"• {line}" for line in demo["prd"])
        return "\n".join([
            f"{adjusted}*PRD agent*",
            f"{demo['key']} becomes a PRD. {demo['title']}.",
            "",
            "*PRD*",
            lines,
            *link,
            "• Scope stays on this change. Nothing is pushed.",
            "• The ticket agent writes the tickets after you approve.",
        ])
    return "\n".join([
        f"{adjusted}*PRD agent*",
        "A specification becomes a PRD.",
        "",
        "*Specification*",
        f"• {brief}",
        "",
        "*PRD*",
        f"• Outcome: {brief}",
        *link,
        "• Scope stays on this change. Nothing is pushed.",
        "• The ticket agent writes the tickets after you approve.",
    ])


def tickets_post(spec_id: int, brief: str, note: str = "") -> str:
    adjusted = f"Adjusted for your note: {note}\n\n" if note else ""
    demo = lookup(brief)
    if demo and demo["tickets"]:
        lines = "\n".join(f"• {item['key']}: {item['summary']}" for item in demo["tickets"])
        return "\n".join([
            f"{adjusted}*Ticket agent*",
            f"The PRD for {demo['key']} becomes tickets.",
            "",
            lines,
            "• The code agent opens the pull request after you approve.",
        ])
    return "\n".join([
        f"{adjusted}*Ticket agent*",
        "The PRD becomes tickets.",
        "",
        f"• SPEC-{spec_id}-1: {brief}",
        f"• SPEC-{spec_id}-2: Cover this change with a check.",
        "• The code agent opens the pull request after you approve.",
    ])


def code_post(spec_id: int, url: str, note: str = "", brief: str = "") -> str:
    adjusted = f"Adjusted for your note: {note}\n\n" if note else ""
    demo = lookup(brief)
    label = demo["key"] if demo else f"SPEC-{spec_id}"
    return "\n".join([
        f"{adjusted}*Code agent*",
        "The tickets become code and a pull request.",
        "",
        f"• <{url}|{label}> is a local draft. It is not opened on a live git host.",
        "• QA runs on this change after you approve. A bug is fixed and the loop runs again.",
    ])


def qa_post(spec_id: int, url: str, brief: str = "") -> str:
    demo = lookup(brief)
    label = demo["key"] if demo else f"SPEC-{spec_id}"
    return (
        f"*QA*\n"
        f"• <{url}|{label}> is ready to test.\n"
        "• Yes starts QualityHub validate. A failure continues to create bug, fix, and retest."
    )


def draft_target(spec_id: int, brief: str) -> tuple[str, str, str]:
    """Key, pull request URL, and the text QA should read."""
    demo = lookup(brief)
    if not demo:
        return f"SPEC-{spec_id}", draft_url(f"SPEC-{spec_id}"), brief
    linked = " ".join(item["key"] for item in demo["tickets"] if item["key"])
    text = " ".join(part for part in (demo["key"], linked, demo["title"]) if part)
    return demo["key"], demo["pull_request"] or draft_url(demo["key"]), text


def review_blocks(spec_id: int, step: str) -> list[dict]:
    value = str(spec_id)
    labels = {
        "prd": ("Review this PRD. Approve to write the tickets, Change to add details, or Skip.", "Approve PRD"),
        "tickets": ("Review these tickets. Approve to write the code, Change to add details, or Skip.", "Approve tickets"),
        "code": ("Review this pull request. Approve to offer QA, Change to add details, or Skip.", "Approve draft"),
    }
    ask, yes = labels[step]
    elements = [
        _button("specify_yes", yes, value),
        _button("specify_change", "Change", value),
        _button("specify_skip", "Skip", value),
    ]
    if step == "prd":
        elements.insert(1, _button("specify_regenerate", "Regenerate", value))
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": ask}},
        {"type": "actions", "elements": elements},
    ]


def test_blocks(spec_id: int, url: str, brief: str = "") -> list[dict]:
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": qa_post(spec_id, url, brief)}},
        {"type": "actions", "elements": [
            _button("specify_test", "Yes, run tests", str(spec_id)),
            _button("specify_no", "No thanks", str(spec_id)),
        ]},
    ]


def draft_for(spec_id: int, brief: str = "") -> str:
    _key, url, _text = draft_target(spec_id, brief)
    return url


def _button(action: str, label: str, value: str) -> dict:
    return {
        "type": "button",
        "action_id": action,
        "value": value,
        "text": {"type": "plain_text", "text": label},
    }


ACTIONS = {"specify_yes", "specify_change", "specify_regenerate", "specify_skip", "specify_test", "specify_no"}
REVIEW_STATUSES = ("prd", "tickets", "code")
NOTE_STATUSES = {"prd": "note_prd", "tickets": "note_tickets", "code": "note_code"}
OPEN_STATUSES = ("prd", "WAITING_PRD_APPROVAL", "tickets", "code", "note_prd", "note_tickets", "note_code", "offer_qa", "auto")
# A card waiting for Approve or a note is not an agent at work.
# auto is the handoff through PRD, tickets, and code. Once the run is in QA
# (testing), that agent is free and the next queued task can start.
BUSY_STATUSES = ("auto",)
# Auto mode stores these stages while that same agent is still working.
AUTO_PIPELINE_STATUSES = ("tickets", "code", "offer_qa")
