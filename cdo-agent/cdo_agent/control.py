"""The person's top-level messages in the review channel: `stop CDO` / `resume CDO` (CDO work only), `stop all` /
`resume all` (everything autonomous), `status CDO`,
`wake <KEY>` (pick up a thread the agent stopped watching), `cleanup <KEY>` (remove a fix's worktrees), `task: <ask>` (an ad-hoc task) and a look ask (`can you take a look on this - MES-1234`).

Only top-level messages from the person count. A control command must be the whole message (a little
punctuation or an emoji after it is fine); the newest command wins.
"""


from __future__ import annotations

import re

_COMMAND = re.compile(r"^\s*(stop|resume|status)\s+(cdo|all)(?::[a-z0-9_+\-]+:|[\W_])*$", re.IGNORECASE)


def parse_command(text: str) -> str | None:
    """stop_cdo | resume_cdo | stop_all | resume_all | status (`status CDO` and `status all` are the same), else None."""
    m = _COMMAND.match(text or "")
    if not m:
        return None
    verb, scope = m.group(1).lower(), m.group(2).lower()
    return "status" if verb == "status" else f"{verb}_{scope}"


def switches_text(meta: dict) -> str:
    """Both switches in one line. `paused` is the all-stop (it was the only switch before); `cdo_paused` is the CDO one."""
    if meta.get("paused"):
        return "Support: stopped (stop all), CDO: stopped (stop all)"
    return f"Support: running, CDO: {'stopped' if meta.get('cdo_paused') else 'running'}"


# Subtypes a person posts by typing; any other subtype (channel_name, channel_join, ...) is a Slack system
# message that only carries the person's user id and cannot be replied to.
_TYPED_SUBTYPES = (None, "file_share", "thread_broadcast", "me_message")


def _typed_by(m: dict, user_id: str) -> bool:
    return not m.get("bot_id") and m.get("user") == user_id and m.get("subtype") in _TYPED_SUBTYPES


def my_commands(messages: list[dict], user_id: str, after_ts: str) -> list[tuple[str, str]]:
    """(command, ts) for the person's own command messages after after_ts, oldest first."""
    out = []
    for m in sorted(messages, key=lambda m: float(m.get("ts", 0))):
        if float(m.get("ts", 0)) <= float(after_ts) or not _typed_by(m, user_id):
            continue
        cmd = parse_command(m.get("text", ""))
        if cmd:
            out.append((cmd, m["ts"]))
    return out


# `wake MES-123` or `wake T-20261006-1` (a task id), a little punctuation or an emoji after it is fine.
_WAKE = re.compile(r"^\s*wake\s+[`*<]*(T-\d{8}-\d+|[A-Z][A-Z0-9]+-\d+)(?::[a-z0-9_+\-]+:|[\W_])*$", re.IGNORECASE)


def parse_wake(text: str) -> str | None:
    """The ticket key or task id in a `wake <KEY>` message, upper-cased, else None."""
    m = _WAKE.match(text or "")
    return m.group(1).upper() if m else None


def my_wakes(messages: list[dict], user_id: str, after_ts: str) -> list[tuple[str, str]]:
    """(key, ts) for the person's own `wake <KEY>` messages after after_ts, oldest first."""
    out = []
    for m in sorted(messages, key=lambda m: float(m.get("ts", 0))):
        if float(m.get("ts", 0)) <= float(after_ts) or not _typed_by(m, user_id):
            continue
        key = parse_wake(m.get("text", ""))
        if key:
            out.append((key, m["ts"]))
    return out


# `cleanup MES-123`: remove the Phase 2 worktrees of that ticket now.
_CLEANUP = re.compile(r"^\s*cleanup\s+[`*<]*([A-Z][A-Z0-9]+-\d+)(?::[a-z0-9_+\-]+:|[\W_])*$", re.IGNORECASE)


def parse_cleanup(text: str) -> str | None:
    """The ticket key in a `cleanup <KEY>` message, upper-cased, else None."""
    m = _CLEANUP.match(text or "")
    return m.group(1).upper() if m else None


def my_cleanups(messages: list[dict], user_id: str, after_ts: str) -> list[tuple[str, str]]:
    """(key, ts) for the person's own top-level `cleanup <KEY>` messages after after_ts, oldest first."""
    out = []
    for m in sorted(messages, key=lambda m: float(m.get("ts", 0))):
        if float(m.get("ts", 0)) <= float(after_ts) or not _typed_by(m, user_id):
            continue
        if m.get("thread_ts") not in (None, m.get("ts")):
            continue
        key = parse_cleanup(m.get("text", ""))
        if key:
            out.append((key, m["ts"]))
    return out


_TASK = re.compile(r"^\s*task\s*:\s*(\S.*)$", re.IGNORECASE | re.DOTALL)


def parse_task(text: str) -> str | None:
    """The ask in a `task: <ask>` message, else None."""
    m = _TASK.match(text or "")
    return m.group(1).strip() if m else None


def my_tasks(messages: list[dict], user_id: str, after_ts: str) -> list[tuple[str, str]]:
    """(ask, ts) for the person's own top-level `task:` messages after after_ts, oldest first.
    A thread reply that was also sent to the channel is not top-level, so it never starts a task."""
    out = []
    for m in sorted(messages, key=lambda m: float(m.get("ts", 0))):
        if float(m.get("ts", 0)) <= float(after_ts) or not _typed_by(m, user_id):
            continue
        if m.get("thread_ts") not in (None, m.get("ts")):
            continue
        ask = parse_task(m.get("text", ""))
        if ask:
            out.append((ask, m["ts"]))
    return out


# A "look" ask: `can you take a look on this - MES-1234`, `take a look: <Slack link>`, `pls look at AW-12`.
_LOOK = re.compile(
    r"^\s*(?:(?:can|could)\s+you\s+(?:(?:pls|please)\s+)?(?:take|have)\s+a\s+look"
    r"|(?:(?:pls|please)\s+)?(?:take|have)\s+a\s+look"
    r"|(?:pls|please)\s+look\s+at)(?![A-Za-z0-9])"
    r"(?:\s+(?:on|at)(?:\s+(?:this|these))?|\s+(?:this|these))?"
    r"[\s\-:–—,.?!]*(\S.*)$", re.IGNORECASE | re.DOTALL)
_FILLER = re.compile(r"^(?:(?:on|at)\s+)?(?:this|these)?[\s?!.]*$", re.IGNORECASE)


def parse_look(text: str) -> str | None:
    """What the person wants looked at in a `can you take a look ...` message, else None."""
    m = _LOOK.match(text or "")
    if not m:
        return None
    content = m.group(1).strip()
    return None if _FILLER.match(content) else content


def my_looks(messages: list[dict], user_id: str, after_ts: str) -> list[tuple[str, str]]:
    """(content, ts) for the person's own top-level look asks after after_ts, oldest first."""
    out = []
    for m in sorted(messages, key=lambda m: float(m.get("ts", 0))):
        if float(m.get("ts", 0)) <= float(after_ts) or not _typed_by(m, user_id):
            continue
        if m.get("thread_ts") not in (None, m.get("ts")):
            continue
        content = parse_look(m.get("text", ""))
        if content:
            out.append((content, m["ts"]))
    return out


def my_unrecognised(messages: list[dict], user_id: str, after_ts: str) -> list[tuple[str, str]]:
    """(text, ts) for the person's own top-level messages after after_ts that no command parser recognises
    (and that are not empty), oldest first."""
    out = []
    for m in sorted(messages, key=lambda m: float(m.get("ts", 0))):
        if float(m.get("ts", 0)) <= float(after_ts) or not _typed_by(m, user_id):
            continue
        if m.get("thread_ts") not in (None, m.get("ts")):
            continue
        text = m.get("text") or ""
        if text.strip() and not any(p(text) for p in (parse_command, parse_task, parse_look, parse_wake, parse_cleanup)):
            out.append((text, m["ts"]))
    return out


_HINT_REPLY = re.compile(r"[`*_\s]*([A-Za-z]+)[`*_\s.!?,:;]*$")


def hint_answer(text: str) -> str | None:
    """`task` (also `look`) or `skip` from a reply to a hint, case-insensitive, ignoring backticks and trailing
    punctuation; anything else is None."""
    m = _HINT_REPLY.match(text or "")
    word = m.group(1).lower() if m else ""
    return {"task": "task", "look": "task", "skip": "skip"}.get(word)


_KEY = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]+-\d+)(?![A-Za-z0-9])")
_NOT_PROJECTS = {"UTF", "ISO", "SHA", "AES", "RSA", "TLS", "SSL", "HTTP", "HTTPS", "RFC", "COVID", "MD"}


def find_keys(text: str) -> list[str]:
    """Jira keys in the text (any project, also inside a Slack <url|KEY> link), in order, without repeats."""
    keys = []
    for k in _KEY.findall(text or ""):
        if k.split("-")[0] not in _NOT_PROJECTS and k not in keys:
            keys.append(k)
    return keys
