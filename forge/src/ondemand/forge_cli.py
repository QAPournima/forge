"""Launch FORGE from the terminal the same way Claude or OpenCode starts."""

from __future__ import annotations

import getpass
import json
import os
import shutil
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen

from ondemand.ide import HELP
from ondemand.ide_cli import post_command
from ondemand.llm_session import attach_workflow, banner, detect_session, project_root
from ondemand.mcp import serve_stdio
from ondemand.session_sidebar import render_session_screen, render_sidebar
from ondemand.session_tui import SessionScreen
from ondemand.slash_commands import model_lines, resolve_slash, slash_menu


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in {"-h", "--help", "help"} and len(args) == 1:
        print(_launch_help())
        return 0
    if args and args[0] == "mcp":
        serve_stdio()
        return 0

    force = ""
    print_session = False
    print_sidebar = False
    no_repl = False
    cleaned = []
    index = 0
    while index < len(args):
        item = args[index]
        if item == "--standalone":
            force = "standalone"
            index += 1
            continue
        if item == "--attach":
            if index + 1 < len(args) and args[index + 1] in {"claude", "opencode", "cursor"}:
                force = args[index + 1]
                index += 2
            else:
                force = "attach"
                index += 1
            continue
        if item == "--print-session":
            print_session = True
            index += 1
            continue
        if item == "--print-sidebar":
            print_sidebar = True
            index += 1
            continue
        if item == "--no-repl":
            no_repl = True
            index += 1
            continue
        cleaned.append(item)
        index += 1

    session = detect_session(force=force)
    attach_workflow(session)
    if print_session:
        print(json.dumps(session))
        print(banner(session))
        return 0
    if print_sidebar:
        if not _ensure_server():
            return 1
        print("\n".join(render_sidebar(_load_sidebar(session), width=_sidebar_width())))
        return 0

    if not cleaned:
        if not _ensure_server():
            return 1
        if not _ensure_signed_in(session):
            return 1
        if sys.stdin.isatty() and sys.stdout.isatty() and not no_repl:
            return _repl(session, banner(session).splitlines())
        _show_session(session)
        if no_repl:
            return 0
        piped = [line.strip() for line in sys.stdin if line.strip()]
        if piped:
            return _run_lines(piped, session)
        return 0

    if not _ensure_server():
        return 1
    if not _ensure_signed_in(session):
        return 1
    if sys.stdin.isatty() and sys.stdout.isatty() and not no_repl:
        return _repl(session, banner(session).splitlines(), first_command=cleaned)
    return _run_with_sidebar(cleaned, session)


def _repl(session: dict, opening: list[str] | None = None, first_command: list[str] | None = None) -> int:
    screen = SessionScreen(_load_sidebar, session)
    screen.start(opening or banner(session).splitlines())
    try:
        if first_command:
            code, text, latest_id = _command_result(first_command)
            screen.add(text)
            screen.note_progress_cursor(latest_id)
            if code and not text:
                screen.add("The command did not finish.")
        while True:
            line = screen.prompt()
            if not line:
                continue
            if line.startswith("/"):
                if _run_slash(screen, session, line):
                    return 0
                continue
            if line in {"exit", "quit", "q"}:
                return 0
            if line in {"help", "?"}:
                screen.add(HELP)
                continue
            if line == "session":
                screen.add(banner(session))
                continue
            if _is_clear(line):
                screen.clear_chat()
                continue
            screen.add(line, "user")
            finished = screen.follow(lambda: _command_result(session_command(line).split(), screen.messages))
            if finished is None:
                return 0
            _code, text, latest_id = finished
            screen.add(text)
            screen.note_progress_cursor(latest_id)
    finally:
        screen.stop()
    return 0


def _run_lines(lines: list[str], session: dict | None = None) -> int:
    code = 0
    for line in lines:
        if line in {"exit", "quit", "q"} or line in {"/exit", "/quit", "/q"}:
            break
        if line in {"help", "?"} or line in {"/help", "/"}:
            print(HELP)
            continue
        if _is_clear(line) or line.strip().lower() == "/clear":
            continue
        result = _run_with_sidebar(line.split(), session or {}, show_banner=False)
        if result:
            code = result
    if session:
        _show_session(session)
    return code


def _run_with_sidebar(args: list[str], session: dict, show_banner: bool = True) -> int:
    text = session_command(" ".join(args).strip())
    if not text or text in {"help", "-h", "--help"}:
        print(HELP)
        return 0
    code, body = post_command(text)
    if body is None:
        return code
    lines = [body.get("text") or ""]
    for message in body.get("messages") or []:
        line = (message.get("text") or "").strip()
        if line:
            lines.append(line)
    main = "\n".join(line for line in lines if line)
    if show_banner and not main:
        main = banner(session)
    elif show_banner:
        main = f"{banner(session)}\n\n{main}"
    _show_session(session, main=main)
    return code


def _run_slash(screen: SessionScreen, session: dict, line: str) -> bool:
    command = resolve_slash(line)
    if command in {"/exit", "/quit", "/q"}:
        return True
    if command == "/help" or command == "/":
        screen.add("Slash commands\n" + "\n".join(slash_menu("/")))
        return False
    if command == "/model":
        screen.add("\n".join(model_lines(_load_sidebar(session))))
        return False
    if command == "/status":
        finished = screen.follow(lambda: _command_result(["status"]))
        if finished is None:
            return True
        screen.add(finished[1])
        screen.note_progress_cursor(finished[2])
        return False
    if command == "/aidlc":
        finished = screen.follow(lambda: _command_result(["aidlc"]))
        if finished is None:
            return True
        screen.add(finished[1])
        screen.note_progress_cursor(finished[2])
        return False
    if command == "/session":
        screen.add(banner(session))
        return False
    if command == "/clear":
        screen.clear_chat()
        return False
    screen.add("Unknown slash command. Type / for the list.")
    return False


def _is_clear(line: str) -> bool:
    """A normal terminal clear. This stays in the session and is not a FORGE sentence."""
    return (line or "").strip().lower() in {"clear", "cls"}


def session_command(line: str) -> str:
    """Send the typed line through the same command rules as Slack."""
    return (line or "").strip()


def reply_text(body: dict, seen: list[dict] | None = None) -> str:
    """Show the new reply. Older thread lines already in the chat stay out."""
    known = {(row.get("text") or "").strip() for row in seen or []}
    primary = (body.get("text") or "").strip()
    lines = [primary] if primary else []
    for message in body.get("messages") or []:
        line = (message.get("text") or "").strip()
        if line and line not in known and line != primary:
            lines.append(line)
            known.add(line)
    return "\n".join(lines)


def _command_result(args: list[str], seen: list[dict] | None = None) -> tuple[int, str, int]:
    text = session_command(" ".join(args).strip())
    if not text or text in {"help", "-h", "--help"}:
        return 0, HELP, 0
    code, body = post_command(text)
    if body is None:
        return code, "FORGE did not run that command.", 0
    return code, reply_text(body, seen), int(body.get("latest_id") or 0)


def _show_session(session: dict, main: str = "") -> None:
    data = _load_sidebar(session)
    left = main or banner(session)
    width = _sidebar_width()
    print(render_session_screen(left, render_sidebar(data, width=width)))


def _sidebar_width() -> int:
    columns = shutil.get_terminal_size((100, 24)).columns
    if columns < 78:
        return 42
    return min(42, max(32, columns // 3))


def _ensure_signed_in(session: dict) -> bool:
    data = _load_sidebar(session)
    if data.get("signed_in"):
        return True
    note = data.get("note") or "Sign in to FORGE."
    if sys.stdin.isatty() and sys.stdout.isatty():
        print(note)
        try:
            email = input("Email: ").strip()
            password = getpass.getpass("Password: ")
        except (EOFError, KeyboardInterrupt):
            print()
            return False
        if email:
            os.environ["FORGE_SESSION_EMAIL"] = email
        if password:
            os.environ["FORGE_SESSION_PASSWORD"] = password
        data = _load_sidebar(session)
        if data.get("signed_in"):
            return True
        note = data.get("note") or "Email or password is incorrect."
    print(note)
    print("FORGE did not start a session.")
    return False


def _load_sidebar(session: dict) -> dict:
    from urllib.error import HTTPError, URLError
    from urllib.request import Request, urlopen

    email = (
        os.environ.get("FORGE_SESSION_EMAIL")
        or os.environ.get("FORGE_ADMIN_EMAIL")
        or ""
    ).strip()
    password = (
        os.environ.get("FORGE_SESSION_PASSWORD")
        or os.environ.get("FORGE_ADMIN_PASSWORD")
        or ""
    )
    base = os.environ.get("PUBLIC_URL", "http://127.0.0.1:8010").rstrip("/")
    payload = json.dumps({
        "email": email,
        "password": password,
        "session": session.get("label") or "FORGE",
        "mode": session.get("mode") or "standalone",
    }).encode()
    headers = {"Content-Type": "application/json"}
    token = os.environ.get("FORGE_IDE_TOKEN", "").strip()
    if token:
        headers["X-Forge-Ide-Token"] = token
    request = Request(f"{base}/api/ide/sidebar", data=payload, method="POST", headers=headers)
    try:
        with urlopen(request, timeout=20) as response:
            data = json.loads(response.read().decode())
    except HTTPError as exc:
        data = {"signed_in": False, "status": "Idle", "note": f"FORGE answered {exc.code}."}
    except URLError:
        data = {"signed_in": False, "status": "Idle", "note": "FORGE is not running."}
    from ondemand.session_sidebar import write_sidebar_snapshot
    write_sidebar_snapshot(data)
    return data


def _ensure_server() -> bool:
    if os.environ.get("FORGE_SKIP_SERVE") == "1":
        return True
    if _healthy():
        return True
    root = project_root()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root / "src") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    subprocess.Popen(
        [sys.executable, "-m", "ondemand.cli", "serve"],
        cwd=str(root),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    for _ in range(40):
        if _healthy():
            return True
        time.sleep(0.25)
    print("FORGE did not start. Check PUBLIC_URL and the local server log.")
    return False


def _healthy() -> bool:
    base = os.environ.get("PUBLIC_URL", "http://127.0.0.1:8010").rstrip("/")
    try:
        with urlopen(f"{base}/health", timeout=2) as response:
            return response.status == 200
    except (URLError, OSError, TimeoutError):
        return False


def _launch_help() -> str:
    return (
        "Launch FORGE from the terminal, like Claude or OpenCode.\n\n"
        "  forge                         Start a session\n"
        "  forge specify SPEC-12         Run one workflow command\n"
        "  forge aidlc                   Show the AI-DLC in the sidebar\n"
        "  forge aidlc SPEC-12           Start the first stage this role can run\n"
        "  forge --standalone            Keep a FORGE-only session\n"
        "  forge --attach claude         Attach to Claude, OpenCode, or Cursor\n"
        "  forge mcp                     Start the MCP server for an open LLM session\n"
        "  forge --print-sidebar         Show the role sidebar for this session\n\n"
        + HELP
    )


if __name__ == "__main__":
    raise SystemExit(main())
