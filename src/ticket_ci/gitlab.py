"""Read-only GitLab access for CI over plain HTTP (PRIVATE-TOKEN). No write calls exist here."""

from __future__ import annotations

import hashlib
import os
import re
import time
from urllib.parse import quote, urlparse

import requests

DEFAULT_API_URL = "https://ci.example.com/api/v4"
GET_ATTEMPTS = 3
TRANSIENT_STATUS = (502, 503, 504)

# Watched GitLab project paths. Taken from cdo-agent/config/settings.yaml (validation.projects); the user
# must confirm this list before the first real run.
OVERVIEW_PROJECT = "example/group/client"  # from the overview-v4 checkout's git remote
WATCHED_PROJECTS = ["example/group/app", "example/group/service", "example/group/internal",
                    "example/group/extension", OVERVIEW_PROJECT]

# Staging deploy job per project. hydra/messaging come from cdo-agent/config/settings.yaml; internal-api and
# messaging-extension were read from those projects' staging pipelines (checked 2026-10-22). None = TODO, the
# job name is not known yet: such a project is reported as "deploy job unknown", never as deployed.
DEFAULT_DEPLOY_JOBS = {
    "example/group/app": "deploy-aw-web-staging: [/storefront]",
    "example/group/service": "deploy-staging: [us-west-2, pdx]",
    "example/group/internal": "deploy-infra-staging-domains",
    "example/group/extension": "deploy-staging",
    OVERVIEW_PROJECT: None,  # TODO: confirm staging deploy job name
}

MAX_DIFF_FILES = 2000
MAX_MR_COMMITS = 50
MAX_MR_NOTES = 50
MAX_NOTE_CHARS = 1500
MAX_NOTE_PAGES = 5  # 500 raw notes, newest first
_BOT_USER = re.compile(r"(^|[_-])bot($|[_-])|qodo|airbot", re.I)
MAX_BRIDGE_DEPTH = 3  # downstream levels followed below a main pipeline
TOKEN_NAMES = ("GITLAB_READ_TOKEN", "PROJECT_READ_TOKEN", "GITLAB_TOKEN")  # first one set wins

_HUNK = re.compile(r"^@@ [^@]* @@", re.MULTILINE)


class GitlabError(Exception):
    pass


def _p(project_path: str) -> str:
    return quote(project_path, safe="")


def _word(key: str) -> re.Pattern:
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(key)}(?![A-Za-z0-9])", re.IGNORECASE)


def is_merged(mr: dict) -> bool:
    return (mr.get("state") or "") == "merged"


def host_trusted(url: str, allowed_hosts) -> bool:
    if "\\" in url:
        return False
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ""
    except ValueError:
        return False
    if parsed.scheme != "https" or parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return False
    return any(re.fullmatch(pat, host) for pat in allowed_hosts)


def diff_hash(changes) -> str:
    """Stable sha256 over sorted file paths + diff text. Hunk headers (line numbers) are dropped, so a pure
    rebase that only shifts lines gives the same hash. `changes` is the list of MR diff dicts."""
    parts = sorted((d.get("new_path") or "", _HUNK.sub("@@", d.get("diff") or "")) for d in changes)
    h = hashlib.sha256()
    for path, text in parts:
        h.update(path.encode() + b"\0" + text.encode() + b"\0")
    return h.hexdigest()


def all_merged_and_deployed(mrs: list[dict], deploy_status, deploy_jobs: dict | None = None) -> tuple[bool, list[str]]:
    """True when every MR is merged and its project's staging deploy job succeeded for the merge commit.
    deploy_status(project, sha, job_name) -> success|failed|running|missing; deploy_jobs maps project path
    to job name (default DEFAULT_DEPLOY_JOBS). A project with no known job (missing or None) is NOT deployed:
    the reason is "deploy job unknown", so the caller ends BLOCKED instead of passing silently.
    Returns (ok, reasons it is not)."""
    if not mrs:
        return False, ["no merge request found"]
    reasons = []
    for mr in mrs:
        name = f"{mr.get('project')}!{mr.get('iid')}"
        if not is_merged(mr):
            reasons.append(f"{name} not merged (state {mr.get('state')})")
            continue
        job = (DEFAULT_DEPLOY_JOBS if deploy_jobs is None else deploy_jobs).get(mr.get("project"))
        if not job:
            reasons.append(f"{name} deploy job unknown (project {mr.get('project')})")
            continue
        sha = mr.get("merge_commit_sha")
        if not sha:
            reasons.append(f"{name} merged but has no merge commit sha")
            continue
        status = deploy_status(mr["project"], sha, job)
        if status != "success":
            reasons.append(f"{name} staging deploy {status}")
    return not reasons, reasons


class GitlabClient:
    def __init__(self, api_url: str, token: str, session=None, sleep=time.sleep):
        self.api_url = api_url.rstrip("/")
        self._sleep = sleep
        self.session = session or requests.Session()
        self.session.headers.update({"PRIVATE-TOKEN": token})

    def _get(self, path: str):
        for attempt in range(1, GET_ATTEMPTS + 1):
            try:
                r = self.session.request("GET", f"{self.api_url}/{path}", timeout=60)
            except (requests.ReadTimeout, requests.ConnectionError):
                if attempt == GET_ATTEMPTS:
                    raise
            else:
                if r.status_code not in TRANSIENT_STATUS or attempt == GET_ATTEMPTS:
                    break
            self._sleep(2 * attempt)
        if not r.ok:
            raise GitlabError(f"GitLab GET {path} -> {r.status_code}: {(r.text or '')[:300]}")
        return r.json()

    def _get_paged(self, path: str, per_page: int = 100, max_items: int = 5000) -> tuple[list, bool]:
        """All items of a list endpoint, page by page. Returns (items, truncated); truncated when max_items was hit
        with more pages still available."""
        sep = "&" if "?" in path else "?"
        out: list = []
        page = 1
        while True:
            batch = self._get(f"{path}{sep}per_page={per_page}&page={page}") or []
            out.extend(batch)
            if len(batch) < per_page:
                return out, False
            if len(out) >= max_items:
                return out[:max_items], True
            page += 1

    @staticmethod
    def _summary(project: str, mr: dict) -> dict:
        return {"project": project, "iid": mr["iid"], "title": mr.get("title", ""),
                "description": mr.get("description") or "",
                "source_branch": mr.get("source_branch"), "web_url": mr.get("web_url", ""),
                "state": mr.get("state", ""), "sha": mr.get("sha"), "updated_at": mr.get("updated_at"),
                "merge_commit_sha": mr.get("merge_commit_sha") or mr.get("squash_commit_sha"),
                "pipeline": (mr.get("head_pipeline") or {}).get("status"),
                "author": mr.get("author") or {}}

    def get_mr(self, project: str, iid: int) -> dict:
        return self._summary(project, self._get(f"projects/{_p(project)}/merge_requests/{iid}"))

    def find_mrs(self, ticket_key: str, projects=None) -> list[dict]:
        """Every MR (any state) whose title or source branch holds the key as a whole word, across projects."""
        word, out = _word(ticket_key), []
        for project in (WATCHED_PROJECTS if projects is None else projects):
            mrs, _ = self._get_paged(f"projects/{_p(project)}/merge_requests?search={quote(ticket_key)}"
                                     f"&in=title,source_branch&state=all&order_by=updated_at&sort=desc", max_items=1000)
            for mr in mrs:
                if word.search(mr.get("title") or "") or word.search(mr.get("source_branch") or ""):
                    out.append(self._summary(project, mr))
        return out

    def mr_changes(self, project: str, iid: int) -> dict:
        diffs, truncated = self._get_paged(f"projects/{_p(project)}/merge_requests/{iid}/diffs", max_items=MAX_DIFF_FILES)
        truncated = truncated or any(d.get("too_large") or d.get("collapsed") for d in diffs)
        return {"files": [d.get("new_path") for d in diffs],
                "diff": "\n".join(f"--- {d.get('new_path')}\n{d.get('diff', '')}" for d in diffs),
                "hash": diff_hash(diffs), "truncated": truncated}

    def mr_commits(self, project: str, iid: int) -> list[dict]:
        """The MR's commits, oldest first as GitLab lists them: [{title, message}], at most MAX_MR_COMMITS."""
        commits, _ = self._get_paged(f"projects/{_p(project)}/merge_requests/{iid}/commits", per_page=MAX_MR_COMMITS,
                                     max_items=MAX_MR_COMMITS)
        return [{"title": c.get("title") or "", "message": c.get("message") or ""} for c in commits[:MAX_MR_COMMITS]]

    def mr_notes(self, project: str, iid: int) -> list[dict]:
        """The newest MAX_MR_NOTES human review notes, oldest first: [{author, created_at, body}]. Read newest first and
        filtered before the cap, so system and bot notes on a busy MR cannot push out the latest human decision."""
        path = f"projects/{_p(project)}/merge_requests/{iid}/notes?sort=desc&order_by=created_at"
        out: list[dict] = []
        for page in range(1, MAX_NOTE_PAGES + 1):
            batch = self._get(f"{path}&per_page=100&page={page}") or []
            for n in batch:
                who = n.get("author") or {}
                if n.get("system") or who.get("bot") or _BOT_USER.search(who.get("username") or "") or not (n.get("body") or "").strip():
                    continue
                out.append({"author": who.get("name") or who.get("username") or "?", "created_at": n.get("created_at") or "",
                            "body": (n.get("body") or "")[:MAX_NOTE_CHARS]})
            if len(out) >= MAX_MR_NOTES or len(batch) < 100:
                break
        return out[:MAX_MR_NOTES][::-1]

    def mr_author_email(self, mr: dict) -> str | None:
        """The MR author's public (or commit) email from the user API. Often hidden, so None is normal."""
        uid = (mr.get("author") or {}).get("id")
        if uid is None:
            return None
        user = self._get(f"users/{uid}") or {}
        return user.get("public_email") or user.get("commit_email") or None

    def preview_url(self, project: str, iid: int, marker: str, allowed_hosts) -> tuple[str | None, bool]:
        """The preview URL from the deploy-preview MR comment, and whether its host is trusted."""
        notes, _ = self._get_paged(f"projects/{_p(project)}/merge_requests/{iid}/notes?sort=desc")
        first_untrusted = None
        for note in notes:
            body = note.get("body", "")
            if marker not in body:
                continue
            for url in re.findall(r"https://[^\s)<>\"']+", body):
                url = url.rstrip(".,;:)]!?")
                if host_trusted(url, allowed_hosts):
                    return url, True
                first_untrusted = first_untrusted or url
        return first_untrusted, False

    def _job_statuses(self, project_id: str, pipeline_id, job_name: str) -> list[str]:
        jobs, _ = self._get_paged(f"projects/{project_id}/pipelines/{pipeline_id}/jobs")
        return [j.get("status") for j in jobs if j.get("name") == job_name]

    def staging_deploy_status(self, project: str, sha: str, job_name: str) -> str:
        """success | failed | running | missing for the named job over every pipeline of this sha, including the
        downstream pipelines of its bridge jobs, followed recursively up to MAX_BRIDGE_DEPTH levels (internal-api
        nests the deploy job two levels down). A pipeline is visited once. A job that is manual/skipped/canceled
        is "missing" (not deployed). success wins, then running, then failed."""
        pid = _p(project)
        pipelines, _ = self._get_paged(f"projects/{pid}/pipelines?sha={quote(sha, safe='')}")
        found: list[str] = []
        seen: set[tuple[str, str]] = set()

        def walk(proj_id: str, pipeline_id, depth: int) -> None:
            key = (proj_id, str(pipeline_id))
            if key in seen:
                return
            seen.add(key)
            found.extend(self._job_statuses(proj_id, pipeline_id, job_name))
            if depth >= MAX_BRIDGE_DEPTH:
                return
            bridges, _ = self._get_paged(f"projects/{proj_id}/pipelines/{pipeline_id}/bridges")
            for b in bridges:
                down = b.get("downstream_pipeline") or {}
                if down.get("id"):
                    walk(str(down.get("project_id") or proj_id), down["id"], depth + 1)

        for pl in pipelines:
            walk(pid, pl["id"], 0)
        live = [s for s in found if s not in ("manual", "skipped", "canceled", None)]
        if "success" in live:
            return "success"
        if any(s != "failed" for s in live):
            return "running"
        return "failed" if live else "missing"


def from_env(environ=None) -> GitlabClient:
    env = os.environ if environ is None else environ
    token = next((v for v in ((env.get(n) or "").strip() for n in TOKEN_NAMES) if v), "")
    if not token:
        raise GitlabError("GITLAB_READ_TOKEN (or PROJECT_READ_TOKEN / GITLAB_TOKEN) must be set")
    return GitlabClient(env.get("GITLAB_API_URL", "").strip() or DEFAULT_API_URL, token)
