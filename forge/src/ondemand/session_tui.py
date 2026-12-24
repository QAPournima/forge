"""Fixed terminal session. The AI-DLC sidebar lives in the IDE, not in these lines."""

from __future__ import annotations

import os
import select
import shutil
import sys
import termios
import threading
import tty

from ondemand.session_chat import append_chat, load_chat, replace_chat
from ondemand.session_sidebar import ANSI
from ondemand.slash_commands import slash_menu

PROMPT = "\033[38;5;214m⚒\033[0m  forge › "


class SessionScreen:
    def __init__(self, load_sidebar, session: dict):
        self.load_sidebar = load_sidebar
        self.session = session
        self.left: list[str] = []
        self.tick = 0
        self.data = {}
        self.typed = ""
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._flash: threading.Thread | None = None
        self._prompting = False
        self.active = False
        self._drawn_size = (0, 0)

    def start(self, lines: list[str] | None = None) -> None:
        self.active = True
        self.left = list(lines or [])
        self.data = self.load_sidebar(self.session)
        replace_chat(self.left, orchestrator_line(self.data))
        sys.stdout.write("\033[?1049h\033[H\033[2J")
        sys.stdout.flush()
        self.draw()
        self._flash = threading.Thread(target=self._flash_loop, daemon=True)
        self._flash.start()

    def stop(self) -> None:
        self._stop.set()
        if self._flash is not None:
            self._flash.join(timeout=1)
        if self.active:
            sys.stdout.write("\033[?25h\033[?1049l")
            sys.stdout.flush()
        self.active = False

    def add(self, text: str) -> None:
        self.typed = ""
        for line in (text or "").splitlines() or [""]:
            self.left.append(line)
        self.data = self.load_sidebar(self.session)
        append_chat(text, "forge", orchestrator_line(self.data))
        self.draw()

    def prompt(self) -> str:
        self._prompting = True
        self.typed = ""
        self.draw()
        fd = sys.stdin.fileno()
        try:
            old = termios.tcgetattr(fd)
        except termios.error:
            return self._readline_prompt()
        try:
            tty.setcbreak(fd)
            while True:
                char = _read_char(fd)
                if char == "":
                    return "exit"
                if char == "\x1b":
                    _read_escape(fd)
                    self.draw()
                    continue
                if char in {"\n", "\r"}:
                    line = self.typed.strip()
                    self.typed = ""
                    self.draw()
                    return line
                if char == "\x03":
                    return "exit"
                if char in {"\x7f", "\b"}:
                    self.typed = self.typed[:-1]
                elif char.isprintable():
                    self.typed += char
                self.draw()
        except KeyboardInterrupt:
            return "exit"
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
            self._prompting = False

    def _readline_prompt(self) -> str:
        try:
            line = sys.stdin.readline()
        except KeyboardInterrupt:
            return "exit"
        finally:
            self._prompting = False
        if line == "":
            return "exit"
        return line.strip()

    def draw(self) -> None:
        with self._lock:
            self._draw_unlocked()
            if self._prompting:
                self._write_prompt()

    def _draw_unlocked(self) -> None:
        columns, rows = _size()
        box = self._input_box(columns)
        box_top = rows - len(box) + 1
        menu = slash_menu(self.typed) if self._prompting else []
        menu_start = box_top - len(menu)
        visible = self.left[-max(0, menu_start - 1):]
        self._drawn_size = (columns, rows)
        out = ["\033[H\033[2J"]
        for index in range(rows):
            row = index + 1
            if row >= box_top:
                out.append(_left_cell(row, box[row - box_top], columns))
                continue
            if menu and row >= menu_start:
                left = menu[row - menu_start]
            else:
                left = visible[index] if index < len(visible) and row < menu_start else ""
            out.append(_left_cell(row, left, columns))
        sys.stdout.write("".join(out))
        sys.stdout.flush()

    def _draw_prompt(self) -> None:
        with self._lock:
            self._write_prompt()

    def _write_prompt(self) -> None:
        columns, rows = _size()
        box = self._input_box(columns)
        box_top = rows - len(box) + 1
        wrap = wrap_input(self.typed, max(8, columns - 4))
        cursor_row = box_top + len(wrap)
        last = wrap[-1]
        cursor_col = 3 + _visible_len(last)
        out = []
        for offset, line in enumerate(box):
            out.append(_left_cell(box_top + offset, line, columns))
        out.append(f"\033[{cursor_row};{cursor_col}H\033[?25h")
        sys.stdout.write("".join(out))
        sys.stdout.flush()

    def _flash_loop(self) -> None:
        while not self._stop.wait(0.4):
            resized = _size() != self._drawn_size
            self.data = self.load_sidebar(self.session)
            shared = [row.get("text") or "" for row in load_chat().get("messages") or []]
            with self._lock:
                if shared and shared != self.left:
                    self.left = shared
                    resized = True
                if resized:
                    self._draw_unlocked()
                if self._prompting:
                    self._write_prompt()

    def _prompt_row(self, rows: int) -> int:
        columns, _rows = _size()
        box = self._input_box(columns)
        return rows - len(box) + 2

    def _input_box(self, left_width: int) -> list[str]:
        inner = max(8, left_width - 4)
        wrap = wrap_input(self.typed, inner)
        border = "─" * max(0, left_width - 2)
        lines = [f"╭{border}╮"]
        for line in wrap:
            lines.append(f"│ {_pad_plain(line, inner)} │")
        lines.append(f"│ {_pad_plain(orchestrator_line(self.data), inner)} │")
        lines.append(f"╰{border}╯")
        lines.append(_short_cwd())
        return lines

    def _current(self) -> bool:
        return any(row.get("current") for row in self.data.get("sdlc") or [])


def _read_char(fd: int) -> str:
    data = os.read(fd, 1)
    return data.decode("utf-8", "replace") if data else ""


def _read_escape(fd: int) -> str:
    """Drop arrow keys, scroll, and other terminal escape sequences."""
    seq = ""
    while True:
        ready, _, _ = select.select([fd], [], [], 0.05)
        if not ready:
            break
        char = _read_char(fd)
        if not char:
            break
        seq += char
        if char.isalpha() or char in {"~", "@"}:
            break
    return seq


def _size() -> tuple[int, int]:
    try:
        size = os.get_terminal_size(sys.stdout.fileno())
        columns, rows = size.columns, size.lines
    except OSError:
        fallback = shutil.get_terminal_size((100, 24))
        columns, rows = fallback.columns, fallback.lines
    return max(40, columns), max(12, rows)


def _side_width(columns: int) -> int:
    return min(36, max(28, columns // 3))


def wrap_input(typed: str, width: int) -> list[str]:
    width = max(8, width)
    first_room = max(1, width - _visible_len(PROMPT))
    if not typed:
        return [PROMPT]
    lines = [PROMPT + typed[:first_room]]
    rest = typed[first_room:]
    while rest:
        lines.append(rest[:width])
        rest = rest[width:]
    return lines


def orchestrator_line(data: dict) -> str:
    stage = ((data or {}).get("flow") or {}).get("stage") or ""
    agents = {row.get("route"): row for row in (data or {}).get("agents") or []}
    agent = agents.get(stage)
    if agent is None:
        current = next((row for row in (data or {}).get("sdlc") or [] if row.get("current")), None)
        if current is None:
            return "Orchestrator · Not recorded"
        module = current.get("key") or current.get("stage") or "Not recorded"
        provider = current.get("provider") or "Not recorded"
        model = current.get("model_id") or current.get("model") or "Not recorded"
        return f"Orchestrator · {module} · {model} ({provider})"
    module = agent.get("route") or "Not recorded"
    provider = agent.get("provider") or "Not recorded"
    model = agent.get("model_id") or "Not recorded"
    name = agent.get("name") or module
    return f"Orchestrator · {module} · {name} · {model} ({provider})"


def _short_cwd() -> str:
    path = os.getcwd()
    home = os.path.expanduser("~")
    if path == home:
        return "~"
    if path.startswith(home + os.sep):
        return "~" + path[len(home):]
    return path


def _pad_plain(text: str, width: int) -> str:
    visible = ANSI.sub("", text or "")
    if len(visible) > width:
        text = visible[: max(0, width - 1)] + "…"
        visible = text
    return (text or "") + (" " * max(0, width - len(visible)))


def _visible_len(text: str) -> int:
    return len(ANSI.sub("", text or ""))


def _left_cell(row: int, text: str, width: int) -> str:
    clipped = _clip_plain(text, width)
    return f"\033[{row};1H{clipped}\033[K"


def _right_cell(row: int, text: str, left_width: int, side_width: int) -> str:
    return f"\033[{row};{left_width + 2}H{_pad(text, side_width)}"


def _clip_plain(text: str, width: int) -> str:
    visible = ANSI.sub("", text or "")
    if len(visible) <= width:
        return text or ""
    return visible[: max(0, width - 1)] + "…"


def _pad(text: str, width: int) -> str:
    visible = ANSI.sub("", text or "")
    if len(visible) > width:
        clipped = visible[: max(0, width - 1)] + "…"
        if (text or "").startswith("\033["):
            return f"\033[1m{clipped}\033[0m" if "\033[5;7m" not in text else f"\033[5;7m{clipped}\033[0m"
        text = clipped
        visible = clipped
    return text + (" " * max(0, width - len(visible)))
