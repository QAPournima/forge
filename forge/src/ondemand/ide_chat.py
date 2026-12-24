"""Local chat for the IDE command line. Messages stay on this machine."""

from __future__ import annotations

import time
from datetime import datetime, timezone

IDE_CHANNEL = "IDE"


class IdeChat:
    def __init__(self, store):
        self.store = store

    def post_message(self, channel: str, text: str, blocks, thread_ts: str | None = None) -> str:
        return self._save(channel, text, thread_ts)

    def post_ephemeral(self, channel: str, user: str, text: str, blocks, thread_ts: str | None = None) -> None:
        self._save(channel, text, thread_ts, user)

    def update_message(self, channel: str, ts: str, text: str, blocks) -> None:
        self._save(channel, text, ts)

    def reply(self, channel: str, thread_ts: str, text: str) -> str:
        return self._save(channel, text, thread_ts)

    def history(self, channel: str, oldest: str) -> list[dict]:
        return [
            row for row in self.messages(channel)
            if float(row["ts"]) > float(oldest or 0) and not row.get("thread_ts")
        ]

    def thread_replies(self, channel: str, thread_ts: str, oldest: str) -> list[dict]:
        return [
            row for row in self.messages(channel, thread_ts)
            if float(row["ts"]) > float(oldest or 0)
        ]

    def add_reaction(self, channel: str, ts: str, name: str) -> None:
        return None

    def user_name(self, user_id: str) -> str:
        return user_id

    def permalink(self, channel: str, ts: str) -> str:
        return ""

    def respond(self, response_url: str, text: str, replace: bool = False) -> None:
        self._save(IDE_CHANNEL, text)

    def messages(self, channel: str = IDE_CHANNEL, thread_ts: str = "") -> list[dict]:
        with self.store._lock:
            if thread_ts:
                rows = self.store.conn.execute(
                    """SELECT ts, thread_ts, user_id, text FROM ide_messages
                       WHERE channel = ? AND (thread_ts = ? OR ts = ?)
                       ORDER BY id""",
                    (channel, thread_ts, thread_ts),
                ).fetchall()
            else:
                rows = self.store.conn.execute(
                    """SELECT ts, thread_ts, user_id, text FROM ide_messages
                       WHERE channel = ? ORDER BY id""",
                    (channel,),
                ).fetchall()
        return [
            {
                "ts": row["ts"],
                "thread_ts": row["thread_ts"] or "",
                "user": row["user_id"] or "forge",
                "text": row["text"],
            }
            for row in rows
        ]

    def _save(self, channel: str, text: str, thread_ts: str | None = None, user: str = "forge") -> str:
        ts = f"{time.time():.6f}"
        with self.store._lock:
            self.store.conn.execute(
                """INSERT INTO ide_messages (channel, ts, thread_ts, user_id, text, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (channel, ts, thread_ts, user, text, datetime.now(timezone.utc).isoformat()),
            )
            self.store.conn.commit()
        return ts
