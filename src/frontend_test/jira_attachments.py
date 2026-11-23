"""Download a Jira ticket's attachments (screenshots) before investigating it.

The Atlassian MCP shows inline images only as blob: placeholders, so a ticket's
screenshots are easy to miss. Run this first, then look at every image:

    .venv/bin/python scripts/fetch_jira_attachments.py ADP-8496 tmp-artifacts/ADP-8496/attachments

Read-only: it never writes to Jira. Files land as <id>-<name>, plus index.md
(id, created, author, file) so each image can be matched to its comment.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

from .jira_client import JiraClient

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ENV_VARS = ("JIRA_BASE_URL", "ATLASSIAN_EMAIL", "ATLASSIAN_API_TOKEN")
_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]+-\d+$")
MAX_BYTES = 25 * 1024 * 1024  # non-image files this large (videos, archives) are listed in index.md, not downloaded


_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".bmp", ".tif", ".tiff"}


def _is_image(item: dict) -> bool:
    """Jira's MIME type can be empty or generic, so the file extension counts too."""
    return item["mime_type"].startswith("image/") or Path(item["filename"]).suffix.lower() in _IMAGE_EXTENSIONS


def _cell(value: str) -> str:
    """A Jira value made safe for one markdown table cell."""
    return " ".join(str(value).split()).replace("\\", "\\\\").replace("|", "\\|")


def _safe_name(attachment_id: str, filename: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename).name).lstrip(".") or "file"
    return f"{attachment_id}-{base}"


def fetch_attachments(client: JiraClient, issue_key: str, out_dir, max_bytes: int = MAX_BYTES):
    """Download every image, and other files up to max_bytes, into out_dir.

    Returns (saved paths, skipped items, failed items); index.md lists all three.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    items = sorted(client.list_attachments(issue_key), key=lambda a: a["created"])
    saved, skipped, failed, rows = [], [], [], []
    for item in items:
        row = f"| {item['id']} | {_cell(item['created'][:16])} | {_cell(item['author'])} | {_cell(item['filename'])} |"
        # Images are always downloaded: looking at the screenshots is the point of this step.
        if item["size"] > max_bytes and not _is_image(item):
            skipped.append(item)
            rows.append(f"{row} skipped ({item['size'] // (1024 * 1024)} MB) |")
            continue
        try:
            path = client.download_attachment(item["id"], out / _safe_name(item["id"], item["filename"]))
        except (requests.RequestException, OSError) as e:  # one bad file must not hide the others
            failed.append(item)
            rows.append(f"{row} failed ({_cell(f'{type(e).__name__}: {e}'[:120])}) |")
            continue
        saved.append(path)
        rows.append(f"{row} {path.name} |")
    lines = [f"# {issue_key} attachments", ""]
    if rows:
        lines += ["| id | created | author | filename | saved as |", "| --- | --- | --- | --- | --- |", *rows]
    else:
        lines.append("No attachments on this ticket.")
    (out / "index.md").write_text("\n".join(lines) + "\n")
    return saved, skipped, failed


def _client_from_env() -> JiraClient | None:
    load_dotenv(_REPO_ROOT / ".env")
    missing = [v for v in _ENV_VARS if not os.environ.get(v, "").strip()]
    if missing:
        print(f"Cannot read Jira: missing {', '.join(missing)} (set them in .env).", file=sys.stderr)
        return None
    return JiraClient(os.environ["JIRA_BASE_URL"].strip(), os.environ["ATLASSIAN_EMAIL"].strip(),
                      os.environ["ATLASSIAN_API_TOKEN"].strip())


def main(argv=None, client_factory=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("issue_key", help="Jira key, e.g. MES-1234")
    parser.add_argument("out_dir", nargs="?", help="default: tmp-artifacts/<KEY>/attachments")
    args = parser.parse_args(argv)
    key = args.issue_key.strip().upper()
    if not _KEY_RE.match(key):
        print(f"{args.issue_key!r} is not a Jira key like MES-123.", file=sys.stderr)
        return 2
    client = client_factory() if client_factory else _client_from_env()
    if client is None:
        return 2
    out = Path(args.out_dir) if args.out_dir else _REPO_ROOT / "tmp-artifacts" / key / "attachments"
    saved, skipped, failed = fetch_attachments(client, key, out)
    for path in saved:
        print(path)
    for item in skipped:
        print(f"skipped (too large): {item['id']} {item['filename']}")
    print(out / "index.md")
    for item in failed:
        print(f"failed: {item['id']} {item['filename']} (see index.md; retry, or open it in Jira)", file=sys.stderr)
    return 1 if failed else 0
