"""Ticket and MR readers for the planner: a Jira issue and a GitLab MR as plain dicts."""

from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BOT_MARKER = "\U0001F916"  # the tool footer tag on every comment we post


def is_bot_comment(c: dict) -> bool:
    author = c.get("author") or {}
    if (author.get("accountType") or "").lower() == "app":
        return True
    body = c.get("body")
    text = body if isinstance(body, str) else json.dumps(body or "")
    return BOT_MARKER in text


def ticket_from_issue(issue: dict) -> dict:
    f = issue.get("fields") or {}
    comments = [{"author": (c.get("author") or {}).get("displayName", "?"), "body": c.get("body"), "created": c.get("created") or ""}
                for c in ((f.get("comment") or {}).get("comments") or []) if not is_bot_comment(c)]
    return {"key": issue.get("key", ""), "type": (f.get("issuetype") or {}).get("name", ""), "labels": f.get("labels") or [],
            "summary": f.get("summary") or "", "description": f.get("description") or "", "comments": comments}


def _context(gl, method: str, mr: dict) -> list[dict] | None:
    """None when the read failed, so the planner is told instead of seeing an MR with no decisions."""
    try:
        return list(getattr(gl, method)(mr["project"], mr["iid"]) or [])
    except Exception:  # noqa: BLE001 - context only: the diff decides the run
        return None


def change_for(m: dict, gl) -> dict:
    """One MR as the planner reads it."""
    ch = gl.mr_changes(m["project"], m["iid"])
    # description, commits and notes are context for the planner only: the hash stays diff-only, so a new comment
    # never invalidates a saved pack. A failed read leaves them empty and named in context_unread, never fails the run.
    commits, notes = _context(gl, "mr_commits", m), _context(gl, "mr_notes", m)
    change = {"repo": m["project"], "title": m.get("title", ""), "description": m.get("description") or "",
              "commits": commits or [], "notes": notes or [],
              "files": ch.get("files", []), "diff": ch.get("diff", ""), "truncated": bool(ch.get("truncated")),
              "hash": ch["hash"]}
    unread = [name for name, got in (("commits", commits), ("notes", notes)) if got is None]
    if unread:
        change["context_unread"] = unread
    return change
