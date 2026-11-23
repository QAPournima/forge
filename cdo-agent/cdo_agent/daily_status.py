"""Once per working day: one message with where every open CDO / support ticket stands (no Claude call, $0)."""

from __future__ import annotations

import re
from datetime import datetime

from cdo_agent.config import Config
from cdo_agent.control import switches_text
from cdo_agent.intake import eligible

# Steps where the bot waits for the person's reply (not "dormant": that thread has been left alone).
WAITING_STEPS = {
    "plan_pending": "bot waiting for your ok on the plan",
    "gate1_pending": "bot waiting for your reply on the draft",
    "fix_plan_pending": "bot waiting for your ok on the fix plan",
    "mr_review_pending": "bot waiting for your review of the fix",
    "canary_review_pending": "bot waiting for your review of the canary check",
    "needs_you": "bot needs you (see its message)",
}
_BLOCKS = {"paragraph", "heading", "listItem", "blockquote", "codeBlock", "tableCell", "hardBreak"}
FIELDS = ("summary", "assignee", "status", "issuetype", "comment")
MAX_CHARS = 3500
FOOTER = "_From Jira comments + bot state. Reply `status CDO` for the bot's own steps._"
GROUPS = (("needs_you", ":red_circle: *Needs you*"), ("others", ":large_yellow_circle: *Others working*"),
          ("no_review", ":white_circle: *No human review yet*"), ("quiet", ":zzz: *Quiet*"))


def jira_query(cfg: Config) -> str:
    done = ", ".join(f'"{s}"' for s in cfg.done_statuses)
    types = ", ".join(f'"{t}"' for t in (cfg.support_issue_type, cfg.cdo_issue_type))
    return f'project = "{cfg.jira_project}" AND issuetype IN ({types}) AND status NOT IN ({done}) ORDER BY key'


def _text(node) -> str:
    """Plain text of an ADF node (or a string body); mentions show as @name."""
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return ""
    if node.get("type") == "text":
        return node.get("text", "")
    if node.get("type") == "mention":
        return str((node.get("attrs") or {}).get("text") or "@someone")
    text = "".join(_text(c) for c in node.get("content") or [])
    return f" {text} " if node.get("type") in _BLOCKS else text  # blocks never run into each other


def _mentions(node, account_id: str) -> bool:
    if isinstance(node, dict):
        if node.get("type") == "mention" and (node.get("attrs") or {}).get("id") == account_id:
            return True
        return any(_mentions(c, account_id) for c in node.get("content") or [])
    return False


def _when(value) -> datetime | None:
    s = str(value or "")
    for parse in (datetime.fromisoformat, lambda x: datetime.strptime(x, "%Y-%m-%dT%H:%M:%S.%f%z")):
        try:
            return parse(s)
        except ValueError:
            continue
    return None


def _clip(text: str, n: int) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _human_comments(issue: dict) -> list[dict]:
    """Human comments, oldest first: [{author, id, at, text, mentions}] (Airbot and other bots dropped)."""
    out = []
    for c in ((issue.get("fields") or {}).get("comment") or {}).get("comments") or []:
        a = c.get("author") or {}
        if "airbot" in str(a.get("displayName", "")).lower() or a.get("accountType", "atlassian") != "atlassian":
            continue
        at = _when(c.get("created"))
        if at is not None:
            out.append({"author": a.get("displayName", "?"), "id": a.get("accountId"), "at": at,
                        "body": c.get("body")})
    return sorted(out, key=lambda c: c["at"])


def _fmt_time(at: datetime, now: datetime) -> str:
    at = at.astimezone(now.tzinfo)
    return at.strftime("%H:%M") if at.date() == now.date() else at.strftime("%a %d %b %H:%M")


def _user_replied(st) -> bool:
    return bool(st) and any(str(h.get("event", "")).startswith("user replied") for h in st.history)


def classify(issue: dict, st, my_id: str, now: datetime) -> tuple[str, str]:
    """(group, reason) for one ticket; the first group that matches wins."""
    comments = _human_comments(issue)
    mine = [c for c in comments if c["id"] == my_id]
    my_last = mine[-1]["at"] if mine else None
    mention = [c for c in comments if c["id"] != my_id and (my_last is None or c["at"] > my_last)
               and _mentions(c["body"], my_id)]
    if mention:
        c = mention[-1]
        return "needs_you", (f"{c['author']} mentioned you {_fmt_time(c['at'], now)}: "
                             f"«{_esc(_clip(_text(c['body']), 90))}»")
    step = st.step if st else ""
    if step in WAITING_STEPS:
        return "needs_you", WAITING_STEPS[step]
    if step == "skipped_by_user" and not mine:
        return "needs_you", "you skipped it in the bot, nothing in Jira"
    if comments and comments[-1]["id"] != my_id:
        c = comments[-1]
        return "others", f"{c['author']} {_fmt_time(c['at'], now)}: «{_esc(_clip(_text(c['body']), 90))}»"
    if not comments and not _user_replied(st):
        if st is None:
            return "no_review", "no bot state yet"
        why = _esc(_clip(st.reason, 60) if st.reason else step)
        return "no_review", f"bot: needs a human ({why})" if step == "skipped_needs_human" else f"bot: {why}"
    if comments:  # my comment is the latest
        return "quiet", "your comment is the latest"
    return "quiet", f"bot: {step or 'no state'}"


def _line(cfg: Config, issue: dict, reason: str) -> str:
    key = issue["key"]
    summary = _esc(_clip((issue.get("fields") or {}).get("summary") or "", 70))
    link = f"<{cfg.jira_base_url}/browse/{key}|{key}>" if cfg.jira_base_url else key
    return f"• *{link}* {summary} — {reason}"


def build_message(cfg: Config, issues: list[dict], store, my_id: str, now: datetime, switches: str = "") -> str:
    date = now.strftime("%a %d %b")
    state = f"\n_{switches}_" if switches else ""
    if not issues:
        return f":sunrise: CDO / support tickets — {date}: nothing open.{state}"
    groups: dict[str, list[str]] = {g: [] for g, _ in GROUPS}
    for issue in sorted(issues, key=lambda i: i["key"]):
        group, reason = classify(issue, store.load(issue["key"]), my_id, now)
        groups[group].append(_line(cfg, issue, reason))
    head = f":sunrise: *CDO / support tickets — {date}* ({len(issues)} open){state}"
    lines, size, hidden = [head], len(head) + len(FOOTER) + 40, 0
    for g, title in GROUPS:
        if not groups[g]:
            continue
        shown = []
        for ln in groups[g]:
            if size + len(ln) + 1 > MAX_CHARS:
                hidden += 1
                continue
            shown.append(ln)
            size += len(ln) + 1
        if shown:
            lines += ["", title, *shown]
            size += len(title) + 2
    if hidden:
        lines.append(f"…and {hidden} more")
    return "\n".join([*lines, "", FOOTER])


def _due(cfg: Config, meta: dict, now: datetime) -> bool:
    if meta.get("paused") or meta.get("daily_status_date") == now.date().isoformat():
        return False
    h, m = cfg.daily_status_time
    return (now.hour, now.minute) >= (h, m)


def maybe_post(ctx, meta: dict) -> None:
    """Post the daily status once per day at/after daily_status_time. A failure is logged and retried next run."""
    if not _due(ctx.cfg, meta, ctx.now):
        return
    try:
        issues = [i for i in ctx.jira.search(jira_query(ctx.cfg), fields=FIELDS)
                  if eligible(i, ctx.jira_account_id)]
        ctx.dm(build_message(ctx.cfg, issues, ctx.store, ctx.jira_account_id, ctx.now, switches_text(meta)))
        meta["daily_status_date"] = ctx.now.date().isoformat()
    except Exception as e:  # a report only: never stop the run for it
        ctx.say(f"could not post the daily status, retrying next run: {e}")
