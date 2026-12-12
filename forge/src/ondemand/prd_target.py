"""Where a PRD is published. html is the local page. confluence and gdocs are optional."""

from __future__ import annotations

import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

TARGETS = ("html", "confluence", "gdocs")
_DUMMY_GDOCS = {"", "dummy", "dummy-gdocs-token"}


def prd_target(env: dict | None = None) -> str:
    """The destination for this process. Unknown values stay on the HTML page."""
    env = os.environ if env is None else env
    raw = str(env.get("PRD_TARGET", "html")).strip().lower().replace("_", "-")
    if raw in {"google", "google-doc", "google-docs", "docs"}:
        return "gdocs"
    return raw if raw in TARGETS else "html"


def sync_gdoc(env: dict, title: str, body: str, document_id: str, version: int) -> dict | None:
    """Create or update one Google Doc. A missing or dummy token does not call Google."""
    token = str(env.get("GDOCS_ACCESS_TOKEN") or "").strip()
    if token.lower() in _DUMMY_GDOCS:
        return None
    try:
        if not document_id:
            created = _gdocs("POST", "https://docs.googleapis.com/v1/documents", token, {"title": title[:250]})
            document_id = str(created.get("documentId") or "")
            if not document_id:
                return None
        else:
            current = _gdocs("GET", f"https://docs.googleapis.com/v1/documents/{document_id}", token, None)
            end = _end_index(current)
            if end > 2:
                _gdocs(
                    "POST",
                    f"https://docs.googleapis.com/v1/documents/{document_id}:batchUpdate",
                    token,
                    {"requests": [{"deleteContentRange": {"range": {"startIndex": 1, "endIndex": end - 1}}}]},
                )
        _gdocs(
            "POST",
            f"https://docs.googleapis.com/v1/documents/{document_id}:batchUpdate",
            token,
            {"requests": [{"insertText": {"location": {"index": 1}, "text": f"Version {version}\n\n{body}"}}]},
        )
    except (HTTPError, URLError, OSError, ValueError, KeyError):
        return None
    return {
        "document_id": document_id,
        "url": f"https://docs.google.com/document/d/{document_id}/edit",
    }


def _end_index(document: dict) -> int:
    content = ((document.get("body") or {}).get("content") or [])
    if not content:
        return 1
    return int(content[-1].get("endIndex") or 1)


def _gdocs(method: str, url: str, token: str, payload: dict | None) -> dict:
    data = None if payload is None else json.dumps(payload).encode()
    request = Request(
        url,
        data=data,
        method=method,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json", "Content-Type": "application/json"},
    )
    with urlopen(request, timeout=20) as response:
        raw = response.read().decode()
    return json.loads(raw) if raw else {}
