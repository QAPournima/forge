"""Command-line client for the IDE workflow. Talks to the running FORGE server."""

from __future__ import annotations

import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ondemand.ide import HELP


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    user = os.environ.get("FORGE_IDE_USER", "ide-user")
    auto = False
    cleaned = []
    index = 0
    while index < len(args):
        item = args[index]
        if item == "--user" and index + 1 < len(args):
            user = args[index + 1]
            index += 2
            continue
        if item == "--auto":
            auto = True
            index += 1
            continue
        cleaned.append(item)
        index += 1
    text = " ".join(cleaned).strip()
    if not text or text in {"help", "-h", "--help"}:
        print(HELP)
        return 0
    code, body = post_command(text, user=user, auto=auto)
    if body is None:
        return code
    print(body.get("text") or "")
    for message in body.get("messages") or []:
        line = (message.get("text") or "").strip()
        if line:
            print(line)
    return code


def post_command(text: str, user: str = "", auto: bool = False) -> tuple[int, dict | None]:
    user = user or os.environ.get("FORGE_IDE_USER", "ide-user")
    base = os.environ.get("PUBLIC_URL", "http://127.0.0.1:8010").rstrip("/")
    payload = json.dumps({
        "text": text,
        "user": user,
        "auto": auto,
        "email": (os.environ.get("FORGE_SESSION_EMAIL") or os.environ.get("FORGE_ADMIN_EMAIL") or "").strip(),
        "password": os.environ.get("FORGE_SESSION_PASSWORD") or os.environ.get("FORGE_ADMIN_PASSWORD") or "",
        "source": "terminal",
    }).encode()
    headers = {"Content-Type": "application/json"}
    token = os.environ.get("FORGE_IDE_TOKEN", "").strip()
    if token:
        headers["X-Forge-Ide-Token"] = token
    request = Request(f"{base}/api/ide/command", data=payload, method="POST", headers=headers)
    try:
        with urlopen(request, timeout=120) as response:
            body = json.loads(response.read().decode())
    except HTTPError as exc:
        detail = exc.read().decode() if exc.fp else ""
        print(f"FORGE answered {exc.code}. {detail}".strip())
        return 1, None
    except URLError:
        print("FORGE is not running. Start it with: python -m ondemand.cli serve")
        return 1, None
    return (0 if body.get("ok") else 1), body


def post_progress(after_id: int = 0) -> dict | None:
    base = os.environ.get("PUBLIC_URL", "http://127.0.0.1:8010").rstrip("/")
    payload = json.dumps({"after_id": after_id}).encode()
    headers = {"Content-Type": "application/json"}
    token = os.environ.get("FORGE_IDE_TOKEN", "").strip()
    if token:
        headers["X-Forge-Ide-Token"] = token
    request = Request(f"{base}/api/ide/progress", data=payload, method="POST", headers=headers)
    try:
        with urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode())
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError):
        return None


if __name__ == "__main__":
    raise SystemExit(main())
