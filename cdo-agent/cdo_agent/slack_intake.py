"""Read the team channels through the claude.ai Slack connector (headless Haiku), every few hours."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

from cdo_agent.slack import SlackError

DEFAULT_PREFIX = "mcp__claude_ai_Slack"
# Release announcements tag the CDO group but never need anything from it: always skipped.
RELEASE_BOT_USERS = ("U0AF86JDNCE",)  # Release Bot in #eng-messaging-devs
_RELEASE_TEXT = re.compile(r"\breleasing\s+messaging\b|\brelease bot\b", re.IGNORECASE)


_DIRECT_SLACK = timedelta(minutes=2)
UNREADABLE = ("not_in_channel", "channel_not_found", "missing_scope")  # the bot cannot read this channel itself
_JIRA_KEY = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]+-\d+)(?![A-Za-z0-9])")
_TEXT_KEYS = ("text", "pretext", "fallback", "title", "value")


def tools(slack_prefix: str = DEFAULT_PREFIX) -> tuple[str, ...]:
    return (f"{slack_prefix}__slack_read_channel", f"{slack_prefix}__slack_read_thread")


def due(meta: dict, now: datetime, interval_hours: float, direct_interval_hours: float | None = None) -> bool:
    """Time for a read? After a fully direct read (the bot's own token, no Claude call) the shorter
    direct_interval_hours applies; a few minutes of slack so a 30-minute schedule is not missed by seconds."""
    retry = meta.get("slack_retry_at")  # set after a failed read: wait until then
    if retry and now < datetime.fromisoformat(retry):
        return False
    last = meta.get("last_slack_read_at")
    if last is None:
        return True
    wait = timedelta(hours=interval_hours)
    if direct_interval_hours is not None and meta.get("slack_read_mode") == "direct":
        wait = timedelta(hours=direct_interval_hours) - _DIRECT_SLACK
    return now - datetime.fromisoformat(last) >= wait


def build_prompt(channels, since: datetime, user_id: str, usergroup_id: str | None,
                 slack_prefix: str = DEFAULT_PREFIX) -> str:
    who = f"<@{user_id}>"
    if usergroup_id:
        who += f" or the user group <!subteam^{usergroup_id}>"
    listed = "\n".join(f"- #{name} ({cid})" for name, cid in channels)
    return f"""Read-only task. Do not post, react or change anything in Slack.

Use {slack_prefix}__slack_read_channel with oldest={int(since.timestamp())} on each channel:
{listed}

Keep only messages that mention {who}, including bot posts such as "New Bug has been reported ... Please {who} have a look".
Skip release announcements: anything posted by Release Bot ({", ".join(f"<@{u}>" for u in RELEASE_BOT_USERS)}) or starting with "Releasing messaging". There is nothing to do for them.

Reply with a JSON array only, no other text:
[{{"channel": "<channel id>", "ts": "<message ts>", "user": "<poster user or bot id>", "permalink": "<link or empty>", "jira_key": "<ticket key like MES-123 from the message, or null>", "summary": "<max 120 chars>"}}]
Reply [] if there are none."""


def parse_items(text: str) -> list[dict] | None:
    """The reply's JSON array (possibly empty), or None when the reply has no valid array.
    Reads the array after a code fence or inside prose; the last list made only of objects wins."""
    text = text or ""
    decoder, found, pos = json.JSONDecoder(), None, text.find("[")
    while pos != -1:
        try:
            data, end = decoder.raw_decode(text, pos)
        except ValueError:
            pos = text.find("[", pos + 1)
            continue
        if isinstance(data, list) and all(isinstance(i, dict) for i in data):
            found = data
        pos = text.find("[", end)  # lists inside this one are part of it
    if found is None:
        return None
    return [i for i in found if i.get("channel") and i.get("ts")]


_CONNECTOR_DOWN = re.compile(r"requires?\s+authentication|failed to respond|not authori[sz]ed|authori[sz]e"
                             r"|connection issue", re.IGNORECASE)


def connector_down(text: str) -> bool:
    """The reply says the Slack connector could not be used (prose instead of the JSON array)."""
    return bool(_CONNECTOR_DOWN.search(text or ""))


def ticket_key(item: dict, project: str) -> str | None:
    key = item.get("jira_key") or ""
    return key if re.fullmatch(rf"{re.escape(project)}-\d+", key) else None


def is_release_message(item: dict) -> bool:
    """A release-bot announcement: skipped even if the read returned it."""
    return item.get("user") in RELEASE_BOT_USERS or bool(_RELEASE_TEXT.search(item.get("summary") or ""))


# --- Reading the channels with the bot's own token (no Claude call) ---

def _walk(node, out: list[str]) -> None:
    """Collect the text in a blocks / attachments tree; mentions in rich text become <@U..> / <!subteam^S..>."""
    if isinstance(node, list):
        for n in node:
            _walk(n, out)
    elif isinstance(node, dict):
        if node.get("type") == "user" and node.get("user_id"):
            out.append(f"<@{node['user_id']}>")
        elif node.get("type") == "usergroup" and node.get("usergroup_id"):
            out.append(f"<!subteam^{node['usergroup_id']}>")
        for k, v in node.items():
            if isinstance(v, str) and k in _TEXT_KEYS:
                out.append(v)
            elif isinstance(v, (list, dict)):
                _walk(v, out)


def flatten(msg: dict) -> str:
    """All the text of a message (text, blocks, attachments) in one line, repeats left out."""
    parts: list[str] = []
    _walk([msg.get("text") and {"text": msg["text"]}, msg.get("blocks"), msg.get("attachments")], parts)
    kept: list[str] = []
    for p in (" ".join(p.split()) for p in parts):
        if p and not any(p in k for k in kept):
            kept.append(p)
    return " ".join(kept)


def mentions(text: str, user_id: str, usergroup_id: str | None) -> bool:
    if re.search(rf"<@{re.escape(user_id)}(?:[|>])", text):
        return True
    return bool(usergroup_id and re.search(rf"<!subteam\^{re.escape(usergroup_id)}(?:[|>])", text))


def _item(slack, channel: str, msg: dict, text: str) -> dict:
    try:
        link = slack.permalink(channel, msg["ts"])
    except Exception:  # noqa: BLE001 -- a link is a nicety
        link = ""
    key = _JIRA_KEY.search(text)
    return {"channel": channel, "ts": msg["ts"], "user": msg.get("user") or msg.get("bot_id") or "",
            "permalink": link, "jira_key": key.group(1) if key else None, "summary": text[:120]}


def _history_pages(slack, channel: str, oldest: str):
    cursor = None
    while True:
        messages, cursor = slack.history(channel, oldest, cursor=cursor, with_next=True)
        yield from messages
        if not cursor:
            return


def read_direct(slack, channels, since: datetime, user_id: str, usergroup_id: str | None
                ) -> tuple[list[dict], list[tuple[str, str]]]:
    """(items, unreadable channels): the top-level messages that mention the person (or their group, when in
    rotation), same item shape as the Haiku read. A channel the bot cannot read is returned, not raised."""
    items, unreadable, oldest = [], [], f"{since.timestamp():.6f}"
    for name, cid in channels:
        try:
            for msg in _history_pages(slack, cid, oldest):
                if msg.get("thread_ts") not in (None, msg.get("ts")):
                    continue  # a reply, not a new post
                text = flatten(msg)
                if mentions(text, user_id, usergroup_id):
                    item = _item(slack, cid, msg, text)
                    if not is_release_message(item):
                        items.append(item)
        except SlackError as e:
            if not any(code in str(e) for code in UNREADABLE):
                raise
            unreadable.append((name, cid))
    return items, unreadable
