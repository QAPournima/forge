"""Slack Web API and request signature checks."""

import hashlib
import hmac
import json
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def verify_signature(body: bytes, timestamp: str, signature: str, secret: str) -> bool:
    if not secret or not timestamp or not signature:
        return False
    try:
        stamp = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - stamp) > 60 * 5:
        return False
    digest = hmac.new(secret.encode(), f"v0:{timestamp}:".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"v0={digest}", signature)


NO_PREVIEW = {"unfurl_links": False, "unfurl_media": False}


def _dummy_slack_token(token: str) -> bool:
    value = (token or "").strip().lower()
    return (not value) or value.startswith("dummy") or value in {"changeme", "xoxb-test", "xoxb-dummy"}


class SlackError(Exception):
    pass


class SlackClient:
    def __init__(self, token: str):
        self.token = token.strip()

    def post_message(self, channel: str, text: str, blocks, thread_ts: str | None = None) -> str:
        payload = {"channel": channel, "text": text, "blocks": blocks, **NO_PREVIEW}
        if thread_ts:
            payload["thread_ts"] = thread_ts
        return self._api("chat.postMessage", payload)["ts"]

    def post_ephemeral(self, channel: str, user: str, text: str, blocks, thread_ts: str | None = None) -> None:
        payload = {"channel": channel, "user": user, "text": text, "blocks": blocks}
        if thread_ts:
            payload["thread_ts"] = thread_ts
        self._api("chat.postEphemeral", payload)

    def update_message(self, channel: str, ts: str, text: str, blocks) -> None:
        self._api("chat.update", {"channel": channel, "ts": ts, "text": text, "blocks": blocks, **NO_PREVIEW})

    def reply(self, channel: str, thread_ts: str, text: str) -> str:
        data = self._api("chat.postMessage", {"channel": channel, "thread_ts": thread_ts, "text": text, **NO_PREVIEW})
        return data["ts"]

    def thread_replies(self, channel: str, thread_ts: str, oldest: str) -> list[dict]:
        """Replies in one thread newer than `oldest`, oldest first. The parent message is left out."""
        query = urlencode({"channel": channel, "ts": thread_ts, "oldest": oldest or "0", "limit": 50})
        messages = self._api(f"conversations.replies?{query}", None, method_http="GET").get("messages") or []
        return [m for m in messages if m.get("ts") not in (None, thread_ts) and float(m.get("ts", 0)) > float(oldest or 0)]

    def history(self, channel: str, oldest: str) -> list[dict]:
        """Messages newer than `oldest`, oldest first."""
        query = urlencode({"channel": channel, "oldest": oldest, "limit": 50})
        return list(reversed(self._api(f"conversations.history?{query}", None, method_http="GET")["messages"]))

    def member_channels(self) -> list[str]:
        """Channels this bot is in. Dummy tokens never call Slack."""
        if _dummy_slack_token(self.token):
            return []
        found = []
        cursor = ""
        while True:
            query = {"types": "public_channel,private_channel", "exclude_archived": "true", "limit": 200}
            if cursor:
                query["cursor"] = cursor
            data = self._api(f"users.conversations?{urlencode(query)}", None, method_http="GET")
            found.extend(item["id"] for item in data.get("channels") or [] if item.get("id"))
            cursor = str(((data.get("response_metadata") or {}).get("next_cursor") or "")).strip()
            if not cursor:
                return found

    def add_reaction(self, channel: str, ts: str, name: str) -> None:
        self._api("reactions.add", {"channel": channel, "timestamp": ts, "name": name})

    def user_name(self, user_id: str) -> str:
        profile = self._api(f"users.info?{urlencode({'user': user_id})}", None, method_http="GET")["user"]
        return profile["profile"].get("display_name") or profile.get("real_name") or user_id

    def user_label(self, user_id: str) -> str:
        """Name or email for dashboard display. Empty when Slack only returns the user id."""
        if _dummy_slack_token(self.token):
            return ""
        profile = self._api(f"users.info?{urlencode({'user': user_id})}", None, method_http="GET")["user"]
        info = profile.get("profile") or {}
        return (
            str(info.get("display_name") or "").strip()
            or str(profile.get("real_name") or "").strip()
            or str(info.get("email") or "").strip()
        )

    def permalink(self, channel: str, ts: str) -> str:
        query = urlencode({"channel": channel, "message_ts": ts})
        data = self._api(f"chat.getPermalink?{query}", None, method_http="GET")
        return data["permalink"]

    def respond(self, response_url: str, text: str, replace: bool = False) -> None:
        """Ephemeral answer to a button click. Slack ignores the HTTP body of block_actions."""
        request = Request(
            response_url,
            data=json.dumps({"response_type": "ephemeral", "replace_original": replace, "text": text}).encode(),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=20):
                pass
        except HTTPError as exc:
            raise SlackError(f"Slack response_url HTTP {exc.code}") from None

    def _api(self, method: str, payload, method_http: str | None = None) -> dict:
        if not self.token:
            raise SlackError("SLACK_BOT_TOKEN is not set")
        http_method = method_http or ("GET" if payload is None else "POST")
        data = None if payload is None else json.dumps(payload).encode()
        request = Request(
            f"https://slack.com/api/{method}",
            data=data,
            method=http_method,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=20) as response:
                body = json.loads(response.read().decode())
        except HTTPError as exc:
            raise SlackError(f"Slack HTTP {exc.code}") from None
        if not body.get("ok"):
            raise SlackError(f"Slack {method.split('?')[0]} failed: {body.get('error')}")
        return body
