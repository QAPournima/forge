"""A failed validate offers the requester a private bug hand-off.

The Jira project key comes from the team name. A known team can file the bug,
then say yes to start the developer task. An unknown team is offered Fix it.
The fix follows the developer-task write-up (findings, inputs, QA thinking, plan, root
cause, verdict, open questions) and waits for a Slack review before every
fix step. `stop developer task` stops a fix that is in progress.
"""

import re

from pathlib import Path

from ondemand.catalog import load_catalog

DUMMY_BUGS = Path(__file__).resolve().parents[3] / "fixtures" / "dummy"


def key_from_name(name: str) -> str:
    """Northwind -> NOR. One word keeps its first three letters."""
    words = re.findall(r"[A-Za-z0-9]+", name or "")
    if not words:
        return "QH"
    if len(words) == 1:
        return words[0][:3].upper()
    return "".join(word[0] for word in words)[:4].upper()


def project_for(team: str) -> str | None:
    spec = load_catalog().get("teams", {}).get(team)
    if not spec:
        return None
    return key_from_name(spec.get("name") or team)


def describe_bug(result) -> str:
    """The failure names, or a short count, shown next to the bug offer."""
    names = []
    for item in getattr(result, "failures", None) or []:
        if isinstance(item, dict) and item.get("name"):
            names.append(str(item["name"]))
    if names:
        return "; ".join(names[:3])
    failed = int(getattr(result, "failed", 0) or 0)
    total = int(getattr(result, "total", 0) or 0)
    if failed:
        return f"{failed} of {total or failed} checks failed"
    return "a check failed"


def offer_blocks(public_id: str, has_jira: bool, details: str) -> list[dict]:
    text = f"Found a likely product bug: {details}"
    if has_jira:
        buttons = [_button("create_jira_bug", "Create bug", public_id),
                   _button("bug_no_thanks", "No thanks", public_id)]
    else:
        buttons = [_button("fix_it", "Fix it", public_id),
                   _button("bug_no_thanks", "No thanks", public_id)]
        text = f"{text} This team has no Jira project."
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"Only you can see this. {text}"}},
        {"type": "actions", "elements": buttons},
    ]


def investigation_posts(public_id: str, ticket: str, application: str, details: str, bug_key: str) -> list[str]:
    """The developer-task write-up, in the order it is posted before the first review."""
    label = bug_key or public_id
    return [
        "Handed to a developer task. It will post its findings here.",
        "On it. I'll check whether this is a product bug before I change anything.",
        f"*Findings (1/2):*\n{details}. This is the failed run {public_id}. "
        "I have not opened the product code, so this is not confirmed yet.",
        "\n".join([
            f"*{public_id} findings ({ticket}, {application})*",
            "",
            "*Inputs*",
            f"• QualityHub result for {public_id}: {details}.",
            f"• Ticket: {ticket}. Bug: {label}. Application: {application}.",
            "• Missing: the failed screenshot and the test source are not in this note, "
            "so the cause stays inferred.",
            "",
            "*QA THINKING*",
            f"• Purpose: the checks that failed on {application} should pass on staging.",
            f"• Claim: {details} is a product bug.",
            "• Hypothesis: the failed checks point at behaviour the application does not match.",
            "• Premise risks: the test step may be wrong, or the staging data may differ.",
            "• Evidence that would settle it: the failed screenshot and the test that ran.",
            "",
            "*Plan*",
            f"Read the failed checks for {public_id}, compare them with {ticket}, "
            "and decide whether a code change is warranted. No code change until you review the verdict.",
        ]),
        "\n".join([
            "*Findings (2/2):*",
            "",
            "*Root cause*",
            f"• *Inferred (not verified):* {details}. Treated as a likely product bug because the checks failed. "
            "The product code was not changed in this step.",
            "",
            "*Verdict*",
            "• confirmed: false (inferred from the failed checks). needs_code_fix: true, pending your review.",
            "• Who acts next: us, after you approve: draft a fix. Nothing is merged.",
            "",
            "*Open questions*",
            "• The failed screenshot would show which step broke.",
            "• Is this a product change or a wrong test step?",
        ]),
    ]


def fix_plan_post(bug_key: str, details: str, note: str = "") -> str:
    adjusted = f"Adjusted for your note: {note}\n\n" if note else ""
    return (
        f"{adjusted}*Fix plan for {bug_key}*\n"
        f"• Scope: {details}.\n"
        "• Draft a small fix so the failed check matches the behaviour under review.\n"
        "• The next step opens a draft MR only after you approve this plan. Nothing is merged."
    )


def draft_mr_post(bug_key: str, url: str, note: str = "") -> str:
    adjusted = f"Adjusted for your note: {note}\n\n" if note else ""
    return (
        f"{adjusted}*Draft MR*\n"
        f"• <{url}|{bug_key}> is a local draft for review. It is not opened on a live git host.\n"
        "• Nothing is pushed and nothing is merged until you approve this step."
    )


def done_post(bug_key: str, url: str) -> str:
    return f"Approved. <{url}|{bug_key}> stays a draft for review. Nothing is merged."


def validate_offer_blocks(public_id: str, bug_key: str, url: str) -> list[dict]:
    """After the draft is approved, the same thread can start QA validation on that MR."""
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": (
            f"Run QualityHub validate against this fix? <{url}|{bug_key}>\n"
            "Yes starts the QA validation flow. Reply `yes` or `no` in this thread."
        )}},
        {"type": "actions", "elements": [
            _button("validate_yes", "Yes, run tests", public_id),
            _button("validate_no", "No thanks", public_id),
        ]},
    ]


def parse_validate_answer(text: str) -> str | None:
    raw = re.sub(r"[`*_]", "", text or "").strip().rstrip(".!")
    raw = raw.strip().lower()
    if raw in {"yes", "y", "run"}:
        return "yes"
    if raw in {"no", "no thanks"}:
        return "no"
    return None


def review_blocks(public_id: str, step: str) -> list[dict]:
    """Approve, Change, and Skip. Change asks for a thread reply with the details."""
    if step == "findings":
        ask = "Review these findings. Approve to start the fix, Change to add details, or Skip."
        yes = "Approve findings"
    elif step == "fix":
        ask = "Review this fix plan. Approve to open the draft, Change to add details, or Skip."
        yes = "Approve fix"
    else:
        ask = "Review this draft. Approve to leave it for review, Change to add details, or Skip. Nothing is merged."
        yes = "Approve draft"
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": ask}},
        {"type": "actions", "elements": [
            _button("review_yes", yes, public_id),
            _button("review_change", "Change", public_id),
            _button("review_skip", "Skip", public_id),
        ]},
    ]


CHANGE_ASK = "What should change? Reply in this thread with the details."


def parse_review(text: str) -> tuple[str, str] | None:
    """approve moves on. skip stops. change keeps the same step. Code marks are ignored."""
    raw = re.sub(r"[`*_]", "", text or "").strip().rstrip(".!")
    raw = raw.strip()
    if re.fullmatch(r"(approve|ok|skip|cancel)", raw, re.IGNORECASE):
        word = raw.lower()
        return ("skip" if word == "cancel" else word), ""
    found = re.match(r"change:\s*(.+)", raw, re.IGNORECASE | re.DOTALL)
    if found and found.group(1).strip():
        return "change", found.group(1).strip()
    return None


def draft_url(bug_key: str) -> str:
    number = re.sub(r"\D", "", bug_key) or "1"
    return f"https://github.com/example/shop/pull/{number}"


def start_blocks(public_id: str, bug_key: str) -> list[dict]:
    return [
        {"type": "section", "text": {"type": "mrkdwn",
                                     "text": f"Only you can see this. Start the fix for {bug_key}?"}},
        {"type": "actions", "elements": [
            _button("start_fix", "Yes, start fix", public_id),
            _button("decline_fix", "No", public_id),
        ]},
    ]


def save_dummy_bug(key: str, summary: str, description: str) -> str:
    """A local Jira ticket the demo tracker can open. Nothing is sent to Jira."""
    DUMMY_BUGS.mkdir(parents=True, exist_ok=True)
    url = f"https://jira.example.com/browse/{key}"
    body = "\n".join([
        "kind: ticket",
        f"key: {key}",
        f"url: {url}",
        f"summary: {summary.replace(chr(10), ' ')}",
        "description: >",
        f"  {description.replace(chr(10), ' ')}",
        "tags: [bug]",
        "",
    ])
    (DUMMY_BUGS / f"{key}.yaml").write_text(body)
    return url


def _button(action: str, label: str, value: str) -> dict:
    return {
        "type": "button",
        "action_id": action,
        "value": value,
        "text": {"type": "plain_text", "text": label},
    }


ACTIONS = {
    "create_jira_bug", "bug_no_thanks", "fix_it", "start_fix", "decline_fix",
    "review_yes", "review_change", "review_skip", "validate_yes", "validate_no",
}
REVIEW_STATUSES = ("review_findings", "review_fix", "review_mr")
NOTE_STATUSES = {
    "review_findings": "note_findings",
    "review_fix": "note_fix",
    "review_mr": "note_mr",
}
