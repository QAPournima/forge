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
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ondemand.demo_sources import DUMMY_GITHUB_TOKEN, DUMMY_JIRA_TOKEN, fixture_read

_KEY = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")
_PR = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
_MR = re.compile(r"https?://[^/\s]+/([\w.-]+(?:/[\w.-]+)+?)/-/merge_requests/(\d+)")
_WORK = re.compile(r"_workitems/edit/(\d+)|(?:AB|TFS|MTM|TC)#(\d+)|\b(\d{3,})\b")
_EXAMPLE = (".example", "example.com", "github.example", "jira.example.com", "ci.example.com")


def read_sources(text: str, env: dict | None = None) -> dict | None:
    if env is None:
        env = os.environ
        if os.environ.get("FORGE_OVERLAY_INTEGRATIONS") == "1":
            from ondemand.integrations import overlay_runtime_env
            env = overlay_runtime_env(env)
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


def create_confluence_page(title: str, body: str, qh_id: str, env: dict | None = None,
                           state_dir: Path | None = None) -> dict:
    """Publish version 1 of a PRD. The same page id is reused for every later version."""
    env = os.environ if env is None else env
    target = _prd_target(env)
    if target == "confluence" and not _confluence_demo(env):
        remote = _create_remote(title, body, env)
        if remote:
            local = _write_local(remote["page_id"], title, body, remote["version"], state_dir, target=target)
            remote["versions"] = local["versions"]
            remote["target"] = target
            return remote
    gdoc_id, gdoc_url = _gdoc_for(env, target, title, body, "", 1)
    page = _write_local(qh_id, title, body, 1, state_dir, target=target, gdoc_id=gdoc_id)
    if gdoc_url:
        page["url"] = gdoc_url
    return page


def update_confluence_page(page_id: str, body: str, env: dict | None = None,
                           state_dir: Path | None = None) -> dict:
    """The next version of the same PRD. The previous file is kept."""
    env = os.environ if env is None else env
    current = _read_local(page_id, state_dir)
    version = int(current["version"]) + 1 if current else 1
    title = current.get("title") or page_id
    target = _prd_target(env)
    gdoc_id = str((current or {}).get("gdoc_id") or "")
    if target == "confluence" and not _confluence_demo(env):
        remote = _update_remote(page_id, title, body, version, env)
        if remote:
            local = _write_local(page_id, title, body, remote["version"], state_dir, target=target, gdoc_id=gdoc_id)
            remote["versions"] = local["versions"]
            remote["target"] = target
            return remote
    gdoc_id, gdoc_url = _gdoc_for(env, target, title, body, gdoc_id, version)
    page = _write_local(page_id, title, body, version, state_dir, target=target, gdoc_id=gdoc_id)
    if gdoc_url:
        page["url"] = gdoc_url
    return page


def get_confluence_page(page_id: str, env: dict | None = None, state_dir: Path | None = None) -> dict:
    """Latest revision. A configured space is fetched again so approval sees the edit."""
    env = os.environ if env is None else env
    if not _confluence_demo(env):
        remote = _read_remote(page_id, env)
        if remote:
            return remote
    found = _read_local(page_id, state_dir)
    if found is None:
        raise ValueError(f"Confluence page {page_id} was not found")
    return found


def _confluence_demo(env: dict) -> bool:
    flag = str(env.get("DUMMY_CONFLUENCE", "")).strip().lower()
    if flag in {"1", "true", "yes"}:
        return True
    if env.get("JIRA_API_TOKEN", "") in {"", DUMMY_JIRA_TOKEN}:
        return True
    base = env.get("CONFLUENCE_BASE_URL", "")
    if not base or not _live(base):
        return True
    if not env.get("CONFLUENCE_EMAIL") or not env.get("CONFLUENCE_API_TOKEN") or not env.get("CONFLUENCE_SPACE_KEY"):
        return True
    if env.get("CONFLUENCE_API_TOKEN") == DUMMY_JIRA_TOKEN:
        return True
    return False


def _confluence_root(state_dir: Path | None) -> Path:
    return Path(state_dir) if state_dir is not None else Path("state") / "confluence"


def list_prd_versions(page_id: str, state_dir: Path | None = None) -> list[int]:
    """Every version kept for this page, oldest first. The current file is the last one."""
    root = _confluence_root(state_dir)
    numbers: set[int] = set()
    folder = root / "versions" / page_id
    if folder.is_dir():
        for path in folder.glob("v*.md"):
            match = re.fullmatch(r"v(\d+)", path.stem)
            if match:
                numbers.add(int(match.group(1)))
    current = root / f"{page_id}.md"
    if current.is_file():
        match = re.search(r"<!-- forge-version:(\d+) -->", current.read_text())
        if match:
            numbers.add(int(match.group(1)))
    return sorted(numbers)


def read_prd_version(page_id: str, version: int, state_dir: Path | None = None) -> dict:
    current = _read_local(page_id, state_dir)
    if current and int(current["version"]) == int(version):
        return current
    path = _confluence_root(state_dir) / "versions" / page_id / f"v{int(version)}.md"
    if not path.is_file():
        raise ValueError(f"PRD {page_id} has no version {version}")
    return _page_from_text(page_id, path.read_text(), path)


def _prd_target(env: dict) -> str:
    from ondemand.prd_target import prd_target
    return prd_target(env)


def _gdoc_for(env: dict, target: str, title: str, body: str, document_id: str, version: int) -> tuple[str, str]:
    if target != "gdocs":
        return document_id, ""
    from ondemand.prd_target import sync_gdoc
    synced = sync_gdoc(env, title, body, document_id, version)
    if not synced:
        return document_id, ""
    return str(synced["document_id"]), str(synced["url"])


def _write_local(page_id: str, title: str, body: str, version: int, state_dir: Path | None,
                 target: str = "html", gdoc_id: str = "") -> dict:
    root = _confluence_root(state_dir)
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{page_id}.md"
    if path.is_file():
        previous = path.read_text()
        match = re.search(r"<!-- forge-version:(\d+) -->", previous)
        if match:
            archive = root / "versions" / page_id
            archive.mkdir(parents=True, exist_ok=True)
            (archive / f"v{match.group(1)}.md").write_text(previous)
    safe_title = title.replace("--", "—")
    gdoc_line = f"<!-- forge-gdoc:{gdoc_id} -->\n" if gdoc_id else ""
    path.write_text(
        f"<!-- forge-page-id:{page_id} -->\n"
        f"<!-- forge-version:{version} -->\n"
        f"<!-- forge-title:{safe_title} -->\n"
        f"<!-- forge-target:{target} -->\n"
        f"{gdoc_line}"
        f"{body}"
    )
    page = _page_from_text(page_id, path.read_text(), path)
    page["versions"] = list_prd_versions(page_id, state_dir)
    return page


def _read_local(page_id: str, state_dir: Path | None) -> dict | None:
    path = _confluence_root(state_dir) / f"{page_id}.md"
    if not path.is_file():
        return None
    page = _page_from_text(page_id, path.read_text(), path)
    page["versions"] = list_prd_versions(page_id, state_dir)
    return page


def _page_from_text(page_id: str, text: str, path: Path) -> dict:
    from ondemand.prd_doc import parse_prd

    version = re.search(r"<!-- forge-version:(\d+) -->", text)
    title = re.search(r"<!-- forge-title:(.*?) -->", text)
    target = re.search(r"<!-- forge-target:(.*?) -->", text)
    gdoc = re.search(r"<!-- forge-gdoc:(.*?) -->", text)
    body = re.sub(r"<!-- forge-(?:page-id|version|title|target|gdoc):.*? -->\n", "", text)
    parsed = parse_prd(body)
    return {
        "page_id": page_id,
        "version": int(version.group(1)) if version else 1,
        "url": path.resolve().as_uri(),
        "title": title.group(1) if title else page_id,
        "target": target.group(1) if target else "html",
        "gdoc_id": gdoc.group(1) if gdoc else "",
        "body": body,
        "human_markdown": parsed["human_markdown"],
        "ai_spec": parsed["ai_spec"],
        "versions": [],
    }


def _create_remote(title: str, body: str, env: dict) -> dict | None:
    space_id = _space_id(env)
    if not space_id:
        return None
    payload = {
        "spaceId": space_id,
        "status": "current",
        "title": title[:255],
        "body": {"representation": "storage", "value": body},
    }
    parent = env.get("CONFLUENCE_PARENT_PAGE_ID") or env.get("CONFLUENCE_PARENT_ID") or ""
    if parent:
        payload["parentId"] = parent
    try:
        created = _confluence_api("POST", "/api/v2/pages", env, payload)
    except (HTTPError, URLError, OSError, ValueError):
        return None
    page_id = str(created.get("id") or "")
    if not page_id:
        return None
    return _page_from_remote(created, body, env)


def _update_remote(page_id: str, title: str, body: str, version: int, env: dict) -> dict | None:
    payload = {
        "id": page_id,
        "status": "current",
        "title": title[:255],
        "body": {"representation": "storage", "value": body},
        "version": {"number": version, "message": "FORGE PRD revision"},
    }
    try:
        updated = _confluence_api("PUT", f"/api/v2/pages/{page_id}", env, payload)
    except (HTTPError, URLError, OSError, ValueError):
        return None
    return _page_from_remote(updated, body, env)


def _read_remote(page_id: str, env: dict) -> dict | None:
    try:
        found = _confluence_api("GET", f"/api/v2/pages/{page_id}?body-format=storage", env)
    except (HTTPError, URLError, OSError, ValueError):
        return None
    storage = ((found.get("body") or {}).get("storage") or {}).get("value") or ""
    return _page_from_remote(found, storage, env)


def _page_from_remote(payload: dict, body: str, env: dict) -> dict:
    from ondemand.prd_doc import parse_prd
    parsed = parse_prd(body)
    base = _wiki_base(env)
    links = payload.get("_links") or {}
    web = str(links.get("webui") or "")
    page_id = str(payload.get("id") or "")
    version = int(((payload.get("version") or {}).get("number") or 1))
    return {
        "page_id": page_id,
        "version": version,
        "url": f"{base}{web}" if web else f"{base}/pages/{page_id}",
        "title": payload.get("title") or page_id,
        "body": body,
        "human_markdown": parsed["human_markdown"],
        "ai_spec": parsed["ai_spec"],
    }


def _space_id(env: dict) -> str:
    key = env.get("CONFLUENCE_SPACE_KEY", "")
    try:
        found = _confluence_api("GET", f"/api/v2/spaces?keys={key}", env)
    except (HTTPError, URLError, OSError, ValueError):
        return ""
    results = found.get("results") or []
    if not results:
        return ""
    return str(results[0].get("id") or "")


def _wiki_base(env: dict) -> str:
    base = env.get("CONFLUENCE_BASE_URL", "").rstrip("/")
    if base.endswith("/wiki"):
        return base
    return base + "/wiki"


def _confluence_api(method: str, path: str, env: dict, payload: dict | None = None) -> dict:
    token = base64.b64encode(
        f"{env.get('CONFLUENCE_EMAIL', '')}:{env.get('CONFLUENCE_API_TOKEN', '')}".encode()
    ).decode()
    data = None if payload is None else json.dumps(payload).encode()
    request = Request(
        _wiki_base(env) + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Basic {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    with urlopen(request, timeout=20) as response:
        raw = response.read().decode()
    return json.loads(raw) if raw else {}


_TICKETS = {"jira": read_jira, "azure": read_azure, "tfs": read_tfs, "mtm": read_mtm}
_CHANGES = {"github": read_github, "gitlab": read_gitlab}
_DOCS = {
    "confluence": {
        "create": create_confluence_page,
        "update": update_confluence_page,
        "get": get_confluence_page,
    },
}
