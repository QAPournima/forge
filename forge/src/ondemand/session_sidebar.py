"""Session sidebar details, filtered by the signed-in role and permissions."""

from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from ondemand.access import PERMISSIONS, ROLES, permission_keys
from ondemand.admin import _display_name, verify_password
from ondemand.llm_providers import AGENT_ROUTES

VERSION = "0.1.0"
PLANET_NAMES = {
    "requirements": "Mercury",
    "planning": "Venus",
    "development": "Earth",
    "review": "Mars",
    "qa": "Jupiter",
    "reporting": "Saturn",
}
SDLC_STAGES = (
    ("requirements", "Requirements"),
    ("planning", "Planning"),
    ("development", "Development"),
    ("review", "Review"),
    ("qa", "QA"),
    ("reporting", "Reporting"),
)
ROLE_LABELS = dict(ROLES)
PERMISSION_LABELS = {key: label for key, label, _sensitive in PERMISSIONS}
ANSI = re.compile(r"\033\[[0-9;]*m")
SPEC_STAGE = {
    "choose": ("requirements", False),
    "queued": ("requirements", True),
    "auto": ("requirements", True),
    "prd": ("requirements", False),
    "WAITING_PRD_APPROVAL": ("requirements", False),
    "note_prd": ("requirements", False),
    "tickets": ("planning", False),
    "note_tickets": ("planning", False),
    "code": ("development", False),
    "note_code": ("development", False),
    "offer_qa": ("review", False),
    "testing": ("qa", True),
}
DEV_STAGE = {
    "queued": ("development", True),
    "plan": ("development", False),
    "change": ("development", False),
    "note_plan": ("development", False),
    "note_change": ("development", False),
    "offer_test": ("qa", False),
}
REQUEST_STAGE = {
    "choose": ("qa", False),
    "plan": ("qa", False),
    "queued": ("qa", True),
    "running": ("qa", True),
}
def session_sidebar(store, email: str, password: str, session: dict | None = None) -> dict:
    """Return sidebar data for one signed-in user. Secrets are never included."""
    session = session or {}
    email = (email or "").strip().lower()
    password = password or ""
    if not email or not password:
        return _unsigned(session, "Sign in with FORGE_SESSION_EMAIL and FORGE_SESSION_PASSWORD.")
    user = _signed_in(store, email, password)
    if user is None:
        return _unsigned(session, "Email or password is incorrect.")
    allowed = permission_keys(store.conn, user["organisation_id"], user["role_key"])
    data = {
        "ok": True,
        "signed_in": True,
        "status": _status(store),
        "version": VERSION,
        "session": session.get("label") or "FORGE",
        "mode": session.get("mode") or "standalone",
        "name": _display_name(user.get("name"), user["email"]),
        "email": user["email"],
        "role": ROLE_LABELS.get(user["role_key"], user["role_key"]),
        "role_key": user["role_key"],
        "permissions": [PERMISSION_LABELS.get(key, key) for key in allowed],
        "cwd": os.getcwd(),
    }
    if "run_workflows" in allowed:
        data["workflow"] = [
            "specify", "validate", "develop", "support", "start", "approve", "skip", "status",
        ]
    if "connect_integrations" in allowed:
        data["mcp"] = _mcp_rows(store, user["organisation_id"])
    if "view_ai_usage" in allowed:
        data["usage"] = _usage(store, user["organisation_id"])
    if "access_forge" in allowed:
        flow = _flow(store, user["organisation_id"])
        data["flow"] = flow
        data["sdlc"] = _sdlc(store, user["organisation_id"], allowed, flow)
        data["status"] = "In progress" if flow["running"] else data["status"]
    if "run_agents" in allowed or "manage_ai_providers" in allowed:
        data["agents"] = _agents(store, user["organisation_id"], allowed)
    return data


def write_sidebar_snapshot(data: dict, root: Path | None = None) -> Path:
    """Save the role sidebar for the IDE panel. Secrets are not written."""
    root = root or Path.cwd()
    folder = root / ".forge"
    folder.mkdir(exist_ok=True)
    path = folder / "sidebar.json"
    if path.is_file() and not data.get("signed_in"):
        try:
            previous = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            previous = {}
        if previous.get("signed_in"):
            return path
    payload = {
        "signed_in": bool(data.get("signed_in")),
        "status": data.get("status") or "Idle",
        "role": data.get("role") or "",
        "lines": [ANSI.sub("", line) for line in render_sidebar(data, width=42)],
    }
    path.write_text(json.dumps(payload, indent=2) + "\n")
    return path


def render_sidebar(data: dict, width: int = 42, flash: bool = False, tick: int = 0) -> list[str]:
    lines = [
        data.get("status") or "Idle",
        data.get("role") or data.get("session") or "FORGE",
    ]
    if not data.get("signed_in"):
        lines.append(data.get("note") or "Not signed in.")
        return [_clip(line, width) for line in lines]
    if data.get("sdlc"):
        flow = data.get("flow") or {}
        lines.extend(["", "AI-DLC"])
        lines.append(f"Current  {flow.get('current') or 'Idle'}")
        lines.append(f"Requests  {flow.get('requests', '0')} at a time")
        lines.append(f"Duration  {flow.get('duration') or 'Not recorded'}")
        current_action = ""
        for row in data["sdlc"]:
            mark = "•"
            if row.get("current"):
                mark = "▶" if (not flash or tick % 2 == 0) else "▷"
                current_action = row.get("action") or ""
            line = f"{mark} {row['stage']}  {row['agent']}"
            if row.get("model") and row["model"] != "Not recorded":
                line = f"{line}  {row['model']}"
            if row.get("current") and flash and tick % 2 == 0:
                line = f"\033[5;7m{line}\033[0m"
            elif row.get("current"):
                line = f"\033[1m{line}\033[0m"
            lines.append(line)
        if current_action:
            lines.append(current_action)
    if "usage" in data:
        lines.extend(["", f"Usage  {data['usage'].get('requests') or 'Not recorded'}"])
    if "mcp" in data:
        ready = next((row["status"] for row in data["mcp"] if row.get("name") == "forge"), "Ready")
        lines.append(f"MCP  {ready}")
    return [_clip(line, width) for line in lines]


def render_session_screen(banner: str, sidebar: list[str], columns: int | None = None) -> str:
    columns = columns or shutil.get_terminal_size((100, 24)).columns
    left = banner.splitlines() or [""]
    if columns < 78:
        return "\n".join(left + ["", *sidebar])
    side_width = min(42, max(32, columns // 3))
    left_width = columns - side_width - 3
    height = max(len(left), len(sidebar))
    rows = []
    for index in range(height):
        left_text = _clip(left[index] if index < len(left) else "", left_width)
        right_text = sidebar[index] if index < len(sidebar) else ""
        rows.append(f"{left_text:<{left_width}} | {right_text}")
    return "\n".join(rows)


def _unsigned(session: dict, note: str) -> dict:
    return {
        "ok": False,
        "signed_in": False,
        "status": "Idle",
        "version": VERSION,
        "session": session.get("label") or "FORGE",
        "mode": session.get("mode") or "standalone",
        "note": note,
        "cwd": os.getcwd(),
    }


def _signed_in(store, email: str, password: str) -> dict | None:
    with store._lock:
        user = store.conn.execute(
            "SELECT id, email, name, password_hash, status FROM users WHERE email = ?",
            (email,),
        ).fetchone()
        if user is None or user["status"] != "active" or not verify_password(password, user["password_hash"]):
            return None
        membership = store.conn.execute(
            """SELECT organisation_id, role_key FROM memberships
               WHERE user_id = ? ORDER BY id LIMIT 1""",
            (user["id"],),
        ).fetchone()
    if membership is None:
        return None
    return {
        "id": user["id"],
        "email": user["email"],
        "name": user["name"],
        "organisation_id": membership["organisation_id"],
        "role_key": membership["role_key"],
    }


def _status(store) -> str:
    with store._lock:
        running = store.conn.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE status IN ('queued', 'running')"
        ).fetchone()["n"]
    return "In progress" if running else "Idle"


def _mcp_rows(store, organisation_id: int) -> list[dict]:
    rows = [{"name": "forge", "status": "Ready"}]
    with store._lock:
        stored = store.conn.execute(
            """SELECT name, status, category FROM integrations
               WHERE organisation_id = ? ORDER BY id""",
            (organisation_id,),
        ).fetchall()
    for row in stored:
        rows.append({"name": row["name"], "status": row["status"] or "Not recorded"})
    return rows


def _usage(store, organisation_id: int) -> dict:
    with store._lock:
        totals = store.conn.execute(
            """SELECT COUNT(*) AS calls,
                      COALESCE(SUM(COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0)), 0) AS tokens,
                      COALESCE(SUM(estimated_cost), 0) AS cost
               FROM usage_events WHERE organisation_id = ?""",
            (organisation_id,),
        ).fetchone()
        models = store.conn.execute(
            """SELECT COALESCE(model_id, 'Not recorded') AS model_id, COUNT(*) AS calls
               FROM usage_events WHERE organisation_id = ?
               GROUP BY model_id ORDER BY calls DESC, model_id""",
            (organisation_id,),
        ).fetchall()
    if not totals["calls"]:
        return {
            "requests": "Not recorded",
            "tokens": "Not recorded",
            "cost": "Not recorded",
            "cache": "Not recorded",
            "models": [],
        }
    return {
        "requests": str(totals["calls"]),
        "tokens": str(totals["tokens"]),
        "cost": f"{totals['cost']:.4f}",
        "cache": "Not recorded",
        "models": [{"model": row["model_id"], "requests": f"{row['calls']} requests"} for row in models],
    }


def _agents(store, organisation_id: int, allowed: list[str] | None = None) -> list[dict]:
    allowed = allowed or []
    with store._lock:
        names = {
            row["agent_key"]: row["display_name"]
            for row in store.conn.execute(
                "SELECT agent_key, display_name FROM agent_names WHERE organisation_id = ?",
                (organisation_id,),
            ).fetchall()
        }
        routes = {
            row["agent_key"]: row
            for row in store.conn.execute(
                """SELECT r.agent_key, r.model_id, p.name AS provider_name
                   FROM model_routes r
                   LEFT JOIN ai_providers p ON p.id = r.provider_id
                   WHERE r.organisation_id = ?""",
                (organisation_id,),
            ).fetchall()
        }
    rows = []
    for key, _kind in AGENT_ROUTES:
        route = routes.get(key)
        provider = route["provider_name"] if route and route["provider_name"] else "Not recorded"
        model_id = route["model_id"] if route and route["model_id"] else "Not recorded"
        model = "Not recorded"
        if route and (route["model_id"] or route["provider_name"]):
            model = " · ".join(part for part in (route["provider_name"], route["model_id"]) if part)
        rows.append({
            "name": names.get(key) or PLANET_NAMES[key],
            "route": key,
            "provider": provider,
            "model_id": model_id,
            "model": model,
            "action": _role_action(key, allowed),
        })
    return rows


def _sdlc(store, organisation_id: int, allowed: list[str], flow: dict | None = None) -> list[dict]:
    agents = {row["route"]: row for row in _agents(store, organisation_id, allowed)}
    show_models = "run_agents" in allowed or "manage_ai_providers" in allowed
    flow = flow or {}
    rows = []
    for key, stage in SDLC_STAGES:
        agent = agents[key]
        current = flow.get("stage") == key
        running = bool(current and flow.get("running"))
        row = {
            "key": key,
            "stage": stage,
            "agent": agent["name"],
            "action": _role_action(key, allowed),
            "current": current,
            "running": running,
            "state": "Running" if running else "Waiting" if current else "",
        }
        if show_models:
            row["model"] = agent["model"]
            row["provider"] = agent.get("provider") or "Not recorded"
            row["model_id"] = agent.get("model_id") or "Not recorded"
        rows.append(row)
    return rows


def _flow(store, organisation_id: int) -> dict:
    current = None
    with store._lock:
        specs = store.conn.execute(
            """SELECT id, brief, status, created_at FROM specifications
               WHERE organisation_id = ? ORDER BY id DESC""",
            (organisation_id,),
        ).fetchall()
        developments = store.conn.execute(
            """SELECT id, ticket, status, created_at FROM developments
               WHERE organisation_id = ? ORDER BY id DESC""",
            (organisation_id,),
        ).fetchall()
        requests = store.conn.execute(
            """SELECT id, public_id, status, started_at, created_at FROM requests
               WHERE organisation_id = ? ORDER BY id DESC""",
            (organisation_id,),
        ).fetchall()
        jobs = store.conn.execute(
            """SELECT id, request_id, status, started_at, created_at FROM jobs
               WHERE organisation_id = ? AND status IN ('queued', 'running')
               ORDER BY id DESC""",
            (organisation_id,),
        ).fetchall()
        request_count = store.conn.execute(
            """SELECT COUNT(*) AS n FROM requests
               WHERE organisation_id = ? AND status IN ('queued', 'running')""",
            (organisation_id,),
        ).fetchone()["n"]
        spec_count = store.conn.execute(
            """SELECT COUNT(*) AS n FROM specifications
               WHERE organisation_id = ? AND status IN ('queued', 'auto', 'testing')""",
            (organisation_id,),
        ).fetchone()["n"]
        dev_count = store.conn.execute(
            """SELECT COUNT(*) AS n FROM developments
               WHERE organisation_id = ? AND status = 'queued'""",
            (organisation_id,),
        ).fetchone()["n"]
    for row in specs:
        mapped = SPEC_STAGE.get(row["status"])
        if mapped:
            current = _pick(current, mapped[0], mapped[1], row["created_at"], row["brief"])
    for row in developments:
        mapped = DEV_STAGE.get(row["status"])
        if mapped:
            current = _pick(current, mapped[0], mapped[1], row["created_at"], row["ticket"])
    for row in requests:
        mapped = REQUEST_STAGE.get(row["status"])
        if mapped:
            started = row["started_at"] or row["created_at"]
            current = _pick(current, mapped[0], mapped[1], started, row["public_id"])
    if jobs and current is None:
        job = jobs[0]
        current = _pick(None, "qa", True, job["started_at"] or job["created_at"], "QA")
    elif jobs and current and not current["running"]:
        job = jobs[0]
        current = _pick(current, "qa", True, job["started_at"] or job["created_at"], "QA")
    requests_at_a_time = request_count + spec_count + dev_count
    if not current:
        return {
            "stage": "",
            "current": "Idle",
            "running": False,
            "requests": str(requests_at_a_time),
            "duration": "Not recorded",
            "brief": "",
        }
    stage_name = dict(SDLC_STAGES)[current["stage"]]
    state = "Running" if current["running"] else "Waiting"
    return {
        "stage": current["stage"],
        "current": f"{stage_name} · {state}",
        "running": current["running"],
        "requests": str(requests_at_a_time),
        "duration": _duration(current["started"]),
        "brief": current["brief"],
    }


def _pick(current: dict | None, stage: str, running: bool, started: str, brief: str) -> dict:
    candidate = {"stage": stage, "running": running, "started": started or "", "brief": brief or ""}
    if current is None:
        return candidate
    if running and not current["running"]:
        return candidate
    return current


def _duration(started: str) -> str:
    if not started:
        return "Not recorded"
    try:
        stamp = datetime.fromisoformat(started)
    except ValueError:
        return "Not recorded"
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    seconds = max(0, int((datetime.now(timezone.utc) - stamp).total_seconds()))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f"{days}d {hours:02d}h"
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def _role_action(stage: str, allowed: list[str]) -> str:
    can_run = "run_workflows" in allowed
    can_approve = "approve_changes" in allowed
    can_test = "run_tests" in allowed
    can_code = "create_pull_requests" in allowed
    if stage == "requirements":
        if can_run and can_approve:
            return "Run specify and approve the PRD"
        if can_run:
            return "Run specify"
        return "View requirements"
    if stage == "planning":
        if can_run and can_approve:
            return "Plan tickets and approve them"
        if can_run:
            return "Plan tickets"
        return "View tickets"
    if stage == "development":
        if (can_run or can_code) and can_approve:
            return "Develop the change and approve the draft"
        if can_run or can_code:
            return "Develop the change"
        return "View development"
    if stage == "review":
        if can_approve:
            return "Approve, request a change, or skip"
        if can_run:
            return "Follow the review"
        return "View review"
    if stage == "qa":
        if can_test and can_approve:
            return "Run validate and approve the result"
        if can_test:
            return "Run validate"
        return "View QA"
    if can_approve:
        return "View reports and sign off"
    return "View reports"


def _clip(text: str, width: int) -> str:
    text = text or ""
    visible = ANSI.sub("", text)
    if len(visible) <= width:
        return text
    clipped = visible[: max(0, width - 1)] + "…"
    if text.startswith("\033["):
        return f"\033[1m{clipped}\033[0m" if "\033[5;7m" not in text else f"\033[5;7m{clipped}\033[0m"
    return clipped
