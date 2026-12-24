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
    assert "when" not in views["forge-sidebar"][0]
    assert "panel" not in package["contributes"]["viewsContainers"]
    assert "forge-status" not in json.dumps(package)
    assert "sidebar.json" in source
    assert "forge.sidebarPanel" not in source
    assert "createWebviewPanel" in source
    assert "forge ›" in source
    assert "Orchestrator" in source
    assert "chat.json" in source
    assert "closeStuckSidebarTerminals" in source
    assert "FORGE AI-DLC" in source
    assert "parentTerminal" not in source
    assert "data.signed_in" in source
    assert "terminal.json" in source
    assert "revealTerminalSidebar" in source
    assert "if (open === terminalSidebarOpen)" in source
    assert "setSessionContext(false)" in source
    assert "!visible && due" not in source
    assert "closeStatusTabs" in source
    assert 'executeCommand("vscode.moveViews"' in source
    assert 'executeCommand("workbench.view.extension.forge-status")' not in source
    assert 'executeCommand("workbench.view.extension.forge-sidebar")' not in source
    assert 'setContext", "forge.terminalSessionOpen"' in source
    assert 'executeCommand("forge.sidebar.focus")' in source
    assert "workbench.views.service.auxiliarybar.f0e6e000-0000-4000-8000-000000000021" in source
    assert "writeRightSidebarPlacement" in source
    assert "rightSidebarReady" in source
    assert "hideAidlcSidebar" in source
    assert 'executeCommand("composer.focusComposer")' in source
    assert "terminalSidebarOpen = false" in source
    assert 'executeCommand("forge.sidebarPanel.focus")' not in source
    assert "restoreTerminalFocus" in source
    assert "terminalFocusReturned" in source
    assert "if (terminalFocusReturned)" in source
    assert "view.show(true)" in source
    assert package["version"] == "0.1.23"
    assert "postMessage({ type: \"lines\"" in source
    assert "view.webview.html = sidebarHtml(lines)" not in source
    assert "activitybar" in package["contributes"]["viewsContainers"]
    assert "secondarySidebar" not in package["contributes"]["viewsContainers"]
    assert 'executeCommand("workbench.view.explorer")' in source
    assert "increaseViewSize" not in source
    assert "overflow-wrap:anywhere" in source
    assert "createWebviewPanel" in source
    assert "forge.status" not in source
    assert "ViewColumn.Beside" not in source
    assert 'source: "ide"' in source
