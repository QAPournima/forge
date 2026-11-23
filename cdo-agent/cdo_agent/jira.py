"""Small Jira Cloud client: v3 for search/writes, v2 for plain-text issue reads."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import requests

ISSUE_FIELDS = "summary,description,status,assignee,labels,issuetype,comment,attachment"


class JiraClient:
    def __init__(self, base_url: str, email: str, token: str, session=None):
        self.base_url = base_url.rstrip("/")
        self.session = session or requests.Session()
        self.session.auth = (email, token)
        self.session.headers.update({"Accept": "application/json"})

    def _req(self, method: str, path: str, **kwargs):
        r = self.session.request(method, f"{self.base_url}{path}", timeout=30, **kwargs)
        r.raise_for_status()
        return r.json() if r.text else {}

    def myself(self) -> dict:
        return self._req("GET", "/rest/api/3/myself")

    def search(self, jql: str, fields=("summary", "assignee", "status", "issuetype")) -> list[dict]:
        out, token = [], None
        while True:
            params = {"jql": jql, "fields": ",".join(fields), "maxResults": 100}
            if token:
                params["nextPageToken"] = token
            data = self._req("GET", "/rest/api/3/search/jql", params=params)
            out.extend(data.get("issues", []))
            token = data.get("nextPageToken")
            if not token or data.get("isLast") is True:
                return out

    def get_issue(self, key: str) -> dict:
        return self._req("GET", f"/rest/api/2/issue/{key}", params={"fields": ISSUE_FIELDS})

    def download_attachment(self, attachment_id: str, dest) -> Path:
        """Stream one attachment to dest. Written to <dest>.part and renamed only when complete."""
        dest = Path(dest)
        partial = dest.with_name(dest.name + ".part")
        r = self.session.request("GET", f"{self.base_url}/rest/api/3/attachment/content/{attachment_id}",
                                 timeout=60, stream=True, allow_redirects=True)
        try:
            r.raise_for_status()
            with partial.open("wb") as fh:
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    fh.write(chunk)
            partial.replace(dest)
        finally:
            partial.unlink(missing_ok=True)
            r.close()
        return dest

    def add_comment(self, key: str, adf_doc: dict) -> str:
        return str(self._req("POST", f"/rest/api/3/issue/{key}/comment", json={"body": adf_doc})["id"])

    def transition_to(self, key: str, status_name: str) -> bool:
        data = self._req("GET", f"/rest/api/3/issue/{key}/transitions")
        for t in data.get("transitions", []):
            if (t.get("to") or {}).get("name", "").lower() == status_name.lower():
                self._req("POST", f"/rest/api/3/issue/{key}/transitions", json={"transition": {"id": t["id"]}})
                return True
        return False

    def assign(self, key: str, account_id: str) -> None:
        self._req("PUT", f"/rest/api/3/issue/{key}/assignee", json={"accountId": account_id})


def assignee_id(issue: dict) -> str | None:
    return ((issue.get("fields") or {}).get("assignee") or {}).get("accountId")


def issue_brief(issue: dict, max_comments: int | None = 5, attachments: list[dict] | None = None) -> str:
    """The ticket as text for a prompt. max_comments=None includes every comment."""
    f = issue.get("fields") or {}
    lines = [
        f"Key: {issue.get('key')}",
        f"Type: {(f.get('issuetype') or {}).get('name', '')}",
        f"Status: {(f.get('status') or {}).get('name', '')}",
        f"Summary: {f.get('summary', '')}",
        f"Labels: {', '.join(f.get('labels') or [])}",
        "",
        "Description:",
        (f.get("description") or "(none)")[:6000],
    ]
    comments = (f.get("comment") or {}).get("comments") or []
    shown = comments if max_comments is None else comments[-max_comments:]
    if len(shown) < len(comments):
        lines += ["", f"({len(comments) - len(shown)} earlier comments not shown; read them with the Jira tools)"]
    total = int((f.get("comment") or {}).get("total") or len(comments))
    if total > len(comments):
        lines += ["", f"({total - len(comments)} more comments in Jira than fetched here; read them with the Jira tools)"]
    for c in shown:
        who = (c.get("author") or {}).get("displayName", "?")
        lines += ["", f"Comment by {who} at {str(c.get('created', ''))[:16]}:", (c.get("body") or "")[:2000]]
    if attachments:
        lines += ["", "Attachments (downloaded; look at every image before the QA THINKING block, "
                      "and match it to its comment by author and time):"]
        lines += [f"- {a['id']} | {a['created']} | {a['author']} | {a['filename']} | {a['status']} | {a['path']}"
                  for a in attachments]
    return "\n".join(lines)


def comments_since(issue: dict, since: datetime) -> str:
    """Only the comments created after `since`, in the same form as issue_brief. A comment whose time can't
    be read is kept (better one repeated than one missed). Empty string when there are none."""
    out = []
    for c in (issue.get("fields") or {}).get("comment", {}).get("comments") or []:
        try:
            created = datetime.fromisoformat(str(c.get("created", "")))
            created = created if created.tzinfo else created.replace(tzinfo=timezone.utc)
            if created <= since:
                continue
        except ValueError:
            pass
        who = (c.get("author") or {}).get("displayName", "?")
        out.append(f"Comment by {who} at {str(c.get('created', ''))[:16]}:\n{(c.get('body') or '')[:2000]}")
    return "\n\n".join(out)
