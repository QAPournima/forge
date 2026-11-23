"""Gate 1: the person approves the first Jira comment by replying in the DM thread."""

from __future__ import annotations

import re
from dataclasses import dataclass

# After the word: only emoji, punctuation or Slack emoji shortcodes (Slack sends ✅ as ":white_check_mark:").
# A shortcode is only needed when it holds a letter or digit; one of only _+- is single [\W_] characters
# anyway. Requiring that letter/digit keeps the two branches apart, so there is no exponential backtracking.
_WORD = re.compile(r"^(approve|ok|skip|cancel)(?::[_+\-]*[a-z0-9][a-z0-9_+\-]*:|[\W_])*$", re.IGNORECASE)
# Every message the agent sends starts with this, so its posts are easy to spot in the review channel.
# Replies are also told apart by user id and bot_id; the mark is a second guard.
AGENT_MARK = ":robot_face: "
_CHANGE = re.compile(r"^change\s*:\s*(.+)$", re.IGNORECASE | re.DOTALL)
_INFO = re.compile(r"^info\s*:\s*(.+)$", re.IGNORECASE | re.DOTALL)
_QUESTION = re.compile(r"^question\s*:\s*(.+)$", re.IGNORECASE | re.DOTALL)
INFO_NOTE = ("New facts from the person (treat as evidence from the person, say so in the Evidence section as "
             "'from <person> in Slack'): {facts}. Update the draft with them.")
REPLY_OPTIONS = (
    "• `approve` — post it, move to In Progress, assign to you\n"
    "• `change: <what to change>` — I rework the draft\n"
    "• `info: <details>` — new facts for me; I update the draft with them\n"
    "• `question: <your question>` — I answer here; the draft stays as is\n"
    "• `skip` or `cancel` — stop; I leave this ticket to you")


@dataclass
class Decision:
    action: str  # approve | change | skip | question (question: only in a draft thread)
    note: str
    ts: str
    text: str


def parse_reply(text: str, *, plan: bool, questions: bool = False) -> tuple[str | None, str]:
    """`cancel` is `skip`; `info: <facts>` is a `change` that carries the facts; `question: <q>` is a question when
    `questions` (a draft thread), else not recognised.
    plan=True: `ok` means go ahead (same as approve). plan=False (a draft, a one-off check, a report): only
    `approve` posts or runs anything, `ok` is an acknowledgement (see is_ack)."""
    t = (text or "").strip()
    w = _WORD.match(t)
    if w:
        word = w.group(1).lower()
        if word == "ok":
            return ("approve", "") if plan else (None, "")
        return ("skip" if word == "cancel" else word), ""
    m = _CHANGE.match(t)
    if m and m.group(1).strip():
        return "change", m.group(1).strip()
    m = _INFO.match(t)
    if m and m.group(1).strip():
        return "change", INFO_NOTE.format(facts=m.group(1).strip())
    m = _QUESTION.match(t)
    if questions and m and m.group(1).strip():
        return "question", m.group(1).strip()
    return None, ""


def _mine(replies: list[dict], user_id: str, after_ts: str) -> list[dict]:
    return [r for r in replies
            if r.get("user") and r.get("user") == user_id and not r.get("bot_id")
            and not (r.get("text") or "").startswith(AGENT_MARK) and float(r.get("ts", 0)) > float(after_ts)]


def _parse(r: dict, plan: bool, answered_ts: str | None) -> tuple[str | None, str]:
    """parse_reply for one reply; answered_ts is not None in a draft thread (questions on), and a question at or
    before it was answered already."""
    action, note = parse_reply(r.get("text", ""), plan=plan, questions=answered_ts is not None)
    if action == "question" and float(r["ts"]) <= float(answered_ts or "0"):
        return "answered", ""
    return action, note


def latest_decision(replies: list[dict], user_id: str, after_ts: str, *, plan: bool,
                    shown_ts: str | None = None, answered_ts: str | None = None) -> Decision | None:
    """The person's newest approve / change: / skip after after_ts (the last reply used). shown_ts: the newest post
    that waits for them. A change: or skip sent while the agent was still working (before that post) still counts;
    an approve (or `ok` on a plan) counts only after it, so nothing is approved before the person has seen it."""
    if not user_id:
        return None  # fail closed: never accept a reply without knowing whose it must be
    floor = max(after_ts, shown_ts or "0", key=float)
    for r in sorted(_mine(replies, user_id, after_ts), key=lambda r: float(r["ts"]), reverse=True):
        action, note = _parse(r, plan, answered_ts)
        if action == "approve" and float(r["ts"]) <= float(floor):
            continue
        if action and action != "answered":
            return Decision(action, note, r["ts"], r.get("text", "").strip())
    return None


def early_approve(replies: list[dict], user_id: str, after_ts: str, shown_ts: str | None, *,
                  plan: bool) -> dict | None:
    """The person's newest approve (or plan `ok`) sent after after_ts but before the post at shown_ts: not used."""
    if not user_id or not shown_ts or float(shown_ts) <= float(after_ts):
        return None
    early = [r for r in _mine(replies, user_id, after_ts) if float(r["ts"]) <= float(shown_ts)
             and parse_reply(r.get("text", ""), plan=plan)[0] == "approve"]
    return max(early, key=lambda r: float(r["ts"]), default=None)


def unrecognised_replies(replies: list[dict], user_id: str, after_ts: str, *, plan: bool,
                         answered_ts: str | None = None) -> list[dict]:
    """The person's own replies after after_ts that are not approve / change: / skip (or `ok` on a plan)."""
    if not user_id:
        return []
    return sorted((r for r in replies
                   if r.get("user") == user_id and not r.get("bot_id")
                   and not (r.get("text") or "").startswith(AGENT_MARK)
                   and float(r.get("ts", 0)) > float(after_ts)
                   and _parse(r, plan, answered_ts)[0] is None), key=lambda r: float(r["ts"]))



def with_followups(decision: Decision, replies: list[dict], user_id: str, after_ts: str, *, plan: bool,
                   answered_ts: str | None = None) -> Decision:
    """A change: plus the person's other change: and free-text replies in the same batch (oldest first), so a
    second message isn't lost. The ts is the newest reply folded in: everything up to it is used once."""
    if decision.action != "change":
        return decision
    notes, newest = [], decision.ts
    for r in sorted(_mine(replies, user_id, after_ts), key=lambda r: float(r["ts"])):
        text = (r.get("text") or "").strip()
        action, note = _parse(r, plan, answered_ts)
        if r["ts"] == decision.ts:
            notes.append(decision.note)
        elif action == "change":
            notes.append(note)
        elif action == "question":  # asked next to a change: the rework answers it outside the draft
            notes.append(f"Question to the bot: {note}")
        elif action is None and text and not is_ack(text, ok_ack=not plan):
            notes.append(text)
        else:
            continue
        newest = max(newest, r["ts"], key=float)
    if notes == [decision.note]:
        return decision
    return Decision("change", "\n".join(notes), newest, decision.text)

# An acknowledgement ("looks good", "thanks", a thumbs-up): the person is done with this thread, nothing is approved.
_PHRASES = (r"looks\s+good|lgtm|thanks|thank\s+you|thx|great|cool|perfect|nice|all\s+good|sounds\s+good|done"
            r"|👍|✅|✔|👌|:(?:\+1|thumbsup|white_check_mark|heavy_check_mark|ok_hand):(?::skin-tone-\d:)?")
_ACK = re.compile(_PHRASES, re.IGNORECASE)
_ACK_OK = re.compile(_PHRASES + "|ok", re.IGNORECASE)
ACK_REACTIONS = ("+1", "thumbsup", "white_check_mark", "heavy_check_mark", "ok_hand")


def is_ack(text: str, *, ok_ack: bool) -> bool:
    """A reply that only says it is fine. `ok` counts only when ok_ack (drafts); on a plan it means go ahead."""
    # Take the ack phrases out; what is left must be only punctuation or emoji (one pass, so it stays fast).
    rest, n = (_ACK_OK if ok_ack else _ACK).subn("", (text or "").strip())
    rest = re.sub(r":[a-z0-9_+\-]+:", "", rest, flags=re.IGNORECASE)  # any other Slack emoji shortcode
    return n > 0 and not re.search(r"[^\W_]", rest)


def _is_agent(m: dict) -> bool:
    return bool(m.get("bot_id")) or (m.get("text") or "").startswith(AGENT_MARK)


def newest_ack(replies: list[dict], user_id: str, after_ts: str, *, ok_ack: bool) -> dict | None:
    """The person's newest reply after after_ts, if it is an acknowledgement (a later question cancels it)."""
    if not user_id:
        return None
    mine = [r for r in replies if r.get("user") == user_id and not _is_agent(r)
            and float(r.get("ts", 0)) > float(after_ts)]
    newest = max(mine, key=lambda r: float(r["ts"]), default=None)
    return newest if newest and is_ack(newest.get("text", ""), ok_ack=ok_ack) else None


def reaction_ack(replies: list[dict], user_id: str, from_ts: str, after_ts: str) -> str | None:
    """ts of the newest agent message at or after from_ts, and after after_ts, that the person reacted to with
    a thumbs-up / check / ok. Reactions from other people never count."""
    if not user_id:
        return None
    hits = []
    for m in replies:
        if not _is_agent(m) or float(m.get("ts", 0)) < float(from_ts) or float(m.get("ts", 0)) <= float(after_ts):
            continue
        for r in m.get("reactions") or []:
            if str(r.get("name", "")).split("::")[0] in ACK_REACTIONS and user_id in (r.get("users") or []):
                hits.append(m["ts"])
    return max(hits, key=float, default=None)


HINT = ("I didn't act on that. Reply in this thread with `approve` to post it, `change: <what to change>` to "
        "rework the draft, `info: <details>` to give me new facts, `question: <your question>` to ask me something, "
        "or `skip` / `cancel` to leave the ticket to you.")
ANSWER_REMINDER = ("Reply `approve`, `change: ...`, `info: ...`, `question: ...` or `skip` / `cancel`; "
                   "the draft above is unchanged.")


def plan_text(key: str, url: str, summary: str, plan: str) -> str:
    return (f":clipboard: *{key}* — {summary}\n{url}\n*Plan check-in* (before I dig in):\n{plan}\n"
            f"Reply in the thread with `ok` to go ahead, `change: <what to change>` to adjust the plan, "
            f"or `skip` to leave the ticket to you.")


def summary_text(key: str, url: str, summary: str, ticket_type: str, needs_code_fix: bool) -> str:
    fix = "needs a code fix" if needs_code_fix else "no code change needed"
    return (f":mag: *{key}* — {summary}\n{url}\nType: {ticket_type} · {fix}\n"
            f"The draft first Jira comment is in this thread. Reply in the thread with:\n"
            + REPLY_OPTIONS)


def to_slack(md: str) -> str:
    """The draft's Markdown as Slack formatting, so it reads like a message, not raw text."""
    out = []
    for line in md.strip().splitlines():
        if m := re.match(r"^#{1,6}\s+(.*)$", line):
            line = f"*{m.group(1).strip()}*"
        elif m := re.match(r"^(\s*)[-*]\s+(.*)$", line):
            indent = len(m.group(1).replace("\t", "  "))
            line = ("    ◦ " if indent >= 2 else "• ") + m.group(2)
        # [Datadog](https://...) shows as [Datadog] with the link on the word, never the long URL.
        line = re.sub(r"\[([^\]]+)\]\(<?([^)>\s]+)>?\)", r"[<\2|\1>]", line)
        line = re.sub(r"\*\*(.+?)\*\*", r"*\1*", line)
        out.append(line)
    return "\n".join(out)


def draft_messages(draft: str, limit: int = 3500, title: str = "Draft Jira comment") -> list[str]:
    """The draft as one or more Slack messages, split at paragraph breaks (Slack cuts long messages)."""
    parts, current = [], ""
    for para in to_slack(draft).split("\n\n"):
        if current and len(current) + len(para) + 2 > limit:
            parts.append(current)
            current = para
        else:
            current = f"{current}\n\n{para}" if current else para
    parts.append(current)
    if len(parts) == 1:
        return [f"*{title}:*\n{parts[0]}"]
    return [f"*{title} ({i}/{len(parts)}):*\n{p}" for i, p in enumerate(parts, 1)]


_CHECK = re.compile(r"^check\s*:\s*(\S+)\s*$", re.IGNORECASE)


def parse_check_reply(text: str) -> str | None:
    m = _CHECK.match((text or "").strip())
    return m.group(1).strip("`<>") if m else None
