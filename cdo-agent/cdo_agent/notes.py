"""Notes about untracked requests: each one waits in its own thread for a `look` reply from the person.

A small file in the state dir (`_notes.json`) keeps the notes that can still be answered, newest last.
"""

from __future__ import annotations

import json
import re

from cdo_agent import gate1

MAX_NOTES = 50
# `look`, a little punctuation or an emoji after it is fine (same shape as gate1's approve / skip).
_LOOK = re.compile(r"^\s*look(?::[_+\-]*[a-z0-9][a-z0-9_+\-]*:|[\W_])*$", re.IGNORECASE)
HINT = "Reply `look` to have me investigate this, or ignore it."


def _path(store):
    return store.state_dir / "_notes.json"


def load(store) -> list[dict]:
    p = _path(store)
    try:
        return json.loads(p.read_text()) if p.is_file() else []
    except ValueError:  # an unreadable file is the same as no notes
        return []


def save(store, notes: list[dict]) -> None:
    p = _path(store)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(notes[-MAX_NOTES:], indent=2))
    tmp.replace(p)


def add(store, note: dict) -> None:
    save(store, load(store) + [note])


def is_look(text: str) -> bool:
    return bool(_LOOK.match(text or ""))


def owner_replies(replies: list[dict], user_id: str, after_ts: str) -> list[dict]:
    """The person's own replies after after_ts, oldest first (not the agent's, not another user's)."""
    if not user_id:
        return []
    return sorted((r for r in replies
                   if r.get("user") == user_id and not r.get("bot_id")
                   and not (r.get("text") or "").startswith(gate1.AGENT_MARK)
                   and float(r.get("ts", 0)) > float(after_ts)), key=lambda r: float(r["ts"]))
