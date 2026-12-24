"""Slash commands give the terminal session a short command list."""

from ondemand.slash_commands import model_lines, resolve_slash, slash_menu


def test_slash_lists_and_resolves_quick_commands():
    menu = slash_menu("/")
    assert any(line.startswith("/exit") for line in menu)
    assert any(line.startswith("/q ") for line in menu)
    assert any(line.startswith("/model") for line in menu)
    assert resolve_slash("/q") == "/q"
    assert resolve_slash("/ex") == "/exit"
    assert resolve_slash("/mod") == "/model"
    assert resolve_slash("/") == "/help"
    filtered = slash_menu("/m")
    assert filtered == ["/model  Show agent models"]


def test_model_lines_use_stored_routes_and_hide_them_for_viewer():
    owner = {
        "agents": [
            {"name": "Mercury", "route": "requirements", "model": "Not recorded"},
            {"name": "Earth", "route": "development", "model": "fc · gpt-4.1-mini"},
        ]
    }
    text = "\n".join(model_lines(owner))
    assert "Earth  development  fc · gpt-4.1-mini" in text
    assert model_lines({"role": "Viewer"}) == ["This role cannot view agent models."]
