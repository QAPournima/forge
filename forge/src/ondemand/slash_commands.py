"""Quick slash commands for the FORGE terminal session."""

from __future__ import annotations

COMMANDS = (
    ("/help", "Show commands"),
    ("/exit", "Leave the session"),
    ("/quit", "Leave the session"),
    ("/q", "Leave the session"),
    ("/model", "Show agent models"),
    ("/status", "Show current work"),
    ("/aidlc", "Show the AI-DLC"),
    ("/session", "Show this session"),
    ("/clear", "Clear the session text"),
)


def slash_menu(typed: str) -> list[str]:
    typed = (typed or "").strip().lower()
    if not typed.startswith("/"):
        return []
    rows = []
    for name, help_text in COMMANDS:
        if name.startswith(typed) or typed == "/":
            rows.append(f"{name}  {help_text}")
    return rows or ["No matching command"]


def resolve_slash(typed: str) -> str:
    typed = (typed or "").strip().lower()
    if not typed.startswith("/"):
        return ""
    if typed == "/":
        return "/help"
    exact = [name for name, _help in COMMANDS if name == typed]
    if exact:
        return exact[0]
    matches = [name for name, _help in COMMANDS if name.startswith(typed)]
    if len(matches) == 1:
        return matches[0]
    return typed


def model_lines(data: dict) -> list[str]:
    if "agents" in data:
        lines = ["Agent models"]
        for row in data["agents"]:
            lines.append(f"{row['name']}  {row['route']}  {row['model']}")
        return lines
    if data.get("sdlc") and any(row.get("model") for row in data["sdlc"]):
        lines = ["Agent models"]
        for row in data["sdlc"]:
            lines.append(f"{row['agent']}  {row['stage']}  {row.get('model') or 'Not recorded'}")
        return lines
    return ["This role cannot view agent models."]
