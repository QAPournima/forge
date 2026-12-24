const vscode = require("vscode");
const fs = require("fs");
const http = require("http");
const path = require("path");

let terminal = null;
let panel = null;
let sidebarTerminal = null;
let sidebarWrite = null;
const panels = [];

function activate(context) {
  const item = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 1000);
  item.text = "$(tools) FORGE";
  item.tooltip = "Open FORGE";
  item.command = "forge.open";
  item.show();
  context.subscriptions.push(item);
  context.subscriptions.push(vscode.commands.registerCommand("forge.open", openForge));
  context.subscriptions.push(vscode.window.onDidCloseTerminal((closed) => {
    if (closed === terminal) {
      terminal = null;
    }
    if (closed === sidebarTerminal) {
      sidebarTerminal = null;
    }
  }));
  context.subscriptions.push(vscode.window.onDidOpenTerminal((opened) => {
    if (isForgeSessionTerminal(opened)) {
      terminal = opened;
      ensureSidebarTerminal(opened);
    }
  }));
  const sidebar = new ForgeSidebar();
  context.subscriptions.push(vscode.window.registerWebviewViewProvider("forge.sidebar", sidebar));
  context.subscriptions.push(vscode.window.registerWebviewViewProvider("forge.sidebarSecondary", sidebar));
  const timer = setInterval(() => {
    sidebar.refresh();
    refreshPanel();
    renderSidebarTerminal();
    const session = findForgeSessionTerminal();
    if (session) {
      terminal = session;
      ensureSidebarTerminal(session);
    }
  }, 1000);
  context.subscriptions.push({ dispose: () => clearInterval(timer) });
}

function deactivate() {}

class ForgeSidebar {
  resolveWebviewView(view) {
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
    for (const view of panels) {
      view.webview.html = sidebarHtml(lines);
    }
    renderSidebarTerminal();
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

function sidebarHtml(lines) {
  const body = lines.map((line) => `<div>${escapeHtml(line) || "&nbsp;"}</div>`).join("");
  return `<!DOCTYPE html>
<html>
<body style="margin:0;padding:12px;background:transparent;color:var(--vscode-foreground);font:12px var(--vscode-editor-font-family), monospace;line-height:1.45;">
${body}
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
  openSessionTerminal(root);
  vscode.commands.executeCommand("workbench.view.extension.forge-sidebar-secondary");
}

function openSessionTerminal(root) {
  const existing = findForgeSessionTerminal();
  if (existing) {
    terminal = existing;
    existing.show();
    ensureSidebarTerminal(existing);
    return;
  }
  terminal = vscode.window.createTerminal({ name: "FORGE", cwd: root });
  terminal.show();
  const launcher = process.platform === "win32" ? "bin\\forge.cmd" : "bin/forge";
  terminal.sendText(launcher, true);
  ensureSidebarTerminal(terminal);
}

function findForgeSessionTerminal() {
  return vscode.window.terminals.find((item) => isForgeSessionTerminal(item)) || null;
}

function isForgeSessionTerminal(item) {
  const name = String(item && item.name || "");
  return name === "FORGE" || (name.startsWith("FORGE ") && name !== "FORGE AI-DLC");
}

function ensureSidebarTerminal(parent) {
  if (sidebarTerminal) {
    renderSidebarTerminal();
    return;
  }
  sidebarWrite = new vscode.EventEmitter();
  const pty = {
    onDidWrite: sidebarWrite.event,
    open: () => renderSidebarTerminal(),
    close: () => {
      sidebarTerminal = null;
    },
    handleInput: () => {},
  };
  sidebarTerminal = vscode.window.createTerminal({
    name: "FORGE AI-DLC",
    pty,
    location: parent ? { parentTerminal: parent } : undefined,
  });
  renderSidebarTerminal();
}

function renderSidebarTerminal() {
  if (!sidebarWrite) {
    return;
  }
  const lines = sidebarLines();
  sidebarWrite.fire("\x1b[2J\x1b[H" + lines.join("\r\n") + "\r\n");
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
  const text = String(line || "").trim();
  const lowered = text.toLowerCase();
  if (!text || lowered.startsWith("qualityhub") || lowered.startsWith("change") || lowered.startsWith("/")) {
    return text.replace(/^\//, "");
  }
  const first = lowered.split(/\s+/)[0];
  const known = new Set([
    "specify", "validate", "develop", "support", "start", "approve", "yes", "ok",
    "no", "skip", "cancel", "details", "status", "aidlc", "help", "session",
  ]);
  return known.has(first) ? text : `specify ${text}`;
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

module.exports = { activate, deactivate, findForgeRoot, sessionCommand };
