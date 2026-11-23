"""The shop checks, driven in Chrome on the phone plugged into this laptop.

Android Chrome accepts a page DevTools socket. Playwright's browser socket
never finishes its handshake on this phone, so this speaks DevTools directly.
"""

import base64
import json
import os
import socket
import struct
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse


class PhonePage:
    def __init__(self, ws_url: str):
        self._cdp = _CDP(ws_url)
        self._cdp.call("Page.enable")
        self._cdp.call("Runtime.enable")
        self.default_timeout = 45000

    def set_default_timeout(self, timeout: float) -> None:
        self.default_timeout = timeout

    def close(self) -> None:
        self._cdp.close()

    @property
    def url(self) -> str:
        return self._eval("location.href") or ""

    def goto(self, url: str, wait_until: str = "domcontentloaded", timeout: float = 45000) -> None:
        self._cdp.call("Page.navigate", {"url": url}, timeout=timeout / 1000)
        self._wait_ready(timeout)

    def wait_for_load_state(self, state: str = "load", timeout: float | None = None) -> None:
        self._wait_ready(timeout or self.default_timeout)

    def wait_for_timeout(self, ms: float) -> None:
        time.sleep(ms / 1000)

    def locator(self, selector: str) -> "PhoneLocator":
        return PhoneLocator(self, selector)

    def get_by_role(self, role: str, name: str = "") -> "PhoneLocator":
        return PhoneLocator(self, f"role={role}|{name}")

    def get_by_text(self, text: str) -> "PhoneLocator":
        return PhoneLocator(self, f"text={text}")

    def screenshot(self, path: str) -> None:
        shot = self._cdp.call("Page.captureScreenshot", {"format": "png"})
        Path(path).write_bytes(base64.b64decode(shot["data"]))

    @contextmanager
    def expect_navigation(self, timeout: float = 45000, wait_until: str = "commit"):
        before = self.url
        yield
        deadline = time.monotonic() + timeout / 1000
        while time.monotonic() < deadline:
            if self.url and self.url != before:
                return
            time.sleep(0.25)
        raise TimeoutError(f"The page stayed on {before}")

    def _wait_ready(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout / 1000
        while time.monotonic() < deadline:
            if self._eval("document.readyState") in ("interactive", "complete"):
                return
            time.sleep(0.25)
        raise TimeoutError("The page did not load")

    def _eval(self, expression: str):
        result = self._cdp.call("Runtime.evaluate", {
            "expression": expression, "returnByValue": True, "awaitPromise": True,
        })
        details = result.get("exceptionDetails")
        if details:
            raise RuntimeError(details.get("text") or "script failed")
        return result.get("result", {}).get("value")

    def _run(self, body: str):
        return self._eval("(() => {\n" + _HELPERS + "\n" + body + "\n})()")

    def _nodes(self, selector: str) -> int:
        return int(self._run(f"return nodes({json.dumps(selector)}).length;") or 0)

    def _visible(self, selector: str, index: int) -> bool:
        return bool(self._run(
            f"const el = nodes({json.dumps(selector)})[{index}]; return !!(el && visible(el));"
        ))

    def _click(self, selector: str, index: int) -> None:
        clicked = self._run(
            f"const el = nodes({json.dumps(selector)})[{index}]; if (!el) return false; el.click(); return true;"
        )
        if not clicked:
            raise AssertionError(f"Nothing to click for {selector}")

    def _fill(self, selector: str, text: str, index: int) -> None:
        filled = self._run(f"return fill({json.dumps(selector)}, {index}, {json.dumps(text)});")
        if not filled:
            raise AssertionError(f"Nothing to fill for {selector}")

    def _text(self, selector: str, index: int) -> str:
        return self._run(
            f"const el = nodes({json.dumps(selector)})[{index}]; return el ? (el.innerText || '') : '';"
        ) or ""

    def _eval_el(self, selector: str, source: str, index: int):
        return self._run(
            f"const el = nodes({json.dumps(selector)})[{index}]; const fn = ({source}); return fn(el);"
        )


class PhoneLocator:
    def __init__(self, page: PhonePage, selector: str, index: int | None = None):
        self.page = page
        self.selector = selector
        self.index = index

    @property
    def first(self) -> "PhoneLocator":
        return PhoneLocator(self.page, self.selector, 0)

    def count(self) -> int:
        return self.page._nodes(self.selector)

    def is_visible(self) -> bool:
        if not self.count():
            return False
        return self.page._visible(self.selector, 0 if self.index is None else self.index)

    def click(self) -> None:
        self.page._click(self.selector, 0 if self.index is None else self.index)

    def fill(self, text: str) -> None:
        self.page._fill(self.selector, text, 0 if self.index is None else self.index)

    def inner_text(self, timeout: float | None = None) -> str:
        return self.page._text(self.selector, 0 if self.index is None else self.index)

    def evaluate(self, source: str):
        return self.page._eval_el(self.selector, source, 0 if self.index is None else self.index)


_HELPERS = r"""
  const visible = (el) => {
    if (!el) return false;
    const box = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return box.width > 0 && box.height > 0 && style.visibility !== "hidden" && style.display !== "none";
  };
  const nodes = (selector) => {
    if (selector.startsWith("role=")) {
      const name = selector.slice(5).split("|").slice(1).join("|");
      const wanted = name.toLowerCase();
      return [...document.querySelectorAll("button, input, a, [role='button']")].filter((el) => {
        const label = (el.innerText || el.value || el.getAttribute("aria-label") || "").replace(/\s+/g, " ").trim().toLowerCase();
        return wanted && label.includes(wanted);
      });
    }
    if (selector.startsWith("text=")) {
      const wanted = selector.slice(5).toLowerCase();
      return [...document.querySelectorAll("body *")].filter((el) => {
        const text = (el.innerText || "").replace(/\s+/g, " ").trim().toLowerCase();
        return text.includes(wanted) && [...el.children].every((child) => !((child.innerText || "").toLowerCase().includes(wanted)));
      });
    }
    let query = selector;
    let onlyVisible = false;
    if (selector.includes(">>")) {
      const parts = selector.split(">>").map((part) => part.trim());
      query = parts[0];
      onlyVisible = parts.slice(1).join(" ").includes("visible=true");
    }
    const found = [...document.querySelectorAll(query)];
    return onlyVisible ? found.filter(visible) : found;
  };
  const fill = (selector, index, text) => {
    const el = nodes(selector)[index];
    if (!el) return false;
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
    setter.call(el, text);
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  };
"""


class _CDP:
    def __init__(self, ws_url: str):
        parsed = urlparse(ws_url)
        self._sock = socket.create_connection((parsed.hostname, parsed.port or 80), timeout=20)
        key = base64.b64encode(os.urandom(16)).decode()
        path = parsed.path or "/"
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {parsed.hostname}:{parsed.port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(request.encode())
        handshake = b""
        while b"\r\n\r\n" not in handshake:
            handshake += self._sock.recv(4096)
        if b" 101 " not in handshake.split(b"\r\n", 1)[0]:
            raise ConnectionError(handshake.split(b"\r\n", 1)[0].decode(errors="replace"))
        self._seq = 0
        self._buf = b""

    def call(self, method: str, params: dict | None = None, timeout: float = 30):
        self._seq += 1
        ident = self._seq
        payload = json.dumps({"id": ident, "method": method, "params": params or {}}).encode()
        self._sock.sendall(_frame(payload))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            message = self._read_json(deadline)
            if message.get("id") == ident:
                if "error" in message:
                    raise RuntimeError(message["error"])
                return message.get("result", {})
        raise TimeoutError(method)

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass

    def _read_json(self, deadline: float) -> dict:
        self._sock.settimeout(max(0.1, deadline - time.monotonic()))
        text = _read_text(self._sock, self)
        return json.loads(text)


def _frame(payload: bytes) -> bytes:
    mask = os.urandom(4)
    length = len(payload)
    header = bytearray([0x81])
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    header.extend(mask)
    masked = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
    return bytes(header) + masked


def _read_text(sock: socket.socket, cdp: _CDP) -> str:
    chunks = []
    while True:
        first, second = _recv(sock, cdp, 2)
        opcode = first & 0x0F
        length = second & 0x7F
        if length == 126:
            length = struct.unpack("!H", bytes(_recv(sock, cdp, 2)))[0]
        elif length == 127:
            length = struct.unpack("!Q", bytes(_recv(sock, cdp, 8)))[0]
        data = bytes(_recv(sock, cdp, length)) if length else b""
        if opcode == 0x8:
            raise ConnectionError("Chrome closed the DevTools socket")
        if opcode == 0x9:
            sock.sendall(bytes([0x8A, 0x00]))
            continue
        if opcode in (0x1, 0x0):
            chunks.append(data)
        if first & 0x80:
            return b"".join(chunks).decode()


def _recv(sock: socket.socket, cdp: _CDP, count: int) -> bytearray:
    while len(cdp._buf) < count:
        piece = sock.recv(65536)
        if not piece:
            raise ConnectionError("Chrome closed the DevTools socket")
        cdp._buf += piece
    out = cdp._buf[:count]
    cdp._buf = cdp._buf[count:]
    return bytearray(out)


def connect_phone(endpoint: str = "http://127.0.0.1:9222") -> PhonePage:
    """Attach to the shop tab in the phone's Chrome. The adb forward must already be up."""
    with urllib.request.urlopen(endpoint + "/json/list", timeout=5) as response:
        tabs = json.loads(response.read().decode())
    pages = [tab for tab in tabs if tab.get("type") == "page" and tab.get("webSocketDebuggerUrl")]
    chosen = next((tab for tab in pages if "amazon.com" in (tab.get("url") or "")), None)
    chosen = chosen or next((tab for tab in pages if (tab.get("url") or "").startswith("about:")), None)
    chosen = chosen or (pages[0] if pages else None)
    if chosen is None:
        raise ConnectionError("Chrome on the phone has no open tab")
    return PhonePage(chosen["webSocketDebuggerUrl"])
