"""The terminal and the IDE panel share one FORGE chat."""

from ondemand.session_chat import append_chat, load_chat, mark_terminal_session, replace_chat
from ondemand.session_tui import SessionScreen


def test_shared_chat_keeps_the_typed_line(tmp_path):
    replace_chat(["FORGE", "Type a command, or help."], "Orchestrator · Not recorded", tmp_path)
    append_chat("test the 123", "user", root=tmp_path)
    append_chat("Specification is ready. Run qualityhub start, or qualityhub start --auto.", root=tmp_path)
    data = load_chat(tmp_path)
    texts = [row["text"] for row in data["messages"]]
    assert "test the 123" in texts
    assert data["messages"][2]["role"] == "user"
    assert "password" not in (tmp_path / ".forge" / "chat.json").read_text()
    mark_terminal_session(True, tmp_path)
    assert '"open": true' in (tmp_path / ".forge" / "terminal.json").read_text()
    mark_terminal_session(False, tmp_path)
    assert '"open": false' in (tmp_path / ".forge" / "terminal.json").read_text()


def test_new_session_starts_without_the_previous_chat(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    append_chat("QH-1033 is running.", "forge", root=tmp_path)
    screen = SessionScreen(lambda _session: {}, {"mode": "standalone"})
    screen.start(["FORGE", "Type a command, or help."])
    try:
        texts = [row["text"] for row in screen.messages]
        assert "QH-1033 is running." not in texts
        assert texts == ["FORGE", "Type a command, or help."]
        assert [row["text"] for row in load_chat(tmp_path)["messages"]] == texts
        screen.add("qualityhub specify SPEC-11", "user")
        screen.add("Specification is ready. Run qualityhub start, or qualityhub start --auto.")
        screen.clear_chat()
        assert screen.messages == []
        assert screen.left == []
        assert load_chat(tmp_path)["messages"] == []
    finally:
        screen.stop()
