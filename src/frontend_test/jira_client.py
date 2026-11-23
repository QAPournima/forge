"""Thin Jira REST client for the preview/post-merge rerun automation.

Ported from aiqa-messaging-test/auto_qa/jira_client.py -- trimmed to just
upload_attachment() and post_comment(), the two operations this project's
automated mode needs. Owned here, not imported cross-repo, matching this
project's existing no-cross-repo-runtime-dependency principle (see
README.md's "Design note" section).

Comments are built as real ADF nodes (build_validation_comment_adf), not
markdown text in a single ADF text node. Confirmed live (final whole-branch
review of this file) that Jira Cloud's ADF renderer does not apply markdown
formatting to plain text -- and that the precedent originally cited for
this design, MES-3535 comment 1918106, is itself stored as proper
structured ADF (real heading/table/strong nodes), not markdown-in-text. It
was never evidence that markdown-in-text works; it was evidence of what a
correctly-built ADF comment looks like.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import requests

_TICKET_KEY_RE = re.compile(r"^([A-Z]+-\d+):")
_PLACEHOLDER_KEY = "MES-000"

# Jira rejecting the file itself (too large, wrong type, malformed) --
# expected outcomes callers must have a fallback for, not errors.
_UPLOAD_REJECTED_STATUS_CODES = frozenset({400, 413, 415})
_MEDIA_ID_RE = re.compile(r"/file/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/")


def parse_ticket_key(mr_title: str) -> str | None:
    """Extract the leading ticket key (e.g. "MES-1234") from an MR title.
    Returns None if no key prefix is found, or if the key is this repo's
    own MES-000 placeholder for internal, non-ticket work -- either way,
    the Jira-posting step gets skipped, not attempted with a bad key."""
    match = _TICKET_KEY_RE.match(mr_title)
    if not match:
        return None
    key = match.group(1)
    if key == _PLACEHOLDER_KEY:
        return None
    return key


def _adf_text(text: str, *, bold: bool = False, link: str | None = None) -> dict:
    node = {"type": "text", "text": text}
    marks = []
    if bold:
        marks.append({"type": "strong"})
    if link:
        marks.append({"type": "link", "attrs": {"href": link}})
    if marks:
        node["marks"] = marks
    return node


def _adf_paragraph(*inline_nodes: dict) -> dict:
    return {"type": "paragraph", "content": list(inline_nodes)}


def _adf_heading(text: str, level: int = 3) -> dict:
    return {"type": "heading", "attrs": {"level": level}, "content": [_adf_text(text)]}


def _adf_table_cell(*inline_nodes: dict, header: bool = False) -> dict:
    cell_type = "tableHeader" if header else "tableCell"
    return {"type": cell_type, "attrs": {}, "content": [_adf_paragraph(*inline_nodes)]}


def _adf_table_row(cells: list[dict]) -> dict:
    return {"type": "tableRow", "content": cells}


def video_attachment_or_fallback_paragraph(video_jira_url: str | None, gitlab_mr_url: str) -> dict:
    """Pick the embedded-attachment paragraph, or the stated fallback if
    Jira rejected the video upload (most likely a size limit) -- the
    comment must say explicitly which case happened, never leave it
    ambiguous. Returns a real ADF paragraph node with a link mark, not a
    markdown string -- see this module's docstring for why."""
    if video_jira_url:
        return _adf_paragraph(_adf_text("🎥 video", link=video_jira_url))
    return _adf_paragraph(
        _adf_text("Video too large for Jira — see the recording in the GitLab MR: "),
        _adf_text(gitlab_mr_url, link=gitlab_mr_url),
    )


def build_validation_comment_adf(
    *,
    ticket_key: str,
    ticket_summary: str,
    tested_on: str,
    date: str,
    description: str,
    screenshot_url: str,
    actual_result_note: str,
    passed: bool,
    video_paragraph: dict,
    stage: str,
    timestamp: str,
) -> list[dict]:
    """Build the Jira comment body as real ADF nodes -- a heading/table/
    strong-marks structure -- matching the shape of the real, already-
    working comment on MES-3535 (1918106), which uses exactly these node
    types. Pass the result directly to JiraClient.post_comment(issue_key,
    content); do not stringify it."""
    status_emoji = "✅" if passed else "❌"
    return [
        _adf_paragraph(_adf_text("Ticket: ", bold=True), _adf_text(f"{ticket_key}: {ticket_summary}")),
        _adf_paragraph(
            _adf_text("Tested on: ", bold=True),
            _adf_text(f"{tested_on}   |   "),
            _adf_text("Date: ", bold=True),
            _adf_text(date),
        ),
        _adf_heading("Test Scenarios"),
        {
            "type": "table",
            "content": [
                _adf_table_row(
                    [
                        _adf_table_cell(_adf_text("Step"), header=True),
                        _adf_table_cell(_adf_text("Description"), header=True),
                        _adf_table_cell(_adf_text("Actual Result"), header=True),
                        _adf_table_cell(_adf_text("Status"), header=True),
                    ]
                ),
                _adf_table_row(
                    [
                        _adf_table_cell(_adf_text("AC1")),
                        _adf_table_cell(_adf_text(description)),
                        _adf_table_cell(
                            _adf_text("📷 screenshot", link=screenshot_url),
                            _adf_text(f" — {actual_result_note}"),
                        ),
                        _adf_table_cell(_adf_text(status_emoji)),
                    ]
                ),
            ],
        },
        video_paragraph,
        _adf_paragraph(_adf_text(f"🤖 canary-auto-rerun | {stage} | {timestamp}")),
    ]


class JiraClient:
    def __init__(self, base_url: str, email: str, api_token: str, session: requests.Session | None = None):
        self.base_url = base_url.rstrip("/")
        self._auth = (email, api_token)
        self._session = session or requests.Session()

    def upload_attachment(self, issue_key: str, file_path: str) -> str | None:
        """Upload a local file as a Jira attachment. Returns the content
        URL, or None if the file doesn't exist or Jira rejects the file
        itself (400/413/415 -- size or type). Any other failure (auth,
        network, server error) raises rather than returning None -- a
        broken token must not look identical to an expected size-limit
        rejection; see the final whole-branch review finding this fixes."""
        if not os.path.isfile(file_path):
            return None
        url = f"{self.base_url}/rest/api/3/issue/{issue_key}/attachments"
        file_name = os.path.basename(file_path)
        with open(file_path, "rb") as fh:
            resp = self._session.post(
                url,
                headers={"X-Atlassian-Token": "no-check"},
                files={"file": (file_name, fh)},
                auth=self._auth,
                timeout=60,
            )
        if resp.status_code in _UPLOAD_REJECTED_STATUS_CODES:
            return None
        resp.raise_for_status()
        attachment_id = resp.json()[0]["id"]
        return f"{self.base_url}/rest/api/3/attachment/content/{attachment_id}"

    def upload_attachment_id(self, issue_key: str, file_path: str) -> str | None:
        """Same contract as upload_attachment(), but returns the attachment
        id -- needed to look up the media id for inline embedding."""
        url = self.upload_attachment(issue_key, file_path)
        return url.rsplit("/", 1)[1] if url else None

    def list_attachments(self, issue_key: str) -> list[dict]:
        """The ticket's attachments (id, filename, mime_type, size, created,
        author). Read this before investigating a ticket: the Atlassian MCP
        shows inline screenshots only as blob: placeholders."""
        resp = self._session.get(
            f"{self.base_url}/rest/api/3/issue/{issue_key}?fields=attachment",
            auth=self._auth,
            timeout=30,
        )
        resp.raise_for_status()
        return [
            {
                "id": str(a["id"]),
                "filename": a.get("filename", ""),
                "mime_type": a.get("mimeType", ""),
                "size": int(a.get("size") or 0),
                "created": a.get("created", ""),
                "author": (a.get("author") or {}).get("displayName", ""),
            }
            for a in (resp.json().get("fields") or {}).get("attachment") or []
        ]

    def download_attachment(self, attachment_id: str, dest_path) -> Path:
        """Save one attachment's bytes to dest_path. Jira redirects the
        content URL to the media service, so the redirect is followed."""
        resp = self._session.get(
            f"{self.base_url}/rest/api/3/attachment/content/{attachment_id}",
            auth=self._auth,
            allow_redirects=True,
            stream=True,  # written in chunks, so a large file never sits in memory whole
            timeout=60,
        )
        dest = Path(dest_path)
        partial = dest.with_name(dest.name + ".part")
        try:
            resp.raise_for_status()
            with partial.open("wb") as fh:
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    fh.write(chunk)
            partial.replace(dest)  # only a complete download gets the real name
        finally:
            partial.unlink(missing_ok=True)
            resp.close()
        return dest

    def media_id_for_attachment(self, attachment_id: str) -> str | None:
        """The Media Services file id behind a Jira attachment, which an ADF
        media node needs to render the file inline. Jira only exposes it as
        the redirect target of the attachment content URL, so read the
        Location header instead of following it. Confirmed live on MES-3535
        (2026-10-05)."""
        resp = self._session.get(
            f"{self.base_url}/rest/api/3/attachment/content/{attachment_id}",
            auth=self._auth,
            allow_redirects=False,
            timeout=30,
        )
        if resp.status_code not in (301, 302, 303, 307, 308):
            resp.raise_for_status()
            return None
        match = _MEDIA_ID_RE.search(resp.headers.get("Location", ""))
        return match.group(1) if match else None

    def post_comment(self, issue_key: str, content: list[dict]) -> str:
        """Post a rich ADF comment and return its id. `content` is the
        ADF doc's content array -- build one with build_validation_comment_adf,
        not a plain string; Jira's ADF text nodes render literally, they
        do not interpret markdown."""
        payload = {"body": {"type": "doc", "version": 1, "content": content}}
        resp = self._session.post(
            f"{self.base_url}/rest/api/3/issue/{issue_key}/comment",
            json=payload,
            auth=self._auth,
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json()["id"]
