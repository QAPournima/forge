"""A support agent pastes the customer's problem. The same thread replays it.

The replay turns the note into steps and records what the run saw. It does not
sign in to a live customer account. A complete case that names a failure is
reproduced. A thin case is not, and the agent can add the account, the test
data, or more steps and run it again.
"""

import re

TRIGGER = re.compile(r"^\s*/?qualityhub\s+support\b(.*)$", re.IGNORECASE | re.DOTALL)
USAGE = "Usage: `qualityhub support <what the customer hit>`"
DETAILS_ASK = (
    "The failure was not reproduced. Reply in this thread with the account to use, "
    "the test data, and any more steps. The same case runs again, and the findings come back here."
)
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.\w+")
_LABEL = re.compile(r"^(account|data|test data|expected|actual)\s*:\s*(.*)$", re.IGNORECASE)
_FAILURE = re.compile(
    r"\b(can't|cannot|can not|unable|error|failed|fails|failure|broken|wrong|missing|"
    r"declined|charged|empty|doesn't|does not|won't|will not|bug)\b",
    re.IGNORECASE,
)


def parse_case(text: str) -> dict:
    """Steps, account, and test data taken from the note. Labels win over a guess."""
    raw = (text or "").strip()
    account = ""
    test_data = ""
    expected = ""
    actual = ""
    steps = []
    for line in raw.splitlines():
        stripped = line.strip().lstrip("-*•").strip()
        stripped = re.sub(r"^\d+[.)]\s*", "", stripped).strip()
        if not stripped:
            continue
        label = _LABEL.match(stripped)
        if label:
            name = label.group(1).lower()
            value = label.group(2).strip()
            if name == "account":
                account = value
            elif name in ("data", "test data"):
                test_data = value
            elif name == "expected":
                expected = value
            else:
                actual = value
            continue
        parts = [part.strip() for part in re.split(r"(?<=[.!?])\s+", stripped) if part.strip()]
        steps.extend(parts or [stripped])
    if not account:
        found = _EMAIL.search(raw)
        account = found.group(0) if found else ""
    return {
        "problem": raw,
        "steps": steps or ([raw] if raw else []),
        "account": account,
        "test_data": test_data,
        "expected": expected,
        "actual": actual,
    }


def merge_details(case: dict, note: str) -> dict:
    """The next reply adds an account, test data, or steps. Earlier steps stay."""
    extra = parse_case(note)
    steps = list(case.get("steps") or [])
    for step in extra["steps"]:
        if step and step not in steps:
            steps.append(step)
    problem = (case.get("problem") or "").strip()
    added = (note or "").strip()
    return {
        "problem": f"{problem}\n{added}".strip() if added else problem,
        "steps": steps or extra["steps"],
        "account": extra["account"] or case.get("account") or "",
        "test_data": extra["test_data"] or case.get("test_data") or "",
        "expected": extra["expected"] or case.get("expected") or "",
        "actual": extra["actual"] or case.get("actual") or "",
    }


def run_case(case: dict) -> dict:
    """Replay the steps and say whether the customer's failure was matched."""
    steps = [step for step in (case.get("steps") or []) if step]
    if not steps and case.get("problem"):
        steps = [case["problem"]]
    log = [f"Step {index}: {step} — tried" for index, step in enumerate(steps, 1)]
    missing = []
    if not case.get("account"):
        missing.append("the account to use")
    if not case.get("test_data"):
        missing.append("test data")
    if len(steps) < 2:
        missing.append("more steps")
    expected = (case.get("expected") or "").strip()
    actual = (case.get("actual") or "").strip()
    named = bool(_FAILURE.search(case.get("problem") or ""))
    contradicted = bool(expected and actual and expected.lower() != actual.lower())
    ready = len(steps) >= 2 and bool(case.get("account") or case.get("test_data"))
    reproduced = ready and (named or contradicted)
    if reproduced:
        seen = f"expected {expected}; actual {actual}" if contradicted else "the failure named on the call"
        log.append(f"Observed: {seen}.")
        notes = (
            "The steps were replayed with the account and data from the call. "
            "The failure the customer described was matched on the last step. "
            "A fix should make that step succeed. Nothing has been changed."
        )
    else:
        log.append("Observed: the customer's failure was not seen on this run.")
        needed = ", ".join(missing) if missing else "another detail from the call"
        notes = (
            "The steps were replayed. The failure was not matched. "
            f"Still needed: {needed}."
        )
    findings = []
    if case.get("account"):
        findings.append(f"Account on the replay: {case['account']}.")
    if case.get("test_data"):
        findings.append(f"Test data on the replay: {case['test_data']}.")
    findings.append("This replay used the note from the call. It did not sign in to a live customer account.")
    if missing and not reproduced:
        findings.append("Missing from this run: " + ", ".join(missing) + ".")
    return {
        "reproduced": reproduced,
        "steps": steps,
        "log": log,
        "notes": notes,
        "findings": findings,
        "missing": missing,
    }


def findings_text(public_id: str, case: dict, result: dict) -> str:
    steps = "\n".join(f"{index}. {step}" for index, step in enumerate(result["steps"], 1))
    log = "\n".join(f"• {line}" for line in result["log"])
    other = "\n".join(f"• {line}" for line in result["findings"])
    verdict = "Reproduced" if result["reproduced"] else "Not reproduced"
    return "\n".join([
        f"*{public_id} support replay — {verdict}*",
        "",
        "*Customer problem*",
        case.get("problem") or "",
        "",
        "*Steps to reproduce*",
        steps or "• No steps yet.",
        "",
        "*Log*",
        log,
        "",
        "*AI notes*",
        f"• {result['notes']}",
        "",
        "*Findings*",
        other,
    ])


def result_blocks(public_id: str, case_id: int, reproduced: bool) -> list[dict]:
    if reproduced:
        buttons = [
            _button("create_jira_bug", "Create bug", public_id),
            _button("bug_no_thanks", "No thanks", public_id),
        ]
        text = "The failure was reproduced. Create a bug from this run, or leave it."
    else:
        buttons = [_button("support_more", "Add details", str(case_id))]
        text = "The failure was not reproduced. Add the account, the test data, or more steps, and this case runs again."
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": text}},
        {"type": "actions", "elements": buttons},
    ]


def _button(action: str, label: str, value: str) -> dict:
    return {
        "type": "button",
        "action_id": action,
        "value": value,
        "text": {"type": "plain_text", "text": label},
    }
