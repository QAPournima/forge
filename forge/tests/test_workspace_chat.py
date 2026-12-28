"""Workspace chat starts the same FORGE flow and keeps Slack quiet."""

from fastapi.testclient import TestClient

from ondemand.admin import bootstrap_admin
from ondemand.app import create_app
from ondemand.chat_router import ChatRouter
from ondemand.ide_chat import IdeChat
from ondemand.slack_ui import with_run_links
from ondemand.service import Service
from ondemand.store import Store

from test_canary_poc import FakeGitLab
from test_keyword import ChannelSlack


def _client(tmp_path):
    store = Store(tmp_path / "ondemand.sqlite")
    bootstrap_admin(store, email="admin@example.com", password="correct-horse")
    slack = ChannelSlack()
    service = Service(store, FakeGitLab(), ChatRouter(slack, IdeChat(store)), public_url="http://test")
    client = TestClient(create_app(service, signing_secret="s"))
    return client, store, slack


def test_workspace_chat_requires_sign_in(tmp_path):
    client, _store, _slack = _client(tmp_path)
    denied = client.get("/api/workspace/chat")
    assert denied.status_code == 401
    page = client.get("/workspace")
    assert "Sign in" in page.text
    assert 'id="workspace-chat"' not in page.text


def test_workspace_chat_starts_specify_with_buttons(tmp_path):
    client, store, slack = _client(tmp_path)
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    page = client.get("/workspace")
    assert 'id="workspace-chat"' in page.text
    assert "Test request" in page.text
    assert "Specify" in page.text
    assert "Auto mode" in page.text
    assert "Manual" in page.text
    assert "chat-avatar" in page.text
    assert "Enable auto mode" not in page.text
    assert "window.prompt" not in page.text
    assert "askPagePrompt" in page.text
    assert 'id="page-modal-input"' in page.text
    assert "chat-form" in page.text
    assert "chat-check" in page.text
    assert 'id="chat-starters-toggle"' in page.text
    assert 'aria-label="Minimize flows"' in page.text
    assert "Minimize</button>" not in page.text
    assert "starters-minimized" in page.text
    assert 'id="chat-text" rows="1"' in page.text
    assert 'id="chat-send" disabled' in page.text
    assert "send.disabled = !(box.value || '').trim()" in page.text
    assert "element.url" in page.text
    assert 'id="chat-toggle"' in page.text
    assert 'aria-label="Close chat"' in page.text
    assert "body.with-chat { flex-wrap:nowrap; }" in page.text
    assert "position:fixed; left:72px; right:0; top:auto; bottom:0;" in page.text
    assert "M15 6 9 12l6 6" in page.text
    assert "const rich" in page.text
    plain = client.post("/api/workspace/chat", json={"text": "still run"})
    assert plain.status_code == 200
    assert plain.json()["ok"] is False
    assert any("qualityhub specify" in (message.get("text") or "") for message in plain.json()["messages"] if message.get("user") == "forge")
    assert store.conn.execute("SELECT id FROM specifications").fetchone() is None
    started = client.post("/api/workspace/chat", json={"text": "qualityhub specify Add a gift note"})
    assert started.status_code == 200
    body = started.json()
    assert body["ok"] is True
    row = store.conn.execute(
        "SELECT id, brief, status, slack_channel, source, requester, requester_name FROM specifications"
    ).fetchone()
    assert row["brief"] == "Add a gift note"
    assert row["status"] == "choose"
    assert row["slack_channel"].startswith("WORKSPACE:")
    assert row["source"] == "workspace"
    assert row["requester"] == "admin@example.com"
    assert row["requester_name"] == "admin@example.com"
    buttons = [
        element
        for message in body["messages"]
        for block in message.get("blocks") or []
        for element in block.get("elements") or []
        if element.get("action_id") == "specify_start"
    ]
    assert buttons
    clicked = client.post("/api/workspace/chat/action", json={
        "action_id": "specify_start",
        "value": str(row["id"]),
        "message_ts": body["messages"][-1]["ts"],
        "values": {},
    })
    assert clicked.status_code == 200
    waiting = store.specification(row["id"])
    assert waiting["status"] == "WAITING_PRD_APPROVAL"
    assert waiting["auto_mode"] in (None, "")
    auto_started = client.post("/api/workspace/chat", json={"text": "qualityhub specify Add a receipt note"})
    auto_row = store.conn.execute(
        "SELECT id FROM specifications WHERE brief = 'Add a receipt note'"
    ).fetchone()
    auto_click = client.post("/api/workspace/chat/action", json={
        "action_id": "specify_start",
        "value": str(auto_row["id"]),
        "message_ts": auto_started.json()["messages"][-1]["ts"],
        "values": {"auto_mode": {"auto_mode": {"selected_options": [{"value": "on"}]}}},
    })
    assert auto_click.status_code == 200
    auto_started_row = store.specification(auto_row["id"])
    assert auto_started_row["auto_mode"] == "1"
    assert auto_started_row["status"] == "testing"
    assert slack.posts == []
    records = client.get("/api/workspace/records?kind=specifications").json()["rows"]
    assert records[0]["source_label"] == "workspace"
    assert records[0]["requester_label"] == "admin@example.com"


def test_workspace_chat_run_tests_starts_the_request(tmp_path):
    client, store, slack = _client(tmp_path)
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    opened = client.post("/api/workspace/chat", json={"text": "qualityhub"})
    assert opened.status_code == 200
    form = next(
        message
        for message in opened.json()["messages"]
        if any(
            element.get("action_id") == "run_tests"
            for block in message.get("blocks") or []
            for element in block.get("elements") or []
        )
    )
    started = client.post("/api/workspace/chat/action", json={
        "action_id": "run_tests",
        "value": "run",
        "message_ts": form["ts"],
        "values": {
            "team": {"team": {"selected_option": {"value": "messaging"}}},
            "application": {"application": {"selected_option": {"value": "storefront"}}},
            "platforms": {"platforms": {"selected_options": [{"value": "web"}]}},
            "environment": {"environment": {"selected_option": {"value": "staging"}}},
            "test_type": {"test_type": {"selected_option": {"value": "full-messaging"}}},
        },
    })
    assert started.status_code == 200
    assert started.json()["ok"] is True
    assert "Run this in #" not in (started.json().get("text") or "")
    row = store.conn.execute("SELECT public_id, status, source, slack_channel FROM requests").fetchone()
    assert row["source"] == "workspace"
    assert str(row["slack_channel"]).startswith("WORKSPACE:")
    assert row["status"] in {"queued", "running"}
    assert slack.posts == []
    again = client.post("/api/workspace/chat", json={"text": "qualityhub"})
    assert again.status_code == 200
    texts = " ".join((message.get("text") or "") for message in again.json()["messages"])
    assert "Please configure your test execution." in texts
    assert f"{row['public_id']} is running" not in texts
    assert any(
        element.get("action_id") == "run_tests"
        for message in again.json()["messages"]
        for block in message.get("blocks") or []
        for element in block.get("elements") or []
    )


def test_finished_reply_has_run_links_and_cancel_hides_the_support_prompt(tmp_path):
    client, store, slack = _client(tmp_path)
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    chat = client.get("/api/workspace/chat").json()
    channel = chat["channel"]
    IdeChat(store)._save(
        channel,
        "<@admin@example.com> Your on-demand test execution QH-1050 has finished: Failed\n"
        "<http://test/runs/50/report/index.html|Report> · <http://test/runs/50/pytest.log|View logs>",
    )
    finished = client.get("/api/workspace/chat").json()["messages"][-1]["text"]
    assert "<http://test/r/QH-1050|Test run>" in finished
    assert "<http://test/workspace/qa|Quality Center>" in finished
    assert with_run_links(finished, "QH-1050", "http://test") == finished
    IdeChat(store)._save(
        channel,
        "QH-1050 was already requested",
        blocks=[{
            "type": "actions",
            "elements": [{
                "type": "button",
                "text": {"type": "plain_text", "text": "Report"},
                "url": "http://test/runs/50/report/index.html",
            }],
        }],
    )
    report = client.get("/api/workspace/chat").json()["messages"][-1]
    button = report["blocks"][0]["elements"][0]
    assert button["text"]["text"] == "Report"
    assert button["url"] == "http://test/runs/50/report/index.html"
    page = client.get("/workspace").text
    assert "href=\"${escapeChat(href)}\"" in page
    assert "target=\"_blank\"" in page
    store.add_support_case(
        "admin@example.com", channel, "1.1", {"problem": "login"}, "needs_details", "QH-1049",
    )
    opened = client.post("/api/workspace/chat", json={"text": "qualityhub"})
    assert opened.status_code == 200
    assert opened.json()["waiting"] == ""
    form = next(
        message
        for message in opened.json()["messages"]
        if any(
            element.get("action_id") == "close_form"
            for block in message.get("blocks") or []
            for element in block.get("elements") or []
        )
    )
    closed = client.post("/api/workspace/chat/action", json={
        "action_id": "close_form",
        "value": "",
        "message_ts": form["ts"],
    })
    assert closed.status_code == 200
    assert closed.json()["ok"] is True
    assert closed.json()["waiting"] == ""
    closed_text = " ".join(
        str(message.get("text") or "") + str(message.get("blocks") or "")
        for message in closed.json()["messages"]
    )
    assert "Form closed. No test was run." in closed_text
    assert slack.posts == []
