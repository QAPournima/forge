"""Read-only GitLab access for Phase 3, through the already-authenticated `glab` CLI. No write calls exist here."""

from __future__ import annotations

import json
import re
import subprocess
from urllib.parse import quote, urlparse


class GitlabError(Exception):
    pass


def glab_api(path: str) -> object:
    try:
        r = subprocess.run(["glab", "api", path], capture_output=True, text=True, timeout=60)
    except FileNotFoundError as e:
        raise GitlabError("glab binary not found") from e
    except subprocess.TimeoutExpired as e:
        raise GitlabError(f"glab api {path}: timed out") from e
    if r.returncode != 0:
        raise GitlabError(f"glab api {path}: {(r.stderr or r.stdout).strip()[:300]}")
    try:
        return json.loads(r.stdout or "null")
    except json.JSONDecodeError as e:
        raise GitlabError(f"glab api {path}: non-JSON output") from e


def _p(project_path: str) -> str:
    return quote(project_path, safe="")


def _mr_summary(mr: dict) -> dict:
    return {"iid": mr["iid"], "source_branch": mr.get("source_branch"), "web_url": mr.get("web_url", ""), "state": mr.get("state", ""), "sha": mr.get("sha"),
            "merge_commit_sha": mr.get("merge_commit_sha") or mr.get("squash_commit_sha"),
            "pipeline": (mr.get("head_pipeline") or {}).get("status")}


def get_mr(api, project_path: str, iid: int) -> dict:
    return _mr_summary(api(f"projects/{_p(project_path)}/merge_requests/{iid}"))


def find_mr(api, project_path: str, key: str, source_branch: str | None = None) -> dict | None:
    """Newest MR whose title or source branch contains the key as a whole word (MES-1234, not MES-12345).
    With `source_branch`, only an MR from exactly that branch counts."""
    word = re.compile(rf"(?<![A-Za-z0-9]){re.escape(key)}(?!\d)", re.IGNORECASE)
    mrs = api(f"projects/{_p(project_path)}/merge_requests?search={quote(key)}&in=title,source_branch"
              f"&state=all&order_by=updated_at&sort=desc&per_page=20") or []
    for mr in mrs:
        if source_branch is not None and mr.get("source_branch") != source_branch:
            continue
        if word.search(mr.get("title") or "") or word.search(mr.get("source_branch") or ""):
            return get_mr(api, project_path, mr["iid"])
    return None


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


def preview_url(api, project_path: str, iid: int, marker: str, allowed_hosts) -> tuple[str | None, bool]:
    """The preview URL from the deploy-preview comment. Trusted only if its host matches an allowed pattern:
    a URL in an MR comment is untrusted input, and the check logs in with real test accounts."""
    notes = api(f"projects/{_p(project_path)}/merge_requests/{iid}/notes?per_page=100&sort=desc") or []
    first_untrusted = None
    for note in notes:
        body = note.get("body", "")
        if marker not in body:
            continue
        for url in re.findall(r"https://[^\s)<>\"']+", body):
            if host_trusted(url, allowed_hosts):
                return url.rstrip(".,"), True
            first_untrusted = first_untrusted or url.rstrip(".,")
    return first_untrusted, False


def staging_status(api, project_path: str, sha: str, job_name: str) -> str:
    pipelines = api(f"projects/{_p(project_path)}/pipelines?sha={quote(sha, safe='')}&per_page=5") or []
    for pl in pipelines:
        for job in api(f"projects/{_p(project_path)}/pipelines/{pl['id']}/jobs?per_page=100") or []:
            if job.get("name") == job_name:
                s = job.get("status")
                if s in ("manual", "skipped", "canceled"):
                    return "missing"  # not deployed (yet): a canceled deploy is usually followed by a new one
                if s == "success":
                    return "success"
                if s == "failed":
                    return "failed"
                return "running"
    return "missing"


_MR_URL = re.compile(r"^https://ci\.example\.com/((?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+)/-/merge_requests/(\d+)(?:[/?#]\S*)?$")


def parse_mr_url(url: str) -> tuple[str, int] | None:
    """(project path, iid) for a ci.example.com merge request link, else None."""
    m = _MR_URL.match((url or "").strip())
    if not m or ".." in m.group(1):
        return None
    return m.group(1), int(m.group(2))


def mr_brief(api, project_path: str, iid: int, max_diff_chars: int = 20000) -> str:
    """An MR as text for an ad-hoc task: what it is, its pipeline, the changed files and the diff (cut)."""
    mr = api(f"projects/{_p(project_path)}/merge_requests/{iid}")
    diffs = api(f"projects/{_p(project_path)}/merge_requests/{iid}/diffs?per_page=100") or []
    lines = [f"MR !{iid} in {project_path}: {mr.get('title', '')}", f"Link: {mr.get('web_url', '')}",
             f"State: {mr.get('state', '')} · author {(mr.get('author') or {}).get('username', '?')} · "
             f"{mr.get('source_branch', '')} -> {mr.get('target_branch', '')}",
             f"Head commit: {mr.get('sha') or '?'} · merge commit: "
             f"{mr.get('merge_commit_sha') or mr.get('squash_commit_sha') or 'none'} · "
             f"pipeline: {(mr.get('head_pipeline') or {}).get('status') or 'none'}",
             "Description:", (mr.get("description") or "").strip()[:3000] or "(empty)", "Changed files:"]
    for d in diffs:
        flag = " (new)" if d.get("new_file") else " (deleted)" if d.get("deleted_file") else (
            f" (renamed from {d.get('old_path')})" if d.get("renamed_file") else "")
        lines.append(f"- {d.get('new_path')}{flag}")
    body, used = [], 0
    for d in diffs:
        chunk = f"--- {d.get('new_path')}\n{d.get('diff', '')}"
        if used + len(chunk) > max_diff_chars:
            body.append(f"(diff cut at {max_diff_chars} characters; read the rest on the MR)")
            break
        body.append(chunk)
        used += len(chunk)
    return "\n".join(lines + ["Diff:", *body])
