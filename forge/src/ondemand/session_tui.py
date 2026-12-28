"""Fixed terminal session. The AI-DLC status panel lives outside the terminal."""

from __future__ import annotations

import os
import re
import select
import shutil
import sys
import termios
import threading
import tty

from ondemand.ide import plain_chat
from ondemand.session_chat import append_chat, load_chat, mark_terminal_session, replace_chat
from ondemand.session_sidebar import ANSI
from ondemand.slash_commands import slash_menu

RESET = "\033[0m"
BOLD = "\033[1m"
ORANGE = "\033[38;5;214m"
CYAN = "\033[38;5;81m"
BLUE = "\033[38;5;75m"
GREEN = "\033[38;5;114m"
YELLOW = "\033[38;5;221m"
RED = "\033[38;5;203m"
WHITE = "\033[38;5;252m"
DIM = "\033[38;5;245m"
PROMPT = f"{ORANGE}⚒{RESET}  forge › "
CHAT_GAP = 2


class SessionScreen:
    def __init__(self, load_sidebar, session: dict):
        self.load_sidebar = load_sidebar
        self.session = session
        self.left: list[str] = []
        self.messages: list[dict] = []
        self.tick = 0
        self.data = {}
        self.typed = ""
        self.cursor = 0
        self.scroll = 0
        self.working = False
        self.progress_line = ""
        self.progress_active: list[dict] = []
        self.progress_after = 0
        self._progress_ready = False
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._flash: threading.Thread | None = None
        self._progress: threading.Thread | None = None
        self._prompting = False
        self.active = False
        self._drawn_size = (0, 0)
        self._chat_dirty = True
        self._printed = 0
        self._drawn_status = ""
        self.menu_index = 0

    def start(self, lines: list[str] | None = None) -> None:
        self.active = True
        self.data = self.load_sidebar(self.session)
        self.left = list(lines or [])
        self.messages = [{"role": "forge", "text": line} for line in self.left if line]
        replace_chat(self.left, orchestrator_line(self.data))
        mark_terminal_session(True)
        sys.stdout.write("\033[r\033[H\033[2J\033[3J\033[?25l")
        sys.stdout.flush()
        self._chat_dirty = True
        self._printed = 0
        self.draw()
        self._flash = threading.Thread(target=self._flash_loop, daemon=True)
        self._flash.start()
        self._progress = threading.Thread(target=self._progress_loop, daemon=True)
        self._progress.start()

    def stop(self) -> None:
        self._stop.set()
        if self._flash is not None:
            self._flash.join(timeout=1)
        if self._progress is not None:
            self._progress.join(timeout=1)
        if self.active:
            sys.stdout.write("\033[?1000l\033[?1006l\033[r\033[H\033[2J\033[?25h")
            sys.stdout.write("Left FORGE.\n")
            sys.stdout.flush()
        mark_terminal_session(False)
        self.active = False

    def clear_chat(self) -> None:
        """Clear the session text the same way a normal terminal clear does."""
        self.left = []
        self.messages = []
        self.scroll = 0
        self.typed = ""
        self.cursor = 0
        self.menu_index = 0
        self._chat_dirty = True
        self._printed = 0
        replace_chat([], orchestrator_line(self.data))
        if self.active:
            sys.stdout.write("\033[r\033[H\033[2J\033[3J")
            sys.stdout.flush()
        self.draw()

    def add(self, text: str, role: str = "forge", keep_input: bool = False) -> None:
        if not keep_input:
            self.typed = ""
            self.cursor = 0
        for line in (text or "").splitlines() or [""]:
            if line:
                self.left.append(line)
                self.messages.append({"role": role, "text": line})
        self.data = self.load_sidebar(self.session)
        append_chat(text, role, orchestrator_line(self.data))
        self.scroll = 0
        self._chat_dirty = True
        self.draw()

    def prompt(self) -> str:
        self._prompting = True
        self.typed = ""
        self.cursor = 0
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
                    self._apply_key(_read_escape(fd))
                    self.draw()
                    continue
                if char in {"\n", "\r"}:
                    line = self._submit_line()
                    self.typed = ""
                    self.cursor = 0
                    self.menu_index = 0
                    self.draw()
                    return line
                if char == "\x03":
                    return "exit"
                if char in {"\x7f", "\b"}:
                    self.typed, self.cursor = delete_before(self.typed, self.cursor)
                    self.menu_index = 0
                elif char.isprintable():
                    self.typed, self.cursor = insert_at(self.typed, self.cursor, char)
                    self.scroll = 0
                    self.menu_index = 0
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
        layout = _layout_width(columns)
        box = self._input_box(layout)
        box_top = rows - len(box) + 1
        menu = slash_menu(self.typed) if self._prompting else []
        menu_start = box_top - len(menu)
        progress = progress_panel(self.progress_active, layout)
        progress_top = menu_start - len(progress)
        chat_bottom = chat_floor(rows, len(box), len(menu), len(progress))
        chat = render_chat(self.messages, layout)
        visible, self.scroll = chat_window(chat, chat_bottom, self.scroll)
        if self.scroll and visible:
            visible = [f"{DIM}↑ earlier messages{RESET}"] + visible[1:]
        for index in range(chat_bottom):
            left = visible[index] if index < len(visible) else ""
            sys.stdout.write(_left_cell(index + 1, left, columns))
        self._printed = len(chat)
        self._chat_dirty = False
        self._drawn_size = (columns, rows)
        for row in range(chat_bottom + 1, progress_top):
            sys.stdout.write(_left_cell(row, "", columns))
        for index, line in enumerate(progress):
            sys.stdout.write(_left_cell(progress_top + index, line, columns))
        for index, item in enumerate(menu):
            color = WHITE if index == self.menu_index and item.startswith("/") else CYAN
            prefix = "› " if index == self.menu_index and item.startswith("/") else "  "
            sys.stdout.write(_left_cell(menu_start + index, f"{color}{prefix}{item}{RESET}", columns))
        for offset, line in enumerate(box):
            sys.stdout.write(_left_cell(box_top + offset, line, columns))
        sys.stdout.flush()

    def _draw_prompt(self) -> None:
        with self._lock:
            self._write_prompt()

    def _write_prompt(self) -> None:
        columns, rows = _size()
        layout = _layout_width(columns)
        box = self._input_box(layout)
        box_top = rows - len(box) + 1
        wrap = wrap_input(self.typed, max(8, layout - 4))
        line_index, column = input_cursor(self.typed, self.cursor, max(8, layout - 4))
        cursor_row = box_top + 1 + line_index
        cursor_col = 3 + column
        out = []
        for offset, line in enumerate(box):
            out.append(_left_cell(box_top + offset, line, columns))
        out.append(f"\033[{cursor_row};{cursor_col}H\033[?25h")
        sys.stdout.write("".join(out))
        sys.stdout.flush()

    def note_progress_cursor(self, latest_id: int) -> None:
        if latest_id > self.progress_after:
            self.progress_after = latest_id

    def _progress_loop(self) -> None:
        from ondemand.ide_cli import post_progress

        first = post_progress(-1)
        if first:
            self.note_progress_cursor(int(first.get("latest_id") or 0))
            self._progress_ready = True
        while not self._stop.wait(1):
            if not self._progress_ready:
                first = post_progress(-1)
                if not first:
                    continue
                self.note_progress_cursor(int(first.get("latest_id") or 0))
                self._progress_ready = True
                continue
            data = post_progress(self.progress_after)
            if not data:
                continue
            active = data.get("active") or []
            line = short_progress(active) or format_status(str(data.get("line") or ""))
            changed = line != self.progress_line or active != self.progress_active
            self.progress_active = active
            self.progress_line = line
            if not self.working:
                for message in data.get("messages") or []:
                    text = plain_chat(message.get("text") or "")
                    message_id = int(message.get("id") or 0)
                    if text and not status_only(text):
                        self.add(text, "forge", keep_input=True)
                    if message_id > self.progress_after:
                        self.progress_after = message_id
            latest = int(data.get("latest_id") or 0)
            if not self.working and not data.get("messages") and latest > self.progress_after:
                self.progress_after = latest
            if changed:
                self.draw()

    def _flash_loop(self) -> None:
        while not self._stop.wait(0.4):
            resized = _size() != self._drawn_size
            self.data = self.load_sidebar(self.session)
            shared = load_chat().get("messages") or []
            with self._lock:
                if shared and shared != self.messages:
                    self.messages = shared
                    self.left = [row.get("text") or "" for row in shared]
                    self._chat_dirty = True
                    resized = True
                if resized:
                    self._draw_unlocked()
                    if self._prompting:
                        self._write_prompt()
                elif self._prompting:
                    status = "Working…" if self.working else (self.progress_line or format_status(orchestrator_line(self.data)))
                    if status != self._drawn_status:
                        self._write_prompt()
                        self._drawn_status = status

    def _prompt_row(self, rows: int) -> int:
        columns, _rows = _size()
        box = self._input_box(_layout_width(columns))
        return rows - len(box) + 2

    def _input_box(self, left_width: int) -> list[str]:
        inner = max(8, left_width - 4)
        wrap = wrap_input(self.typed, inner)
        border = "─" * max(0, left_width - 2)
        lines = [f"{DIM}╭{border}╮{RESET}"]
        for line in wrap:
            lines.append(f"{DIM}│{RESET} {_pad_plain(line, inner)} {DIM}│{RESET}")
        status = "Working…" if self.working else (self.progress_line or format_status(orchestrator_line(self.data)))
        self._drawn_status = status
        lines.append(f"{DIM}│{RESET} {_pad_plain(_status_color(status) + status + RESET, inner)} {DIM}│{RESET}")
        lines.append(f"{DIM}╰{border}╯{RESET}")
        lines.append(f"{DIM}{_short_cwd()}{RESET}")
        return lines

    def _submit_line(self) -> str:
        typed = self.typed.strip()
        commands = menu_commands(self.typed)
        if typed.startswith("/") and commands and typed not in commands:
            return commands[min(self.menu_index, len(commands) - 1)]
        return typed

    def _current(self) -> bool:
        return any(row.get("current") for row in self.data.get("sdlc") or [])

    def _apply_key(self, seq: str) -> None:
        commands = menu_commands(self.typed) if self._prompting else []
        if commands and seq in {"[A", "OA"}:
            self.menu_index = (self.menu_index - 1) % len(commands)
            return
        if commands and seq in {"[B", "OB"}:
            self.menu_index = (self.menu_index + 1) % len(commands)
            return
        moved = move_cursor(self.typed, self.cursor, seq)
        if moved is not None:
            self.cursor = moved
            return
        if seq == "[3~":
            self.typed, self.cursor = delete_at(self.typed, self.cursor)
            return
        self._apply_scroll(seq)

    def _apply_scroll(self, seq: str) -> None:
        delta = scroll_delta(seq)
        if delta:
            self.scroll = max(0, self.scroll + delta)
            self._chat_dirty = True

    def follow(self, work):
        """Keep scroll and Ctrl+C available while a command is running."""
        self.working = True
        self.scroll = 0
        self.draw()
        result = {}

        def run():
            try:
                result["value"] = work()
            except Exception as exc:
                result["error"] = exc

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        fd = sys.stdin.fileno()
        try:
            old = termios.tcgetattr(fd)
        except termios.error:
            thread.join()
            self.working = False
            if "error" in result:
                raise result["error"]
            return result.get("value")
        try:
            tty.setcbreak(fd)
            while thread.is_alive():
                ready, _, _ = select.select([fd], [], [], 0.1)
                if not ready:
                    continue
                char = _read_char(fd)
                if char == "\x03":
                    self.working = False
                    return None
                if char == "\x1b":
                    self._apply_scroll(_read_escape(fd))
                    self.draw()
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
            self.working = False
        thread.join()
        if "error" in result:
            raise result["error"]
        return result.get("value")


def _read_char(fd: int) -> str:
    data = os.read(fd, 1)
    return data.decode("utf-8", "replace") if data else ""


def _read_escape(fd: int) -> str:
    """Read arrow keys, scroll, and other terminal escape sequences."""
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


def menu_commands(typed: str) -> list[str]:
    """Slash commands currently shown for the typed prefix."""
    return [row.split()[0] for row in slash_menu(typed) if row.startswith("/")]


def chat_floor(rows: int, box_lines: int, menu_lines: int = 0, progress_lines: int = 0) -> int:
    """Last chat row, leaving a gap above the progress panel and the input box."""
    box_top = rows - box_lines + 1
    menu_start = box_top - menu_lines
    progress_top = menu_start - progress_lines
    return max(1, progress_top - 1 - CHAT_GAP)


def status_only(text: str) -> bool:
    """A bare request status belongs on the status line, not in the chat."""
    value = " ".join(str(text or "").split())
    if re.fullmatch(r"QH-\d+ — (Queued|Running|Passed|Failed|Partially Passed|Cancelled|Cancelling…|Skipped)", value):
        return True
    if re.match(r"QH-\d+ · (running|queued|failed|passed|Running|Queued|Failed|Passed)\b", value):
        return True
    return bool(re.match(r"QH-\d+ is (running|queued)\b", value, re.IGNORECASE))


def _status_color(status: str) -> str:
    return flow_color(status)


def format_status(line: str) -> str:
    """Keep the task id, status, and counts readable on one status line."""
    value = " ".join(str(line or "").split())
    if not value:
        return ""
    value = value.replace(" — ", " · ").replace("running", "Running").replace("failed", "Failed")
    value = value.replace("queued", "Queued").replace("passed", "Passed")
    return value


def scroll_delta(seq: str) -> int:
    """Positive values move up through earlier chat lines."""
    if seq.startswith("[<64"):
        return 3
    if seq.startswith("[<65"):
        return -3
    if seq in {"[A", "OA"}:
        return 1
    if seq in {"[B", "OB"}:
        return -1
    if seq in {"[5~", "[5;5~"}:
        return 8
    if seq in {"[6~", "[6;5~"}:
        return -8
    return 0


def chat_window(lines: list[str], room: int, scroll: int) -> tuple[list[str], int]:
    room = max(0, room)
    if room == 0 or not lines:
        return [], 0
    max_scroll = max(0, len(lines) - room)
    scroll = min(max(0, scroll), max_scroll)
    end = len(lines) - scroll
    start = max(0, end - room)
    return lines[start:end], scroll


def _size() -> tuple[int, int]:
    try:
        size = os.get_terminal_size(sys.stdout.fileno())
        columns, rows = size.columns, size.lines
    except OSError:
        fallback = shutil.get_terminal_size((100, 24))
        columns, rows = fallback.columns, fallback.lines
    return max(40, columns), max(12, rows)


def _layout_width(columns: int) -> int:
    # The last column stays empty so a full line cannot wrap.
    return max(8, columns - 1)


def review_with_specification(text: str, earlier: list[str]) -> str:
    """A review prompt names the specification that is waiting."""
    value = str(text or "").strip()
    if value != "Review this step":
        return text
    for item in reversed(earlier):
        found = re.search(r"https?://[^\s)|]+/prd/QH-\d+", str(item or ""))
        if found:
            return f"Review this step. Specification: {found.group(0)}"
    return text


def render_chat(messages: list[dict], width: int) -> list[str]:
    """Draw user messages on the right and FORGE replies on the left."""
    lines: list[str] = []
    previous = ""
    seen_user = False
    earlier: list[str] = []
    for message in messages:
        role = message.get("role") or "forge"
        raw = str(message.get("text") or "")
        text = plain_chat(review_with_specification(raw, earlier))
        earlier.append(raw)
        earlier.append(plain_chat(raw))
        if not text or status_only(text):
            continue
        if role == "user":
            seen_user = True
            if previous != "user" and lines:
                lines.append("")
            lines.extend(_user_block(text, width))
        else:
            if seen_user and previous != "forge":
                if lines:
                    lines.append("")
                lines.append(f"{ORANGE}⚒{RESET} {WHITE}FORGE{RESET}")
            kind = banner_kind(text)
            if kind:
                lines.extend(_banner_lines(text, width, kind))
            else:
                lines.extend(_forge_lines(text, width))
        previous = role
    return lines


def _user_block(text: str, width: int) -> list[str]:
    room = max(8, min(52, width - 6))
    parts = _wrap_plain(text, room)
    inner = max(len(part) for part in parts)
    box = inner + 4
    pad = max(0, width - box)
    rows = [" " * pad + f"{CYAN}╭{'─' * (inner + 2)}╮{RESET}"]
    for part in parts:
        rows.append(" " * pad + f"{CYAN}│ {part}{' ' * (inner - len(part))} │{RESET}")
    rows.append(" " * pad + f"{CYAN}╰{'─' * (inner + 2)}╯{RESET}")
    return rows


def _forge_lines(text: str, width: int) -> list[str]:
    color = _forge_color(text)
    return [f"  {color}{part}{RESET}" for part in _wrap_plain(text, max(8, width - 2))]


def _forge_color(text: str) -> str:
    return flow_color(text)


def banner_kind(text: str) -> str:
    """Start and finish lines stay large enough to notice."""
    value = " ".join(str(text or "").split())
    if value.startswith("Tests started for QH-"):
        return "start"
    if re.match(r"QH-\d+ finished\b", value) or re.match(r"QH-\d+ was cancelled\b", value):
        return "finish"
    return ""


def _banner_lines(text: str, width: int, kind: str) -> list[str]:
    """A terminal cannot change font size, so the banner uses bold, bars, and space."""
    color = ORANGE if kind == "start" else flow_color(text)
    inner = max(24, width - 4)
    bar = "━" * inner
    rows = ["", f"  {color}{BOLD}{bar}{RESET}"]
    for part in _wrap_plain(text, max(8, inner - 2)):
        rows.append(f"  {color}{BOLD}{part}{RESET}")
    rows.append(f"  {color}{BOLD}{bar}{RESET}")
    rows.append("")
    return rows


def progress_percent(counts: dict | None) -> int | None:
    """Percent of stored checks done. Missing totals stay blank."""
    counts = counts or {}
    total = counts.get("total")
    done = counts.get("done")
    if not isinstance(total, int) or total <= 0 or not isinstance(done, int):
        return None
    return max(0, min(100, round(100 * done / total)))


def progress_bar(percent: int, width: int = 16) -> str:
    filled = max(0, min(width, round(width * percent / 100)))
    return "█" * filled + "░" * (width - filled)


def short_progress(active: list[dict]) -> str:
    parts = []
    for row in active or []:
        public_id = row.get("public_id") or "Request"
        status = str(row.get("status") or "running")
        percent = progress_percent(row.get("counts"))
        bit = f"{public_id} is {status}"
        if percent is not None:
            bit += f" · {percent}%"
        parts.append(bit)
    return " · ".join(parts)


def progress_panel(active: list[dict], width: int) -> list[str]:
    """Live bars above the input box, using stored counts only."""
    lines: list[str] = []
    room = max(24, width - 2)
    for row in active or []:
        public_id = row.get("public_id") or "Request"
        status = str(row.get("status") or "running")
        counts = row.get("counts") or {}
        percent = progress_percent(counts)
        color = flow_color(f"{public_id} is {status}")
        if percent is None:
            headline = f"{public_id} is {status}. Waiting for the first check."
        else:
            done = counts.get("done")
            total = counts.get("total")
            headline = (
                f"{public_id} is {status}  [{progress_bar(percent)}]  {percent}%"
                f"  ·  {done} of {total} checks"
            )
        lines.append(f"{color}{_clip_plain(headline, room)}{RESET}")
        step = str(counts.get("step") or "").strip()
        if step:
            lines.append(f"{DIM}{_clip_plain('Now: ' + step, room)}{RESET}")
        if counts.get("passed") is not None and counts.get("failed") is not None:
            detail = (
                f"{counts.get('passed')} passed, {counts.get('failed')} failed, "
                f"{counts.get('skipped') or 0} skipped"
            )
            lines.append(f"{DIM}{_clip_plain(detail, room)}{RESET}")
    return lines


def flow_color(text: str) -> str:
    """Green for success, red for failed, orange for working or skip, blue for other status."""
    lowered = " ".join(str(text or "").lower().split())
    if _working_status(lowered):
        return ORANGE
    if _failed_status(lowered):
        return RED
    if _skipped_status(lowered):
        return ORANGE
    if re.search(r"\b(passed|ready|success|succeeded)\b", lowered):
        return GREEN
    return BLUE


def _working_status(lowered: str) -> bool:
    if re.search(r"\b(running|queued|started|working)\b", lowered):
        return True
    return "in auto mode" in lowered or "auto mode is on" in lowered


def _failed_status(lowered: str) -> bool:
    if re.search(r"[1-9]\d* failed", lowered):
        return True
    return bool(
        re.search(r"(— failed|finished: failed|checks failed|failed run)", lowered)
        or re.search(r"(?<!\d )failed[.!]?$", lowered)
        or "incorrect" in lowered
    )


def _skipped_status(lowered: str) -> bool:
    if re.search(r"[1-9]\d* skipped", lowered):
        return True
    if re.search(r"\b0 skipped\b", lowered):
        return False
    return bool(re.search(r"(^|\s)skipped(\s|$)", lowered))


def _wrap_plain(text: str, width: int) -> list[str]:
    width = max(1, width)
    words = (text or "").split()
    if not words:
        return [""]
    rows = []
    current = ""
    for word in words:
        if len(word) > width:
            if current:
                rows.append(current)
                current = ""
            while word:
                rows.append(word[:width])
                word = word[width:]
            continue
        trial = word if not current else f"{current} {word}"
        if len(trial) <= width:
            current = trial
        else:
            rows.append(current)
            current = word
    if current:
        rows.append(current)
    return rows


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


def insert_at(typed: str, cursor: int, char: str) -> tuple[str, int]:
    cursor = max(0, min(cursor, len(typed)))
    return typed[:cursor] + char + typed[cursor:], cursor + len(char)


def delete_before(typed: str, cursor: int) -> tuple[str, int]:
    cursor = max(0, min(cursor, len(typed)))
    if cursor == 0:
        return typed, 0
    return typed[: cursor - 1] + typed[cursor:], cursor - 1


def delete_at(typed: str, cursor: int) -> tuple[str, int]:
    cursor = max(0, min(cursor, len(typed)))
    if cursor >= len(typed):
        return typed, cursor
    return typed[:cursor] + typed[cursor + 1 :], cursor


def move_cursor(typed: str, cursor: int, seq: str) -> int | None:
    """Left, right, home, and end move the input cursor. Other keys return None."""
    cursor = max(0, min(cursor, len(typed)))
    if seq in {"[D", "OD"}:
        return max(0, cursor - 1)
    if seq in {"[C", "OC"}:
        return min(len(typed), cursor + 1)
    if seq in {"[H", "OH", "[1~", "[7~"}:
        return 0
    if seq in {"[F", "OF", "[4~", "[8~"}:
        return len(typed)
    return None


def input_cursor(typed: str, cursor: int, width: int) -> tuple[int, int]:
    """Return the wrapped input row and the column after the prompt."""
    width = max(8, width)
    first_room = max(1, width - _visible_len(PROMPT))
    cursor = max(0, min(cursor, len(typed or "")))
    if cursor <= first_room:
        return 0, _visible_len(PROMPT) + cursor
    rest = cursor - first_room
    row = 1 + (rest - 1) // width
    column = rest % width or width
    return row, column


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
    # Leave the last column empty so a full line cannot wrap onto the next row.
    clipped = _clip_plain(text, max(1, width - 1))
    return f"\033[{row};1H\033[2K{clipped}"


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
