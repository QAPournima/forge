"""Detect an open Claude, OpenCode, or Cursor session and attach the FORGE workflow."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

HOST_LABELS = {
    "claude": "Claude",
    "opencode": "OpenCode",
    "cursor": "Cursor",
    "standalone": "FORGE",
}

WORKFLOW = (
    "specify",
    "validate",
    "develop",
    "support",
    "start",
    "approve",
    "change",
    "skip",
    "status",
)


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def parent_names(limit: int = 8) -> list[str]:
    names = []
    pid = os.getppid()
    for _ in range(limit):
        if pid <= 1:
            break
        name, parent = _process(pid)
        if name:
            names.append(name.lower())
        if parent <= 1 or parent == pid:
            break
        pid = parent
    return names


def detect_session(env: dict | None = None, parents: list[str] | None = None,
                   force: str = "") -> dict:
    """Attach only when this terminal already belongs to an open LLM session."""
    env = env if env is not None else os.environ
    parents = parents if parents is not None else parent_names()
    forced = (force or env.get("FORGE_SESSION") or "").strip().lower()
    if forced in {"standalone", "forge"}:
        return _session("standalone", "forced")
    if forced == "attach":
        detected = detect_session(env, parents, force="")
        if detected["mode"] == "attach":
            return detected
        return _session("cursor", "forced")
    if forced in HOST_LABELS and forced != "standalone":
        return _session(forced, "forced")
    if _claude(env, parents):
        return _session("claude", "open session")
    if _opencode(env, parents):
        return _session("opencode", "open session")
    if _cursor(env, parents):
        return _session("cursor", "open session")
    return _session("standalone", "no open LLM session")


def attach_workflow(session: dict, root: Path | None = None, python: str = "") -> dict:
    """Write project files so the open LLM session can run the FORGE workflow."""
    root = root or project_root()
    python = python or sys.executable
    folder = root / ".forge"
    folder.mkdir(exist_ok=True)
    record = {
        "mode": session["mode"],
        "host": session["host"],
        "label": session["label"],
        "workflow": list(WORKFLOW),
        "commands": [
            "specify SPEC-12",
            "validate NOR-1042",
            "develop NOR-1042",
            "support <what the customer hit>",
            "start",
            "approve",
            "skip",
            "status",
        ],
    }
    (folder / "session.json").write_text(json.dumps(record, indent=2) + "\n")
    if session["mode"] == "attach":
        _write_claude_mcp(root, python)
        _write_opencode_mcp(root, python)
        _write_brief(folder, session)
    return record


def banner(session: dict) -> str:
    if session["mode"] == "attach":
        return (
            f"FORGE\n"
            f"Attached to the open {session['label']} session.\n"
            f"The same workflow is now in this session: specify, validate, develop, support, start, approve, skip.\n"
            f"Type a command, or help. exit leaves FORGE and keeps the {session['label']} session open."
        )
    return (
        "FORGE\n"
        "No open LLM session. This is a FORGE-only session.\n"
        "The same workflow runs here: specify, validate, develop, support, start, approve, skip.\n"
        "Type a command, or help. exit leaves the session."
    )


def _session(host: str, reason: str) -> dict:
    mode = "standalone" if host == "standalone" else "attach"
    return {
        "mode": mode,
        "host": host,
        "label": HOST_LABELS[host],
        "reason": reason,
    }


def _claude(env: dict, parents: list[str]) -> bool:
    if env.get("CLAUDECODE") or env.get("CLAUDE_CODE_ENTRYPOINT") or env.get("CLAUDE_CODE"):
        return True
    return any(name == "claude" or name.startswith("claude ") for name in parents)


def _opencode(env: dict, parents: list[str]) -> bool:
    if any(key.startswith("OPENCODE") for key in env):
        return True
    return any(name == "opencode" or name.startswith("opencode ") for name in parents)


def _cursor(env: dict, parents: list[str]) -> bool:
    if env.get("CURSOR_AGENT") or env.get("CURSOR_CONVERSATION_ID") or env.get("CURSOR_SESSION"):
        return True
    return any("cursor" in name for name in parents)


def _process(pid: int) -> tuple[str, int]:
    if os.name == "nt":
        return "", 0
    try:
        output = subprocess.check_output(
            ["ps", "-o", "ppid=,comm=", "-p", str(pid)],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return "", 0
    parts = output.split(None, 1)
    if len(parts) != 2:
        return "", 0
    try:
        return parts[1], int(parts[0])
    except ValueError:
        return parts[1], 0


def _mcp_command(python: str) -> list[str]:
    return [python, "-m", "ondemand.mcp"]


def _write_claude_mcp(root: Path, python: str) -> None:
    path = root / ".mcp.json"
    data = _read_json(path)
    servers = data.setdefault("mcpServers", {})
    servers["forge"] = {
        "command": python,
        "args": ["-m", "ondemand.mcp"],
        "env": {"PYTHONPATH": str(root / "src")},
    }
    path.write_text(json.dumps(data, indent=2) + "\n")


def _write_opencode_mcp(root: Path, python: str) -> None:
    path = root / "opencode.json"
    data = _read_json(path)
    data.setdefault("$schema", "https://opencode.ai/config.json")
    servers = data.setdefault("mcp", {}).setdefault("servers", {})
    servers["forge"] = {
        "type": "local",
        "command": _mcp_command(python),
        "cwd": str(root),
        "environment": {"PYTHONPATH": str(root / "src")},
    }
    path.write_text(json.dumps(data, indent=2) + "\n")


def _write_brief(folder: Path, session: dict) -> None:
    (folder / "ATTACH.md").write_text(
        f"# FORGE workflow attached to {session['label']}\n\n"
        "Use the same sentences as Slack:\n\n"
        "- `qualityhub specify SPEC-12`\n"
        "- `qualityhub validate NOR-1042`\n"
        "- `qualityhub develop NOR-1042`\n"
        "- `qualityhub support <what the customer hit>`\n"
        "- `start`, `approve`, `change: ...`, `skip`, `status`\n\n"
        "MCP tools: `forge_command` and `forge_status`.\n"
        "Reload MCP in the open session if the tools are not visible yet.\n"
    )


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
