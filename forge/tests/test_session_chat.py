"""The terminal and the IDE panel share one FORGE chat."""

from ondemand.session_chat import append_chat, load_chat, replace_chat


def test_shared_chat_keeps_the_typed_line(tmp_path):
    replace_chat(["FORGE", "Type a command, or help."], "Orchestrator · Not recorded", tmp_path)
    append_chat("test the 123", "user", root=tmp_path)
    append_chat("Specification is ready. Run qualityhub start, or qualityhub start --auto.", root=tmp_path)
    data = load_chat(tmp_path)
    texts = [row["text"] for row in data["messages"]]
    assert "test the 123" in texts
    assert data["messages"][2]["role"] == "user"
    assert "password" not in (tmp_path / ".forge" / "chat.json").read_text()
