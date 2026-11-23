"""Read a ticket and a code change from whichever tools the deployment uses.

Jira, Azure Boards, TFS, and MTM share one ticket shape. GitHub and GitLab share
one change shape. The demo tokens read the fixtures in this repo and do not
open a network connection. Any other token is used only against the configured
host, and example.com hosts are never called.
"""

import base64
import json
import os
import re
from urllib.error import URLError
from urllib.request import Request, urlopen

from ondemand.demo_sources import DUMMY_GITHUB_TOKEN, DUMMY_JIRA_TOKEN, fixture_read

_KEY = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")
_PR = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
_MR = re.compile(r"https?://[^/\s]+/([\w.-]+(?:/[\w.-]+)+?)/-/merge_requests/(\d+)")
_WORK = re.compile(r"_workitems/edit/(\d+)|(?:AB|TFS|MTM|TC)#(\d+)|\b(\d{3,})\b")
_EXAMPLE = (".example", "example.com", "github.example", "jira.example.com", "ci.example.com")


def read_sources(text: str, env: dict | None = None) -> dict | None:
    env = os.environ if env is None else env
    tracker = env.get("QH_TRACKER", "jira").strip().lower()
    git = env.get("QH_GIT", "github").strip().lower()
    if tracker in {"jira", ""} and git in {"github", ""} and _demo(env):
        found = fixture_read(text)
        if found and found.get("ticket"):
            found["ticket"].setdefault("tool", "Jira")
        if found and found.get("pull_request"):
            found["pull_request"].setdefault("tool", "GitHub")
        return found
    ticket = _TICKETS.get(tracker, _none)(text, env)
    change = _CHANGES.get(git, _none)(text, env)
    if ticket and not change and ticket.get("pull_request"):
        change = _CHANGES.get(git, _none)(str(ticket["pull_request"]), env)
    if change and not ticket and change.get("key"):
        ticket = _TICKETS.get(tracker, _none)(str(change["key"]), env)
    return _join(ticket, change)


def _demo(env: dict) -> bool:
    jira = env.get("JIRA_API_TOKEN", "")
    github = env.get("GITHUB_TOKEN", "")
    return jira in {"", DUMMY_JIRA_TOKEN} and github in {"", DUMMY_GITHUB_TOKEN}


def _none(*_args) -> None:
    return None


def _live(url: str) -> bool:
    host = url.split("//", 1)[-1].split("/", 1)[0].split("@")[-1].lower()
    return bool(host) and not any(host == name or host.endswith(name) for name in _EXAMPLE)


def _get(url: str, headers: dict) -> dict:
    request = Request(url, headers={"Accept": "application/json", **headers})
    with urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode())


def _text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        bits = []
        for node in value.get("content") or []:
            bits.append(_text(node))
        return " ".join(bit for bit in bits if bit) or str(value.get("text") or "")
    return ""


def read_jira(text: str, env: dict) -> dict | None:
    key = next(iter(_KEY.findall(text)), "")
    base = env.get("JIRA_BASE_URL", "").rstrip("/")
    token = env.get("JIRA_API_TOKEN", "")
    if not key or not base or not token or token == DUMMY_JIRA_TOKEN or not _live(base):
        return None
    email = env.get("JIRA_EMAIL", "")
    auth = base64.b64encode(f"{email}:{token}".encode()).decode()
    try:
        issue = _get(f"{base}/rest/api/2/issue/{key}?fields=summary,description",
                     {"Authorization": f"Basic {auth}"})
    except (URLError, OSError, ValueError, KeyError):
        return None
    fields = issue.get("fields") or {}
    description = _text(fields.get("description"))
    return {"key": key, "summary": fields.get("summary") or "", "url": f"{base}/browse/{key}",
            "description": description, "tool": "Jira", "pull_request": _linked_change(description),
            "tags": []}


def read_azure(text: str, env: dict, tool: str = "Azure Boards") -> dict | None:
    number = _work_item(text)
    org = env.get("AZURE_ORG_URL", "").rstrip("/")
    project = env.get("AZURE_PROJECT", "")
    token = env.get("AZURE_TOKEN", "")
    if not number or not org or not project or not token or not _live(org):
        return None
    auth = base64.b64encode(f":{token}".encode()).decode()
    url = f"{org}/{project}/_apis/wit/workitems/{number}?api-version=7.1"
    try:
        item = _get(url, {"Authorization": f"Basic {auth}"})
    except (URLError, OSError, ValueError, KeyError):
        return None
    fields = item.get("fields") or {}
    description = _text(fields.get("System.Description"))
    return {"key": f"{tool.split()[0].upper()}-{number}" if tool != "Azure Boards" else f"AB#{number}",
            "summary": fields.get("System.Title") or "",
            "url": item.get("_links", {}).get("html", {}).get("href") or f"{org}/{project}/_workitems/edit/{number}",
            "description": description, "tool": tool, "pull_request": _linked_change(description), "tags": []}


def read_tfs(text: str, env: dict) -> dict | None:
    return read_azure(text, env, tool="TFS")


def read_mtm(text: str, env: dict) -> dict | None:
    """Microsoft Test Manager stores a test case as an Azure/TFS work item."""
    found = read_azure(text, env, tool="MTM")
    if found:
        found["key"] = found["key"].replace("MTM-", "TC-") if found["key"].startswith("MTM-") else found["key"]
    return found


def read_github(text: str, env: dict) -> dict | None:
    match = _PR.search(text)
    token = env.get("GITHUB_TOKEN", "")
    base = env.get("GITHUB_API_BASE", "https://api.github.com").rstrip("/")
    if not match or not token or token == DUMMY_GITHUB_TOKEN or not _live(base):
        return None
    repo, number = match.group(1), match.group(2)
    try:
        pull = _get(f"{base}/repos/{repo}/pulls/{number}", {"Authorization": f"Bearer {token}"})
    except (URLError, OSError, ValueError, KeyError):
        return None
    body = pull.get("body") or ""
    return {"number": int(number), "repo": repo, "title": pull.get("title") or "",
            "url": pull.get("html_url") or f"https://github.com/{repo}/pull/{number}",
            "description": body, "tool": "GitHub", "key": next(iter(_KEY.findall(body)), ""), "tags": []}


def read_gitlab(text: str, env: dict) -> dict | None:
    match = _MR.search(text)
    token = env.get("GITLAB_TOKEN", "")
    base = env.get("GITLAB_API_BASE", "").rstrip("/")
    if not match or not token or not base or not _live(base):
        return None
    project, iid = match.group(1), match.group(2)
    quoted = project.replace("/", "%2F")
    try:
        mr = _get(f"{base}/projects/{quoted}/merge_requests/{iid}", {"PRIVATE-TOKEN": token})
    except (URLError, OSError, ValueError, KeyError):
        return None
    description = mr.get("description") or ""
    return {"number": int(iid), "repo": project, "title": mr.get("title") or "",
            "url": mr.get("web_url") or text, "description": description, "tool": "GitLab",
            "key": next(iter(_KEY.findall(description)), ""), "tags": []}


def _work_item(text: str) -> str:
    match = _WORK.search(text)
    if not match:
        return ""
    return next(group for group in match.groups() if group)


def _linked_change(description: str) -> str:
    pull = _PR.search(description or "")
    if pull:
        return pull.group(0) if pull.group(0).startswith("http") else f"https://{pull.group(0)}"
    merge = _MR.search(description or "")
    return merge.group(0) if merge else ""


def _join(ticket: dict | None, change: dict | None) -> dict | None:
    if not ticket and not change:
        return None
    parts = []
    source = {}
    if ticket:
        source["ticket"] = {"key": ticket["key"], "summary": ticket.get("summary") or "",
                            "url": ticket.get("url") or "", "tool": ticket.get("tool") or "Tracker"}
        parts.extend([ticket.get("summary") or "", ticket.get("description") or ""])
    if change:
        source["pull_request"] = {"number": int(change["number"]), "repo": change.get("repo") or "",
                                  "title": change.get("title") or "", "url": change.get("url") or "",
                                  "tool": change.get("tool") or "Git"}
        parts.extend([change.get("title") or "", change.get("description") or ""])
    source["text"] = "\n".join(part for part in parts if part)
    return source


_TICKETS = {"jira": read_jira, "azure": read_azure, "tfs": read_tfs, "mtm": read_mtm}
_CHANGES = {"github": read_github, "gitlab": read_gitlab}
