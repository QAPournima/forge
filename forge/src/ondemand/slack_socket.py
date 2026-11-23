"""Slack Socket Mode. Button clicks arrive here, so Run does not need a public web address."""

import json
import logging
import threading
from urllib.request import Request, urlopen

import websocket

log = logging.getLogger("ondemand")


def _connect_url(token: str) -> str:
    request = Request(
        "https://slack.com/api/apps.connections.open",
        data=b"{}",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
    )
    with urlopen(request, timeout=20) as response:
        body = json.loads(response.read().decode())
    if not body.get("ok") or not body.get("url"):
        raise RuntimeError(body.get("error") or "Slack did not open a socket")
    return body["url"]


def listen(token: str, on_interactive, stop: threading.Event) -> None:
    """Reads button clicks until `stop` is set. Reconnects after a drop."""
    while not stop.is_set():
        socket = None
        try:
            socket = websocket.create_connection(_connect_url(token), timeout=30)
            socket.settimeout(20)
            while not stop.is_set():
                try:
                    raw = socket.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                if not raw:
                    break
                message = json.loads(raw)
                envelope = message.get("envelope_id")
                if envelope:
                    socket.send(json.dumps({"envelope_id": envelope}))
                if message.get("type") == "interactive":
                    on_interactive(message.get("payload") or {})
                elif message.get("type") == "disconnect":
                    break
        except Exception:
            log.exception("slack socket disconnected")
            if stop.wait(5):
                return
        finally:
            if socket is not None:
                try:
                    socket.close()
                except Exception:
                    pass
