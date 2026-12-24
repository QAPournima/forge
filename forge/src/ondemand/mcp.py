"""MCP server so an open Claude, OpenCode, or Cursor session can run the FORGE workflow."""

from __future__ import annotations

import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

PROTOCOL = "2024-11-05"
_STDIO_FRAMING = "jsonl"
TOOLS = [
    {
        "name": "forge_command",
        "description": "Run a FORGE workflow command. Same sentences as Slack: specify, validate, develop, support, start, approve, skip.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Command text, for example specify SPEC-12"},
                "auto": {"type": "boolean", "description": "Start with auto mode"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "forge_status",
        "description": "Show the current FORGE workflow status for this IDE user.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def handle_rpc(message: dict) -> dict | None:
    method = message.get("method")
    ident = message.get("id")
    if method == "notifications/initialized" or ident is None:
        return None
    if method == "initialize":
        return _ok(ident, {
            "protocolVersion": PROTOCOL,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "forge", "version": "0.1.0"},
        })
    if method == "tools/list":
        return _ok(ident, {"tools": TOOLS})
    if method == "tools/call":
        params = message.get("params") or {}
        return _ok(ident, _call(params.get("name") or "", params.get("arguments") or {}))
    if method == "ping":
        return _ok(ident, {})
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": f"Unknown method {method}"}}


def serve_stdio() -> None:
    while True:
        message = _read_message()
        if message is None:
            return
        reply = handle_rpc(message)
        if reply is not None:
            _write_message(reply)


def _call(name: str, arguments: dict) -> dict:
    if name == "forge_status":
        text = "status"
        auto = False
    elif name == "forge_command":
        text = str(arguments.get("text") or "")
        auto = bool(arguments.get("auto"))
    else:
        return {"content": [{"type": "text", "text": f"Unknown tool {name}."}], "isError": True}
    body = _post(text, auto)
    lines = [body.get("text") or ""]
    for item in body.get("messages") or []:
        line = (item.get("text") or "").strip()
        if line:
            lines.append(line)
    return {
        "content": [{"type": "text", "text": "\n".join(line for line in lines if line)}],
        "isError": not body.get("ok", False),
    }


def _post(text: str, auto: bool) -> dict:
    base = os.environ.get("PUBLIC_URL", "http://127.0.0.1:8010").rstrip("/")
    payload = json.dumps({
        "text": text,
        "user": os.environ.get("FORGE_IDE_USER", "ide-user"),
        "auto": auto,
        "source": "ide",
    }).encode()
    headers = {"Content-Type": "application/json"}
    token = os.environ.get("FORGE_IDE_TOKEN", "").strip()
    if token:
        headers["X-Forge-Ide-Token"] = token
    request = Request(f"{base}/api/ide/command", data=payload, method="POST", headers=headers)
    try:
        with urlopen(request, timeout=120) as response:
            return json.loads(response.read().decode())
    except HTTPError as exc:
        detail = exc.read().decode() if exc.fp else ""
        return {"ok": False, "text": f"FORGE answered {exc.code}. {detail}".strip(), "messages": []}
    except URLError:
        return {"ok": False, "text": "FORGE is not running. Start it with: forge", "messages": []}


def _ok(ident, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def _read_message() -> dict | None:
    """Read one newline JSON message, or a Content-Length framed message."""
    global _STDIO_FRAMING
    header = sys.stdin.buffer.readline()
    if not header:
        return None
    if header.lower().startswith(b"content-length:"):
        _STDIO_FRAMING = "content-length"
        length = int(header.split(b":", 1)[1].strip() or 0)
        while True:
            line = sys.stdin.buffer.readline()
            if line in {b"\r\n", b"\n", b""}:
                break
        raw = sys.stdin.buffer.read(length)
        return json.loads(raw.decode())
    line = header.decode().strip()
    if not line:
        return _read_message()
    _STDIO_FRAMING = "jsonl"
    return json.loads(line)


def _write_message(message: dict) -> None:
    raw = json.dumps(message).encode()
    if _STDIO_FRAMING == "content-length":
        sys.stdout.buffer.write(f"Content-Length: {len(raw)}\r\n\r\n".encode() + raw)
    else:
        sys.stdout.buffer.write(raw + b"\n")
    sys.stdout.buffer.flush()


def main() -> None:
    serve_stdio()


if __name__ == "__main__":
    main()
