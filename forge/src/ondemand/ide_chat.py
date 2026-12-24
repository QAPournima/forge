"""Local chat for the IDE command line. Messages stay on this machine."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone

IDE_CHANNEL = "IDE"
WORKSPACE_PREFIX = "WORKSPACE:"


def is_local_channel(channel: str) -> bool:
    text = str(channel or "")
    return text == IDE_CHANNEL or text.startswith(WORKSPACE_PREFIX)


class IdeChat:
    def __init__(self, store):
        self.store = store

    def post_message(self, channel: str, text: str, blocks, thread_ts: str | None = None) -> str:
        return self._save(channel, text, thread_ts, blocks=blocks)

    def post_ephemeral(self, channel: str, user: str, text: str, blocks, thread_ts: str | None = None) -> None:
        self._save(channel, text, thread_ts, user, blocks=blocks)

    def update_message(self, channel: str, ts: str, text: str, blocks) -> None:
        packed = json.dumps(blocks or [])
        with self.store._lock:
            updated = self.store.conn.execute(
                "UPDATE ide_messages SET text = ?, blocks = ? WHERE channel = ? AND ts = ?",
                (text, packed, channel, ts),
            ).rowcount
            self.store.conn.commit()
        if not updated:
            self._save(channel, text, ts, blocks=blocks)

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

    def latest_id(self) -> int:
        with self.store._lock:
            row = self.store.conn.execute("SELECT COALESCE(MAX(id), 0) AS n FROM ide_messages").fetchone()
        return int(row["n"] if row else 0)

    def new_replies(self, after_id: int, channel: str = IDE_CHANNEL) -> list[dict]:
        """FORGE replies saved after a command starts. Older thread text stays in the store."""
        with self.store._lock:
            rows = self.store.conn.execute(
                """SELECT id, ts, thread_ts, user_id, text, blocks FROM ide_messages
                   WHERE channel = ? AND id > ? AND user_id = 'forge'
                   ORDER BY id""",
                (channel, after_id),
            ).fetchall()
        return [_message(row) for row in rows]

    def messages(self, channel: str = IDE_CHANNEL, thread_ts: str = "") -> list[dict]:
        with self.store._lock:
            if thread_ts:
                rows = self.store.conn.execute(
                    """SELECT id, ts, thread_ts, user_id, text, blocks FROM ide_messages
                       WHERE channel = ? AND (thread_ts = ? OR ts = ?)
                       ORDER BY id""",
                    (channel, thread_ts, thread_ts),
                ).fetchall()
            else:
                rows = self.store.conn.execute(
                    """SELECT id, ts, thread_ts, user_id, text, blocks FROM ide_messages
                       WHERE channel = ? ORDER BY id""",
                    (channel,),
                ).fetchall()
        return [_message(row) for row in rows]

    def _save(self, channel: str, text: str, thread_ts: str | None = None, user: str = "forge",
              blocks=None) -> str:
        ts = f"{time.time():.6f}"
        packed = json.dumps(blocks or [])
        with self.store._lock:
            self.store.conn.execute(
                """INSERT INTO ide_messages (channel, ts, thread_ts, user_id, text, blocks, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (channel, ts, thread_ts, user, text, packed, datetime.now(timezone.utc).isoformat()),
            )
            self.store.conn.commit()
        return ts


def _message(row) -> dict:
    raw = row["blocks"] if "blocks" in row.keys() else ""
    try:
        blocks = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        blocks = []
    return {
        "id": row["id"],
        "ts": row["ts"],
        "thread_ts": row["thread_ts"] or "",
        "user": row["user_id"] or "forge",
        "text": row["text"],
        "blocks": blocks if isinstance(blocks, list) else [],
    }
