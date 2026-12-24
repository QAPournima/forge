"""Slash commands give the terminal session a short command list."""

from pathlib import Path

from ondemand.session_tui import SessionScreen, menu_commands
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
    assert menu_commands("/")[0] == "/help"
    assert menu_commands("/")[1] == "/exit"
    screen = SessionScreen(lambda _session: {}, {"label": "FORGE"})
    screen._prompting = True
    screen.typed = "/"
    screen.menu_index = 0
    screen._apply_key("[B")
    assert screen.menu_index == 1
    assert screen._submit_line() == "/exit"
    screen.typed = "/exit"
    assert screen._submit_line() == "/exit"
    screen.typed = "exit"
    assert screen._submit_line() == "exit"
    source = (Path(__file__).resolve().parents[1] / "src" / "ondemand" / "session_tui.py").read_text()
    assert "\\033[?1000h" not in source
    assert "\\033[?1006h" not in source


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
