"""The IDE button opens the FORGE session."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "editors" / "vscode"


def test_ide_button_opens_forge():
    package = json.loads((EXTENSION / "package.json").read_text())
    commands = {item["command"]: item for item in package["contributes"]["commands"]}
    assert commands["forge.open"]["title"] == "Open FORGE"
    title_menu = package["contributes"]["menus"]["editor/title"]
    assert any(item["command"] == "forge.open" for item in title_menu)
    source = (EXTENSION / "extension.js").read_text()
    assert "Open FORGE" in source
    assert "createWebviewPanel" in source
    assert 'path.join(start, "forge", "forge")' in source
    assert (EXTENSION / "media" / "forge.svg").is_file()
    assert (ROOT / "bin" / "forge").is_file()
    assert (ROOT / "bin" / "forge.cmd").is_file()
    views = package["contributes"]["views"]
    assert views["forge-sidebar"][0]["name"] == "AI-DLC"
    assert "sidebar.json" in source
    assert "forge.sidebarSecondary" in source
    assert "createWebviewPanel" in source
    assert "forge ›" in source
    assert "Orchestrator" in source
    assert "chat.json" in source
    assert "FORGE AI-DLC" in source
    assert "parentTerminal" in source
    assert "createTerminal" in source
