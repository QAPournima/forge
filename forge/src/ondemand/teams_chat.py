"""Microsoft Teams chat adapter. The rest of QualityHub talks to it like Slack.

Inbound messages arrive at POST /chat/teams. Outbound messages go to the
incoming webhook. Block Kit is not sent; Teams receives the text of the message.
"""

import json
import time
from urllib.request import Request, urlopen


class TeamsChat:
    def __init__(self, webhook: str):
        self.webhook = webhook

    def post_message(self, channel: str, text: str, blocks, thread_ts: str | None = None) -> str:
        self._send(text)
        return f"{time.time():.6f}"

    def post_ephemeral(self, channel: str, user: str, text: str, blocks, thread_ts: str | None = None) -> None:
        self._send(f"{text} (for {user})")

    def update_message(self, channel: str, ts: str, text: str, blocks) -> None:
        self._send(text)

    def reply(self, channel: str, thread_ts: str, text: str) -> str:
        self._send(text)
        return f"{time.time():.6f}"

    def history(self, channel: str, oldest: str) -> list[dict]:
        return []

    def thread_replies(self, channel: str, thread_ts: str, oldest: str) -> list[dict]:
        return []

    def add_reaction(self, channel: str, ts: str, name: str) -> None:
        return None

    def user_name(self, user_id: str) -> str:
        return user_id

    def permalink(self, channel: str, ts: str) -> str:
        return ""

    def respond(self, response_url: str, text: str, replace: bool = False) -> None:
        self._send(text)

    def _send(self, text: str) -> None:
        if not self.webhook:
            return
        body = json.dumps({"text": text}).encode()
        request = Request(self.webhook, data=body, headers={"Content-Type": "application/json"})
        urlopen(request, timeout=15).read()
