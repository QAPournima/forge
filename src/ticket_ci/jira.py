"""Small Jira Cloud client for CI: search, read, comment, transition, user lookup."""

from __future__ import annotations

import os

import requests

DEFAULT_BASE_URL = "https://jira.example.com"
ISSUE_FIELDS = "summary,description,status,assignee,labels,issuetype,comment,attachment"


class JiraError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class JiraClient:
    def __init__(self, base_url: str, email: str, token: str, session=None):
        self.base_url = base_url.rstrip("/")
        self.session = session or requests.Session()
        self.session.auth = (email, token)
        self.session.headers.update({"Accept": "application/json"})

    def _req(self, method: str, path: str, **kwargs):
        r = self.session.request(method, f"{self.base_url}{path}", timeout=30, **kwargs)
        if not r.ok:
            detail = (r.text or "")[:300]
            raise JiraError(f"Jira {method} {path} -> {r.status_code}: {detail}", r.status_code)
        return r.json() if r.text else {}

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

    def current_status(self, key: str) -> str:
        data = self._req("GET", f"/rest/api/3/issue/{key}", params={"fields": "status"})
        return ((data.get("fields") or {}).get("status") or {}).get("name", "")

    def add_comment(self, key: str, adf_doc: dict) -> str:
        return str(self._req("POST", f"/rest/api/3/issue/{key}/comment", json={"body": adf_doc})["id"])

    def get_transitions(self, key: str) -> list[dict]:
        return self._req("GET", f"/rest/api/3/issue/{key}/transitions").get("transitions", [])

    def transition_to(self, key: str, status_name: str) -> bool:
        """Pick the transition whose target status is status_name (case-insensitive) and apply it.
        False when the ticket has no such transition (nothing is posted)."""
        for t in self.get_transitions(key):
            if (t.get("to") or {}).get("name", "").lower() == status_name.lower():
                self._req("POST", f"/rest/api/3/issue/{key}/transitions", json={"transition": {"id": t["id"]}})
                return True
        return False

    def user_by_email(self, email: str) -> str | None:
        """accountId of the Jira user with this email, or None (not found, or the email is hidden)."""
        email = (email or "").strip()
        if not email:
            return None
        users = self._req("GET", "/rest/api/3/user/search", params={"query": email}) or []
        for u in users:
            if (u.get("emailAddress") or "").lower() == email.lower():
                return u.get("accountId")
        return None  # no exact email match (Jira hides emails for some users): never guess


def adf_mention(account_id: str, display: str) -> dict:
    return {"type": "mention", "attrs": {"id": account_id, "text": f"@{display}"}}


def credentials(environ=None) -> tuple[str, str, str]:
    """(base_url, email, token). JIRA_EMAIL+JIRA_API_TOKEN if both set, else ATLASSIAN_EMAIL+ATLASSIAN_API_TOKEN if both set (never mixed).
    Raises JiraError (never KeyError) when neither pair is complete. Values are never put in the message."""
    env = os.environ if environ is None else environ

    def get(name):
        return (env.get(name) or "").strip()
    email = token = ""
    for e_name, t_name in (("JIRA_EMAIL", "JIRA_API_TOKEN"), ("ATLASSIAN_EMAIL", "ATLASSIAN_API_TOKEN")):
        if get(e_name) and get(t_name):  # a complete pair only: never an email from one pair with a token from the other
            email, token = get(e_name), get(t_name)
            break
    if not email or not token:
        raise JiraError("Jira credentials missing: set JIRA_EMAIL and JIRA_API_TOKEN (or ATLASSIAN_EMAIL and ATLASSIAN_API_TOKEN)")
    return (env.get("JIRA_BASE_URL") or "").strip() or DEFAULT_BASE_URL, email, token


def from_env(environ=None) -> JiraClient:
    base, email, token = credentials(environ)
    return JiraClient(base, email, token)
