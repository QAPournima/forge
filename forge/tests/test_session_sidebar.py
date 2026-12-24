"""Session sidebar shows stored details for the signed-in role."""

from datetime import datetime, timezone

from fastapi.testclient import TestClient

from ondemand.admin import bootstrap_admin, hash_password
from ondemand.app import create_app
from ondemand.session_sidebar import render_sidebar, render_session_screen, session_sidebar, write_sidebar_snapshot
from ondemand.session_tui import PROMPT, SessionScreen, _left_cell, _right_cell, orchestrator_line, wrap_input
from ondemand.store import Store
from types import SimpleNamespace


def _store(tmp_path):
    store = Store(tmp_path / "ondemand.sqlite")
    bootstrap_admin(store, email="admin@example.com", password="correct-horse")
    return store


def _add_user(store, email, password, role):
    now = datetime.now(timezone.utc).isoformat()
    org = store.conn.execute("SELECT id FROM organisations WHERE slug = 'default'").fetchone()["id"]
    workspace = store.conn.execute(
        "SELECT id FROM workspaces WHERE organisation_id = ? AND slug = 'default'", (org,)
    ).fetchone()["id"]
    store.conn.execute(
        "INSERT INTO users (email, password_hash, status, created_at, name) VALUES (?, ?, 'active', ?, ?)",
        (email, hash_password(password), now, email.split("@", 1)[0]),
    )
    user_id = store.conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()["id"]
    store.conn.execute(
        """INSERT INTO memberships (user_id, organisation_id, workspace_id, role_key, created_at)
           VALUES (?, ?, ?, ?, ?)""",
        (user_id, org, workspace, role, now),
    )
    store.conn.commit()
    return org


def test_owner_sidebar_shows_usage_mcp_and_agents(tmp_path):
    store = _store(tmp_path)
    _add_user(store, "owner@example.com", "owner-password", "organisation_admin")
    data = session_sidebar(store, "owner@example.com", "owner-password", {"label": "Cursor", "mode": "attach"})
    assert data["signed_in"] is True
    assert data["role"] == "Owner"
    assert "View AI usage and costs" in data["permissions"]
    assert data["usage"]["cost"] == "Not recorded"
    assert data["mcp"][0] == {"name": "forge", "status": "Ready"}
    assert data["agents"][0]["name"] == "Mercury"
    assert data["agents"][0]["action"] == "Run specify and approve the PRD"
    assert [row["stage"] for row in data["sdlc"]] == [
        "Requirements", "Planning", "Development", "Review", "QA", "Reporting",
    ]
    assert data["sdlc"][3]["action"] == "Approve, request a change, or skip"
    text = "\n".join(render_sidebar(data, width=48))
    assert "Owner" in text
    assert "Usage  Not recorded" in text
    assert "AI-DLC" in text
    assert "Requests  0 at a time" in text
    assert "Duration  Not recorded" in text
    assert "Requirements  Mercury" in text
    snapshot = write_sidebar_snapshot(data, tmp_path)
    saved = snapshot.read_text()
    assert "Owner" in saved
    assert "AI-DLC" in saved
    assert "password" not in saved
    assert "Run specify and approve the PRD" not in text
    assert "Permissions" not in text
    assert "Agent models" not in text
    assert "LLM usage" not in text


def test_developer_sidebar_hides_usage_and_mcp(tmp_path):
    store = _store(tmp_path)
    _add_user(store, "dev@example.com", "developer-pass", "developer")
    data = session_sidebar(store, "dev@example.com", "developer-pass")
    assert data["role"] == "Developer"
    assert "usage" not in data
    assert "mcp" not in data
    assert "agents" in data
    assert "workflow" in data
    assert data["sdlc"][0]["action"] == "Run specify"
    assert data["sdlc"][3]["action"] == "Follow the review"
    assert data["sdlc"][4]["action"] == "Run validate"
    text = "\n".join(render_sidebar(data, width=48))
    assert "Usage" not in text
    assert "MCP" not in text
    assert "AI-DLC" in text
    assert "Approve, request a change, or skip" not in text


def test_viewer_sidebar_shows_role_without_workflow_or_cost(tmp_path):
    store = _store(tmp_path)
    _add_user(store, "viewer@example.com", "viewer-password", "viewer")
    data = session_sidebar(store, "viewer@example.com", "viewer-password")
    assert data["role"] == "Viewer"
    assert data["permissions"] == ["Access FORGE"]
    assert "workflow" not in data
    assert "usage" not in data
    assert "agents" not in data
    assert data["sdlc"][0]["action"] == "View requirements"
    assert "model" not in data["sdlc"][0]
    text = "\n".join(render_sidebar(data, width=48))
    assert "AI-DLC" in text
    assert "Viewer" in text
    assert "Agent models" not in text
    assert "Usage" not in text


def test_wrong_password_does_not_open_the_sidebar(tmp_path):
    store = _store(tmp_path)
    data = session_sidebar(store, "admin@example.com", "wrong")
    assert data["signed_in"] is False
    assert "usage" not in data


def test_sidebar_api_uses_the_same_role_filter(tmp_path):
    store = _store(tmp_path)
    _add_user(store, "owner@example.com", "owner-password", "organisation_admin")
    _add_user(store, "dev@example.com", "developer-pass", "developer")
    service = SimpleNamespace(store=store, reports_dir=None, runner=None, public_url="http://test")
    client = TestClient(create_app(service, signing_secret="s"))
    owner = client.post("/api/ide/sidebar", json={"email": "owner@example.com", "password": "owner-password"})
    developer = client.post("/api/ide/sidebar", json={"email": "dev@example.com", "password": "developer-pass"})
    assert owner.status_code == 200
    assert owner.json()["role"] == "Owner"
    assert "usage" in owner.json()
    assert developer.json()["role"] == "Developer"
    assert "usage" not in developer.json()


def test_wide_terminal_places_the_sidebar_on_the_right():
    screen = render_session_screen("FORGE\nAttached to Cursor", ["Idle", "Owner"], columns=100)
    assert " | Idle" in screen
    assert "Owner" in screen
    wrapped = render_session_screen("A" * 90, ["Idle"], columns=100)
    assert "…" in wrapped
    assert wrapped.splitlines()[0].endswith(" | Idle")


def test_sidebar_marks_the_current_step_with_request_count_and_duration(tmp_path):
    store = _store(tmp_path)
    _add_user(store, "owner@example.com", "owner-password", "organisation_admin")
    now = datetime.now(timezone.utc).isoformat()
    store.conn.execute(
        """INSERT INTO specifications
           (requester, slack_channel, thread_ts, brief, status, created_at, organisation_id)
           VALUES ('ide-owner', 'IDE', '1.0', 'SPEC-12', 'queued', ?, 1)""",
        (now,),
    )
    store.conn.commit()
    data = session_sidebar(store, "owner@example.com", "owner-password")
    assert data["flow"]["current"] == "Requirements · Running"
    assert data["flow"]["requests"] == "1"
    assert data["flow"]["duration"] != "Not recorded"
    assert data["sdlc"][0]["running"] is True
    plain = "\n".join(render_sidebar(data, width=48))
    flash_on = "\n".join(render_sidebar(data, width=48, flash=True, tick=0))
    flash_off = "\n".join(render_sidebar(data, width=48, flash=True, tick=1))
    assert "Current  Requirements · Running" in plain
    assert "Requests  1 at a time" in plain
    assert "▶ Requirements" in plain
    assert "\033[5;7m" in flash_on
    assert "▷ Requirements" in flash_off
    assert len(plain.splitlines()) < 20


def test_session_prompt_stays_near_the_visible_command_area():
    screen = SessionScreen(lambda _session: {}, {"label": "FORGE"})
    screen.left = ["FORGE", "AI-DLC for Owner is in the sidebar."]
    assert screen._prompt_row(40) < 40
    screen.left = [f"line {index}" for index in range(20)]
    assert screen._prompt_row(12) < 12
    assert "⚒" in PROMPT
    assert "forge ›" in PROMPT
    left = _left_cell(8, "FORGE", 40)
    right = _right_cell(1, "Owner", 40, 12)
    assert "\033[2K" not in left
    assert left.endswith("\033[K")
    assert "Idle" not in left
    assert "Owner" not in left
    assert "FORGE" not in right
    assert "Idle" not in left
    assert "AI-DLC" not in left
    assert "|" not in left
    assert "|" not in right
    wrapped = wrap_input("a" * 40, 16)
    assert len(wrapped) > 1
    assert wrapped[0].startswith(PROMPT) or "forge" in wrapped[0]
    line = orchestrator_line({
        "flow": {"stage": "development"},
        "agents": [{
            "name": "Earth",
            "route": "development",
            "provider": "fc",
            "model_id": "gpt-4.1-mini",
        }],
    })
    assert line == "Orchestrator · development · Earth · gpt-4.1-mini (fc)"
