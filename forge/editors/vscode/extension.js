const vscode = require("vscode");
const fs = require("fs");
const http = require("http");
const path = require("path");

let terminal = null;
let panel = null;
const panels = [];
let terminalSidebarOpen = false;
let lastSidebarReveal = 0;
let revealingSidebar = false;
let terminalFocusReturned = false;
let extensionContext = null;
const RIGHT_SIDEBAR = "workbench.views.service.auxiliarybar.f0e6e000-0000-4000-8000-000000000021";

function activate(context) {
  extensionContext = context;
  const item = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 1000);
  item.text = "$(tools) FORGE";
  item.tooltip = "Open FORGE";
  item.command = "forge.open";
  item.show();
  context.subscriptions.push(item);
  context.subscriptions.push(vscode.commands.registerCommand("forge.open", openForge));
  closeStuckSidebarTerminals();
  closeStatusTabs();
  context.subscriptions.push(vscode.window.onDidCloseTerminal((closed) => {
    if (closed === terminal) {
      terminal = null;
    }
  }));
  const sidebar = new ForgeSidebar();
  context.subscriptions.push(vscode.window.registerWebviewViewProvider("forge.sidebar", sidebar));
  setSessionContext(false);
  const startupRoot = findForgeRoot();
  if (!startupRoot || !terminalSessionOpen(startupRoot)) {
    hideAidlcSidebar();
  }
  const timer = setInterval(() => {
    sidebar.refresh();
    const root = findForgeRoot();
    if (root) {
      refreshSidebar(root).then(() => refreshPanel());
      revealTerminalSidebar(root);
    } else {
      refreshPanel();
    }
    closeStuckSidebarTerminals();
    closeStatusTabs();
  }, 1000);
  context.subscriptions.push({ dispose: () => clearInterval(timer) });
}

function deactivate() {}

class ForgeSidebar {
  resolveWebviewView(view) {
    view.webview.options = { enableScripts: true };
    panels.push(view);
    view.onDidDispose(() => {
      const index = panels.indexOf(view);
      if (index >= 0) {
        panels.splice(index, 1);
      }
    });
    this.refresh();
  }

  refresh() {
    const lines = sidebarLines();
    const body = sidebarBody(lines);
    const html = sidebarHtml(body);
    for (const view of panels) {
      if (!view._forgeReady) {
        view.webview.html = html;
        view._forgeReady = true;
        view._forgeBody = body;
        continue;
      }
      if (view._forgeBody !== body) {
        view.webview.postMessage({ type: "lines", html: body });
        view._forgeBody = body;
      }
    }
  }
}

function sidebarLines() {
  const root = findForgeRoot();
  const file = root ? path.join(root, ".forge", "sidebar.json") : "";
  if (!file || !fs.existsSync(file)) {
    return ["Open FORGE to see the AI-DLC."];
  }
  try {
    const data = JSON.parse(fs.readFileSync(file, "utf8"));
    return data.lines && data.lines.length ? data.lines : ["Open FORGE to see the AI-DLC."];
  } catch (error) {
    return ["Open FORGE to see the AI-DLC."];
  }
}

function sidebarBody(lines) {
  return lines.map((line) => {
    const text = escapeHtml(line) || "&nbsp;";
    let color = "var(--vscode-foreground)";
    if (line === "Idle" || line === "Owner" || line === "Developer" || line === "Viewer" || line === "Admin" || line === "Super Admin") {
      color = "#5fd7ff";
    } else if (line === "AI-DLC" || String(line).startsWith("Current")) {
      color = "#e8a317";
    } else if (String(line).startsWith("▶") || String(line).startsWith("▷")) {
      color = "#ffd75f";
    } else if (String(line).startsWith("•")) {
      color = "var(--vscode-descriptionForeground)";
    }
    return `<div style="color:${color};white-space:normal;overflow-wrap:anywhere;">${text}</div>`;
  }).join("");
}

function sidebarHtml(body) {
  return `<!DOCTYPE html>
<html>
<body style="margin:0;padding:12px;min-width:220px;background:var(--vscode-editor-background);color:var(--vscode-foreground);font:13px var(--vscode-editor-font-family), monospace;line-height:1.5;">
<div style="color:#e8a317;font-size:18px;margin-bottom:8px;">⚒ FORGE</div>
<div style="color:var(--vscode-descriptionForeground);margin-bottom:12px;">AI-DLC status</div>
<div id="lines">${body}</div>
<script>
  window.addEventListener("message", (event) => {
    const data = event.data || {};
    if (data.type !== "lines") return;
    const lines = document.getElementById("lines");
    if (lines) lines.innerHTML = data.html || "";
  });
</script>
</body>
</html>`;
}

function escapeHtml(text) {
  return String(text || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function openForge() {
  const root = findForgeRoot();
  if (!root) {
    vscode.window.showErrorMessage("FORGE was not found in this workspace.");
    return;
  }
  openPanel(root);
  closeStuckSidebarTerminals();
  revealAidlcSidebar();
}

function stateDatabasePath() {
  if (!extensionContext || !extensionContext.globalStorageUri) {
    return "";
  }
  return path.join(extensionContext.globalStorageUri.fsPath, "..", "state.vscdb");
}

function readViewCustomizations() {
  const database = stateDatabasePath();
  if (!database || !fs.existsSync(database)) {
    return null;
  }
  try {
    const raw = require("child_process").execFileSync("sqlite3", [
      database,
      "select value from ItemTable where key = 'views.customizations'",
    ], { encoding: "utf8" }).trim();
    return raw ? JSON.parse(raw) : { viewContainerLocations: {}, viewLocations: {}, viewContainerBadgeEnablementStates: {} };
  } catch (error) {
    return null;
  }
}

function writeRightSidebarPlacement() {
  const database = stateDatabasePath();
  if (!database || !fs.existsSync(database)) {
    return false;
  }
  const current = readViewCustomizations() || {
    viewContainerLocations: {},
    viewLocations: {},
    viewContainerBadgeEnablementStates: {},
  };
  current.viewContainerLocations = current.viewContainerLocations || {};
  current.viewLocations = current.viewLocations || {};
  current.viewContainerBadgeEnablementStates = current.viewContainerBadgeEnablementStates || {};
  if (
    current.viewLocations["forge.sidebar"] === RIGHT_SIDEBAR
    && current.viewContainerLocations[RIGHT_SIDEBAR] === 2
  ) {
    return true;
  }
  current.viewContainerLocations[RIGHT_SIDEBAR] = 2;
  current.viewLocations["forge.sidebar"] = RIGHT_SIDEBAR;
  const payload = JSON.stringify(current).replace(/'/g, "''");
  try {
    require("child_process").execFileSync("sqlite3", [
      database,
      "insert or replace into ItemTable(key, value) values ('views.customizations', '" + payload + "')",
    ]);
    return true;
  } catch (error) {
    return false;
  }
}

async function rightSidebarReady() {
  const commands = await vscode.commands.getCommands(true);
  return commands.includes(RIGHT_SIDEBAR + ".resetViewContainerLocation");
}

async function revealAidlcSidebar() {
  if (revealingSidebar) {
    return;
  }
  revealingSidebar = true;
  lastSidebarReveal = Date.now();
  closeStatusTabs();
  await setSessionContext(true);
  await new Promise((resolve) => setTimeout(resolve, 250));
  const ready = await rightSidebarReady();
  if (!ready) {
    writeRightSidebarPlacement();
    revealingSidebar = false;
    terminalSidebarOpen = false;
    return;
  }
  try {
    await vscode.commands.executeCommand("vscode.moveViews", {
      viewIds: ["forge.sidebar"],
      destinationId: RIGHT_SIDEBAR,
    });
    await vscode.commands.executeCommand("forge.sidebar.focus");
  } catch (error) {
    revealingSidebar = false;
    terminalSidebarOpen = false;
    return;
  }
  for (const view of panels) {
    if (typeof view.show === "function") {
      view.show(true);
    }
  }
  await vscode.commands.executeCommand("workbench.view.explorer");
  terminalSidebarOpen = true;
  revealingSidebar = false;
  restoreTerminalFocus();
}

async function hideAidlcSidebar() {
  try {
    await vscode.commands.executeCommand("composer.focusComposer");
  } catch (error) {
    return;
  }
}

function setSessionContext(open) {
  return vscode.commands.executeCommand("setContext", "forge.terminalSessionOpen", !!open);
}

function restoreTerminalFocus() {
  if (terminalFocusReturned) {
    return;
  }
  const root = findForgeRoot();
  if (!root || !terminalSessionOpen(root)) {
    return;
  }
  const active = vscode.window.activeTerminal;
  if (active && active.name !== "FORGE AI-DLC") {
    active.show(false);
    terminalFocusReturned = true;
    return;
  }
  const session = vscode.window.terminals.find((item) => item.name !== "FORGE AI-DLC");
  if (session) {
    session.show(false);
    terminalFocusReturned = true;
  }
}

function closeStatusTabs() {
  for (const group of vscode.window.tabGroups.all) {
    for (const tab of group.tabs) {
      if (tab.label === "FORGE AI-DLC") {
        vscode.window.tabGroups.close(tab);
      }
    }
  }
}

function terminalSessionOpen(root) {
  const file = path.join(root, ".forge", "terminal.json");
  if (!fs.existsSync(file)) {
    return false;
  }
  try {
    return !!JSON.parse(fs.readFileSync(file, "utf8")).open;
  } catch (error) {
    return false;
  }
}

function revealTerminalSidebar(root) {
  const open = terminalSessionOpen(root);
  if (open === terminalSidebarOpen) {
    return;
  }
  terminalSidebarOpen = open;
  if (open) {
    revealAidlcSidebar();
    return;
  }
  terminalSidebarOpen = false;
  terminalFocusReturned = false;
  setSessionContext(false);
  hideAidlcSidebar();
  vscode.commands.executeCommand("workbench.view.explorer");
}

function closeStuckSidebarTerminals() {
  for (const item of vscode.window.terminals) {
    if (item.name === "FORGE AI-DLC") {
      item.dispose();
    }
  }
}

function openPanel(root) {
  if (panel) {
    panel.reveal(vscode.ViewColumn.One);
    refreshPanel();
    return;
  }
  panel = vscode.window.createWebviewPanel(
    "forge.panel",
    "FORGE",
    vscode.ViewColumn.One,
    { enableScripts: true, retainContextWhenHidden: true }
  );
  panel.webview.html = panelHtml();
  panel.webview.onDidReceiveMessage(async (message) => {
    if (message && message.type === "submit") {
      await submitFromPanel(root, String(message.text || ""));
    }
  });
  panel.onDidDispose(() => {
    panel = null;
  });
  refreshPanel();
}

function refreshPanel() {
  if (!panel) {
    return;
  }
  const root = findForgeRoot();
  panel.webview.postMessage({
    type: "state",
    messages: readChat(root).messages,
    sidebar: sidebarLines(),
    orchestrator: orchestratorLine(root),
    cwd: shortCwd(root),
  });
}

async function submitFromPanel(root, text) {
  const line = text.trim();
  if (!line) {
    return;
  }
  appendChat(root, line, "user");
  refreshPanel();
  if (line === "/exit" || line === "/quit" || line === "/q" || line === "exit" || line === "quit" || line === "q") {
    if (panel) {
      panel.dispose();
    }
    return;
  }
  const command = sessionCommand(line);
  try {
    const body = await postJson("/api/ide/command", {
      text: command,
      user: process.env.FORGE_IDE_USER || "ide-user",
      email: process.env.FORGE_SESSION_EMAIL || process.env.FORGE_ADMIN_EMAIL || "",
      password: process.env.FORGE_SESSION_PASSWORD || process.env.FORGE_ADMIN_PASSWORD || "",
      source: "ide",
    });
    const reply = [body.text || ""].concat((body.messages || []).map((item) => item.text || "")).filter(Boolean).join("\n");
    appendChat(root, reply || "FORGE did not return a message.", "forge");
    await refreshSidebar(root);
  } catch (error) {
    appendChat(root, "FORGE is not running. Start it with bin/forge.", "forge");
  }
  refreshPanel();
}

function sessionCommand(line) {
  return String(line || "").trim().replace(/^\//, "");
}

function readChat(root) {
  const file = root ? path.join(root, ".forge", "chat.json") : "";
  if (!file || !fs.existsSync(file)) {
    return { messages: [{ role: "forge", text: "What should FORGE do first? Type a requirement or a command." }] };
  }
  try {
    const data = JSON.parse(fs.readFileSync(file, "utf8"));
    return { messages: data.messages || [] };
  } catch (error) {
    return { messages: [] };
  }
}

function appendChat(root, text, role) {
  const file = path.join(root, ".forge", "chat.json");
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const data = readChat(root);
  for (const line of String(text || "").split(/\r?\n/)) {
    if (line) {
      data.messages.push({ role, text: line });
    }
  }
  fs.writeFileSync(file, JSON.stringify({ messages: data.messages.slice(-200) }, null, 2) + "\n");
}

function orchestratorLine(root) {
  const file = root ? path.join(root, ".forge", "sidebar.json") : "";
  if (file && fs.existsSync(file)) {
    try {
      const data = JSON.parse(fs.readFileSync(file, "utf8"));
      const current = (data.lines || []).find((line) => String(line).startsWith("Current"));
      if (current) {
        return `Orchestrator · ${String(current).replace(/^Current\s+/, "")}`;
      }
    } catch (error) {
      return "Orchestrator · Not recorded";
    }
  }
  return "Orchestrator · Not recorded";
}

function shortCwd(root) {
  const home = process.env.HOME || "";
  if (root && home && root.startsWith(home)) {
    return "~" + root.slice(home.length);
  }
  return root || "";
}

async function refreshSidebar(root) {
  try {
    const data = await postJson("/api/ide/sidebar", {
      email: process.env.FORGE_SESSION_EMAIL || process.env.FORGE_ADMIN_EMAIL || "",
      password: process.env.FORGE_SESSION_PASSWORD || process.env.FORGE_ADMIN_PASSWORD || "",
      session: "FORGE",
      mode: "attach",
    });
    if (!data.signed_in || !data.sdlc) {
      return;
    }
    const lines = [];
    lines.push(data.status || "Idle");
    lines.push(data.role || "FORGE");
    if (data.sdlc) {
      const flow = data.flow || {};
      lines.push("", "AI-DLC");
      lines.push(`Current  ${flow.current || "Idle"}`);
      lines.push(`Requests  ${flow.requests || "0"} at a time`);
      lines.push(`Duration  ${flow.duration || "Not recorded"}`);
      for (const row of data.sdlc) {
        const mark = row.current ? "▶" : "•";
        let line = `${mark} ${row.stage}  ${row.agent}`;
        if (row.model && row.model !== "Not recorded") {
          line += `  ${row.model}`;
        }
        lines.push(line);
      }
    }
    fs.mkdirSync(path.join(root, ".forge"), { recursive: true });
    fs.writeFileSync(path.join(root, ".forge", "sidebar.json"), JSON.stringify({
      signed_in: !!data.signed_in,
      status: data.status || "Idle",
      role: data.role || "",
      lines,
    }, null, 2) + "\n");
  } catch (error) {
    return;
  }
}

function postJson(apiPath, payload) {
  const base = process.env.PUBLIC_URL || "http://127.0.0.1:8010";
  const url = new URL(apiPath, base);
  const body = JSON.stringify(payload);
  return new Promise((resolve, reject) => {
    const request = http.request({
      hostname: url.hostname,
      port: url.port || 80,
      path: url.pathname,
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Content-Length": Buffer.byteLength(body),
      },
    }, (response) => {
      const chunks = [];
      response.on("data", (chunk) => chunks.push(chunk));
      response.on("end", () => {
        if (response.statusCode !== 200) {
          reject(new Error("FORGE answered " + response.statusCode));
          return;
        }
        resolve(JSON.parse(Buffer.concat(chunks).toString("utf8") || "{}"));
      });
    });
    request.on("error", reject);
    request.write(body);
    request.end();
  });
}

function panelHtml() {
  return `<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8" />
  <style>
    html, body { height: 100%; margin: 0; background: var(--vscode-editor-background); color: var(--vscode-foreground); font-family: var(--vscode-font-family); }
    .shell { display: flex; height: 100%; }
    .main { flex: 1; display: flex; flex-direction: column; min-width: 0; }
    .hero { flex: 1; overflow: auto; padding: 28px 32px 12px; }
    .brand { text-align: center; margin: 24px 0 18px; }
    .brand h1 { margin: 8px 0 0; font-size: 22px; font-weight: 600; }
    .mark { color: #e8a317; font-size: 28px; }
    .messages { display: flex; flex-direction: column; gap: 10px; }
    .msg { white-space: pre-wrap; line-height: 1.45; }
    .user { align-self: flex-end; max-width: 80%; background: var(--vscode-input-background); border: 1px solid var(--vscode-input-border, #3c3c3c); border-radius: 10px; padding: 8px 10px; }
    .side { width: 240px; border-left: 1px solid var(--vscode-panel-border, #333); padding: 16px 14px; overflow: auto; font: 12px var(--vscode-editor-font-family), monospace; line-height: 1.45; }
    .composer { padding: 12px 18px 16px; }
    .box { border: 1px solid #8a8a8a; border-radius: 10px; padding: 10px 12px 8px; }
    .row { display: flex; align-items: center; gap: 8px; }
    .prompt { color: #e8a317; }
    input { flex: 1; background: transparent; border: 0; outline: none; color: var(--vscode-foreground); font: 13px var(--vscode-editor-font-family), monospace; }
    .orch, .cwd { color: var(--vscode-descriptionForeground); font: 12px var(--vscode-editor-font-family), monospace; margin-top: 6px; }
  </style>
</head>
<body>
  <div class="shell">
    <div class="main">
      <div class="hero">
        <div class="brand"><div class="mark">⚒</div><h1>FORGE</h1></div>
        <div class="messages" id="messages"></div>
      </div>
      <div class="composer">
        <div class="box">
          <div class="row"><span class="prompt">⚒</span><span>forge ›</span><input id="input" placeholder="Type a requirement, or a command" /></div>
          <div class="orch" id="orch">Orchestrator · Not recorded</div>
        </div>
        <div class="cwd" id="cwd"></div>
      </div>
    </div>
    <aside class="side" id="side"></aside>
  </div>
  <script>
    const vscode = acquireVsCodeApi();
    const input = document.getElementById("input");
    const messages = document.getElementById("messages");
    const side = document.getElementById("side");
    const orch = document.getElementById("orch");
    const cwd = document.getElementById("cwd");
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        vscode.postMessage({ type: "submit", text: input.value });
        input.value = "";
      }
    });
    window.addEventListener("message", (event) => {
      const data = event.data || {};
      if (data.type !== "state") return;
      messages.innerHTML = (data.messages || []).map((item) => {
        const role = item.role === "user" ? "user" : "forge";
        return '<div class="msg ' + role + '">' + escapeHtml(item.text || "") + "</div>";
      }).join("");
      side.innerHTML = (data.sidebar || []).map((line) => "<div>" + (escapeHtml(line) || "&nbsp;") + "</div>").join("");
      orch.textContent = data.orchestrator || "Orchestrator · Not recorded";
      cwd.textContent = data.cwd || "";
      messages.parentElement.scrollTop = messages.parentElement.scrollHeight;
    });
    function escapeHtml(text) {
      return String(text || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    }
    input.focus();
  </script>
</body>
</html>`;
}

function findForgeRoot() {
  const folders = vscode.workspace.workspaceFolders || [];
  const candidates = [];
  for (const folder of folders) {
    const start = folder.uri.fsPath;
    candidates.push(start, path.join(start, "forge"), path.join(start, "forge", "forge"));
  }
  for (const candidate of candidates) {
    if (
      fs.existsSync(path.join(candidate, "bin", "forge"))
      || fs.existsSync(path.join(candidate, "bin", "forge.cmd"))
    ) {
      return candidate;
    }
  }
  return "";
}

module.exports = { activate, deactivate, findForgeRoot, sessionCommand, terminalSessionOpen };
