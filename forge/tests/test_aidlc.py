"""AI-DLC setup follows the signed-in role and does not post to Slack."""

from datetime import datetime, timezone

from ondemand.admin import bootstrap_admin, hash_password
from ondemand.aidlc import setup_aidlc
from ondemand.chat_router import ChatRouter
from ondemand.ide_chat import IdeChat
from ondemand.service import Service
from ondemand.store import Store

from test_canary_poc import FakeGitLab
from test_keyword import ChannelSlack


def _service(tmp_path):
    store = Store(tmp_path / "qh.sqlite")
    bootstrap_admin(store, email="admin@example.com", password="correct-horse")
    slack = ChannelSlack()
    return Service(store, FakeGitLab(), ChatRouter(slack, IdeChat(store))), slack, store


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


def test_aidlc_lists_the_role_flow_without_starting_work(tmp_path):
    service, slack, store = _service(tmp_path)
    _add_user(store, "owner@example.com", "owner-password", "organisation_admin")
    result = setup_aidlc(service, "ide-owner", "owner@example.com", "owner-password")
    assert result["ok"] is True
    assert "AI-DLC for Owner is in the sidebar." in result["text"]
    assert "Requirements · Mercury" not in result["text"]
    assert slack.posts == []
    assert store.conn.execute("SELECT COUNT(*) FROM specifications").fetchone()[0] == 0


def test_developer_aidlc_starts_specify_and_stops_before_approval(tmp_path):
    service, slack, store = _service(tmp_path)
    _add_user(store, "dev@example.com", "developer-pass", "developer")
    result = setup_aidlc(service, "ide-dev", "dev@example.com", "developer-pass", "SPEC-12")
    assert result["ok"] is True
    assert "sidebar" in result["text"]
    row = store.conn.execute("SELECT status, slack_channel FROM specifications WHERE requester = 'ide-dev'").fetchone()
    assert row["status"] == "choose"
    assert row["slack_channel"] == "IDE"
    assert slack.posts == []


def test_viewer_aidlc_cannot_start_a_stage(tmp_path):
    service, slack, store = _service(tmp_path)
    _add_user(store, "viewer@example.com", "viewer-password", "viewer")
    result = setup_aidlc(service, "ide-view", "viewer@example.com", "viewer-password", "SPEC-12")
    assert result["ok"] is False
    assert "cannot start a stage" in result["text"]
    assert store.conn.execute("SELECT COUNT(*) FROM specifications").fetchone()[0] == 0
    assert slack.posts == []
