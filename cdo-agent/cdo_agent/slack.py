"""Small Slack Web API client (bot token): review messages, thread replies, user and group lookups."""

from __future__ import annotations

import requests

API = "https://slack.com/api"


class SlackError(Exception):
    pass


class SlackClient:
    def __init__(self, token: str, session=None):
        self.session = session or requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {token}"})

    def _call(self, method: str, http: str = "GET", **params) -> dict:
        if http == "GET":
            r = self.session.request("GET", f"{API}/{method}", params=params, timeout=30)
        else:
            r = self.session.request("POST", f"{API}/{method}", json=params, timeout=30)
        r.raise_for_status()
        data = r.json()
        if not data.get("ok"):
            raise SlackError(f"{method}: {data.get('error')}")
        return data

    def lookup_user_id(self, email: str) -> str:
        return self._call("users.lookupByEmail", email=email)["user"]["id"]

    def usergroup_members(self, group_id: str) -> list[str]:
        return list(self._call("usergroups.users.list", usergroup=group_id).get("users", []))

    def post_dm(self, channel: str, text: str, thread_ts: str | None = None) -> tuple[str, str]:
        params = {"channel": channel, "text": text, "unfurl_links": False}
        if thread_ts:
            params["thread_ts"] = thread_ts
        data = self._call("chat.postMessage", "POST", **params)
        return data["channel"], data["ts"]

    def permalink(self, channel: str, ts: str) -> str:
        return self._call("chat.getPermalink", channel=channel, message_ts=ts).get("permalink", "")

    def replies(self, channel: str, ts: str) -> list[dict]:
        return self._call("conversations.replies", channel=channel, ts=ts, limit=200).get("messages", [])

    def history(self, channel: str, oldest: str, cursor: str | None = None, limit: int = 200, with_next: bool = False):
        """Top-level messages in a channel newer than oldest (needs channels:history / groups:history).
        Returns the messages; with with_next=True returns (messages, next_cursor or None) for paging."""
        params = {"channel": channel, "oldest": oldest, "limit": limit}
        if cursor:
            params["cursor"] = cursor
        data = self._call("conversations.history", **params)
        messages = data.get("messages", [])
        if not with_next:
            return messages
        return messages, ((data.get("response_metadata") or {}).get("next_cursor") or None) if data.get("has_more") else None

    def channel_name(self, channel: str) -> str:
        """The channel's name (conversations.info; needs channels:read / groups:read and the bot in the channel)."""
        return self._call("conversations.info", channel=channel).get("channel", {}).get("name", "")
