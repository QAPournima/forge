"""FORGE launches like Claude or OpenCode and attaches to an open LLM session."""

import json
import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from ondemand.app import create_app
from ondemand.chat_router import ChatRouter
from ondemand.forge_cli import main as forge_main
from ondemand.forge_cli import _is_clear, reply_text, session_command
from ondemand.ide_chat import IdeChat
from ondemand.llm_session import attach_workflow, detect_session
from ondemand.mcp import handle_rpc
from ondemand.service import Service
from ondemand.store import Store

from test_canary_poc import FakeGitLab
from test_keyword import ChannelSlack

ROOT = Path(__file__).resolve().parents[1]


def test_open_claude_opencode_or_cursor_session_is_attached():
    claude = detect_session({"CLAUDECODE": "1"}, [])
    opencode = detect_session({"OPENCODE_CONFIG_DIR": "/tmp/opencode"}, [])
    cursor = detect_session({"CURSOR_AGENT": "1"}, [])
    assert claude == {"mode": "attach", "host": "claude", "label": "Claude", "reason": "open session"}
    assert opencode["host"] == "opencode" and opencode["mode"] == "attach"
    assert cursor["host"] == "cursor" and cursor["mode"] == "attach"


def test_plain_terminal_starts_a_forge_only_session():
    session = detect_session({}, ["zsh", "login"])
    assert session["mode"] == "standalone"
    assert session["host"] == "standalone"
    forced = detect_session({"CLAUDECODE": "1"}, [], force="standalone")
    assert forced["mode"] == "standalone"


def test_attach_writes_workflow_tools_for_the_open_session(tmp_path):
    session = detect_session({"OPENCODE": "1"}, [])
    record = attach_workflow(session, root=tmp_path, python="/usr/bin/python3")
    assert record["mode"] == "attach"
    saved = json.loads((tmp_path / ".forge" / "session.json").read_text())
    assert "specify" in saved["workflow"]
    claude = json.loads((tmp_path / ".mcp.json").read_text())
    assert claude["mcpServers"]["forge"]["args"] == ["-m", "ondemand.mcp"]
    opencode = json.loads((tmp_path / "opencode.json").read_text())
    assert opencode["mcp"]["servers"]["forge"]["type"] == "local"
    assert (tmp_path / ".forge" / "ATTACH.md").is_file()


def test_mcp_lists_workflow_tools_and_can_read_status(tmp_path, monkeypatch):
    slack = ChannelSlack()
    store = Store(tmp_path / "qh.sqlite")
    service = Service(store, FakeGitLab(), ChatRouter(slack, IdeChat(store)))
    client = TestClient(create_app(service, signing_secret="s"))
    listed = handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = [tool["name"] for tool in listed["result"]["tools"]]
    assert names == ["forge_command", "forge_status"]
    posted = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert posted.status_code == 200
    assert posted.json()["result"]["tools"][0]["name"] == "forge_command"

    def fake_post(text, auto):
        from ondemand.ide import run_ide_command
        return run_ide_command(service, text, "ide-mcp", auto)

    monkeypatch.setattr("ondemand.mcp._post", fake_post)
    started = handle_rpc({
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": "forge_command", "arguments": {"text": "specify SPEC-12"}},
    })
    assert started["result"]["isError"] is False
    assert "Specification is ready" in started["result"]["content"][0]["text"]
    row = store.conn.execute(
        "SELECT brief FROM specifications WHERE requester = 'ide-mcp'"
    ).fetchone()
    assert row["brief"] == "SPEC-12"
    assert slack.posts == []


def test_mcp_stdio_replies_with_newline_json_for_cursor():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    proc = subprocess.Popen(
        [sys.executable, "-m", "ondemand.mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        cwd=ROOT,
    )
    try:
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "cursor", "version": "0"},
            },
        }
        proc.stdin.write((json.dumps(request) + "\n").encode())
        proc.stdin.flush()
        line = proc.stdout.readline()
        reply = json.loads(line.decode())
        assert not line.lower().startswith(b"content-length:")
        assert reply["id"] == 1
        assert reply["result"]["serverInfo"]["name"] == "forge"
    finally:
        proc.kill()
        proc.wait(timeout=5)


def test_forge_launchers_exist_for_windows_and_mac():
    mac = (ROOT / "bin" / "forge").read_text()
    windows = (ROOT / "bin" / "forge.cmd").read_text()
    assert "ondemand.forge_cli" in mac
    assert "ondemand.forge_cli" in windows
    assert "FORGE_PYTHON" in mac
    assert "FORGE_PYTHON" in windows


def test_typed_text_keeps_the_slack_command_rules():
    assert session_command("test the 123") == "test the 123"
    assert session_command("specify SPEC-12") == "specify SPEC-12"
    assert session_command("qualityhub specify SPEC-12") == "qualityhub specify SPEC-12"
    assert session_command("status") == "status"
    assert session_command("change: use the saved address") == "change: use the saved address"
    assert session_command("no side bar yet") == "no side bar yet"
    assert session_command("start --auto") == "start --auto"
    assert _is_clear("clear")
    assert _is_clear("CLEAR")
    assert _is_clear(" cls ")
    assert not _is_clear("clear the cart")
    assert not _is_clear("qualityhub specify SPEC-12")
    reply = reply_text(
        {
            "text": "QH-1033 is running.",
            "messages": [
                {"text": "Please configure your test execution."},
                {"text": "QH-1033 was already requested"},
                {"text": "QH-1033 is running."},
            ],
        },
        [{"text": "Please configure your test execution."}, {"text": "QH-1033 was already requested"}],
    )
    assert reply == "QH-1033 is running."


def test_print_session_does_not_need_a_typed_command(monkeypatch, capsys):
    monkeypatch.setenv("FORGE_SKIP_SERVE", "1")
    monkeypatch.setenv("FORGE_SESSION", "standalone")
    assert forge_main(["--print-session"]) == 0
    output = capsys.readouterr().out
    assert "FORGE-only session" in output


def test_failed_sign_in_does_not_open_a_session(monkeypatch, capsys):
    monkeypatch.setenv("FORGE_SKIP_SERVE", "1")
    monkeypatch.setenv("FORGE_SESSION", "standalone")
    monkeypatch.setattr("ondemand.forge_cli._load_sidebar", lambda _session: {
        "signed_in": False,
        "note": "Email or password is incorrect.",
    })
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    assert forge_main([]) == 1
    output = capsys.readouterr().out
    assert "Email or password is incorrect." in output
    assert "FORGE did not start a session." in output
    assert "forge>" not in output
