"""Download a ticket's attachments before the investigation, so screenshots are not missed.

Plain Python, no Claude call. The Jira MCP shows inline images only as blob: placeholders,
so the investigation gets the files on disk instead and is told to look at every image.
"""

from __future__ import annotations

import re
from pathlib import Path

import requests

MAX_BYTES = 25 * 1024 * 1024  # non-image files this large (videos, archives) are listed, not downloaded


def _safe_name(attachment_id: str, filename: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename).name).strip("._") or "file"
    return f"{attachment_id}-{base}"


def fetch_attachments(jira, issue: dict, dest_dir: Path, max_bytes: int = MAX_BYTES) -> list[dict]:
    """One row per attachment, oldest first: id, created, author, filename, path, status.

    A failed download is recorded, never raised: the investigation still runs without it.
    Files already on disk (a rework run) are not fetched again.
    """
    items = sorted((issue.get("fields") or {}).get("attachment") or [], key=lambda a: a.get("created", ""))
    rows = []
    for a in items:
        att_id = str(a.get("id"))
        path = Path(dest_dir) / _safe_name(att_id, a.get("filename", ""))
        row = {"id": att_id, "created": str(a.get("created", ""))[:16],
               "author": (a.get("author") or {}).get("displayName", ""),
               "filename": a.get("filename", ""), "path": str(path)}
        if int(a.get("size") or 0) > max_bytes and not str(a.get("mimeType", "")).startswith("image/"):
            row["status"] = "skipped (too large)"
        elif path.is_file() and path.stat().st_size > 0:
            row["status"] = "saved"
        else:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                jira.download_attachment(att_id, path)
                row["status"] = "saved"
            except (requests.RequestException, OSError) as e:
                row["status"] = f"failed ({type(e).__name__})"
        rows.append(row)
    return rows
