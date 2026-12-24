"""Shared FORGE chat for the terminal session and the IDE panel."""

from __future__ import annotations

import json
import os
from pathlib import Path


def chat_path(root: Path | None = None) -> Path:
    return (root or Path.cwd()) / ".forge" / "chat.json"


def mark_terminal_session(open_: bool, root: Path | None = None) -> Path:
    """Tell the IDE to show the AI-DLC sidebar while the terminal session is open."""
    path = (root or Path.cwd()) / ".forge" / "terminal.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"open": bool(open_)}) + "\n")
    return path


def load_chat(root: Path | None = None) -> dict:
    path = chat_path(root)
    if not path.is_file():
        return {"messages": [], "orchestrator": "", "cwd": _cwd()}
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {"messages": [], "orchestrator": "", "cwd": _cwd()}
    messages = data.get("messages") if isinstance(data, dict) else []
    return {
        "messages": [row for row in messages if isinstance(row, dict) and row.get("text")],
        "orchestrator": str((data or {}).get("orchestrator") or ""),
        "cwd": str((data or {}).get("cwd") or _cwd()),
    }


def save_chat(messages: list[dict], orchestrator: str = "", root: Path | None = None) -> Path:
    path = chat_path(root)
    path.parent.mkdir(exist_ok=True)
    payload = {
        "messages": messages[-200:],
        "orchestrator": orchestrator,
        "cwd": _cwd(),
    }
    path.write_text(json.dumps(payload, indent=2) + "\n")
    return path


def replace_chat(lines: list[str], orchestrator: str = "", root: Path | None = None) -> Path:
    messages = [{"role": "forge", "text": line} for line in lines if line]
    return save_chat(messages, orchestrator, root)


def append_chat(text: str, role: str = "forge", orchestrator: str = "", root: Path | None = None) -> dict:
    data = load_chat(root)
    for line in (text or "").splitlines() or [""]:
        if line:
            data["messages"].append({"role": role, "text": line})
    save_chat(data["messages"], orchestrator or data.get("orchestrator") or "", root)
    return load_chat(root)


def _cwd() -> str:
    path = os.getcwd()
    home = os.path.expanduser("~")
    if path == home:
        return "~"
    if path.startswith(home + os.sep):
        return "~" + path[len(home):]
    return path
