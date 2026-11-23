"""Phase 2 git and GitLab writes: worktree, install, stage, size guard, red -> green, commit, push, draft MR, cleanup.

The only module allowed to write to git or GitLab. Everything goes through an injected process runner
(`ctx.run_proc`, a subprocess.run look-alike), so tests never start a real process. Never `--force`, never `--no-verify`.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote


class GitopsError(Exception):
    pass


class NotDraft(GitopsError):
    """GitLab created the MR but did not mark it as a draft: `mr` is the MR that now exists."""

    def __init__(self, msg: str, mr: dict):
        super().__init__(msg)
        self.mr = mr


@dataclass
class CmdResult:
    rc: int
    out: str

    @property
    def ok(self) -> bool:
        return self.rc == 0


@dataclass(frozen=True)
class Change:
    path: str
    added: int
    deleted: int

    @property
    def lines(self) -> int:
        return self.added + self.deleted


@dataclass
class Proof:
    red_ok: bool = False
    green_ok: bool = False
    red_out: str = ""
    green_out: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.red_ok and self.green_ok


def _tail(text: str, n: int = 15) -> str:
    return "\n".join((text or "").strip().splitlines()[-n:])[-1500:]


def _raw(run, cwd, argv, timeout: int, env=None):
    """The runner's result; a timeout or a missing program becomes a CompletedProcess with rc -1."""
    argv = [str(a) for a in argv]
    try:
        return run(argv, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, -1, "", f"timed out after {timeout // 60 or 1} min")
    except FileNotFoundError:
        return subprocess.CompletedProcess(argv, -1, "", f"{argv[0]}: command not found")


def run_cmd(run, cwd, argv, *, timeout: int = 1800, env=None) -> CmdResult:
    """Run one command; a timeout or a missing program is a failed result, not an exception."""
    r = _raw(run, cwd, argv, timeout, env)
    return CmdResult(r.returncode, _tail((r.stdout or "") + (r.stderr or "")))


def _out(run, cwd, *args, env=None, timeout: int = 300) -> str:
    """stdout of a git command that must succeed."""
    r = _raw(run, cwd, ("git", *args), timeout, env)
    if r.returncode != 0:
        raise GitopsError(f"git {args[0]} failed: {_tail((r.stdout or '') + (r.stderr or ''))}")
    return r.stdout or ""


def git(run, cwd, *args, env=None, timeout: int = 300) -> str:
    return _out(run, cwd, *args, env=env, timeout=timeout).strip()


# --- names ---

def slug(title: str, key: str = "") -> str:
    text = re.sub(re.escape(key), " ", title or "", flags=re.IGNORECASE) if key else (title or "")
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40].strip("-")
    return s or "fix"


def branch_name(key: str, title: str) -> str:
    return f"fix/{key}/{slug(title, key)}"


def worktree_path(repos_root, repo: str, key: str) -> Path:
    return Path(repos_root) / f"{repo}-worktrees" / f"cdo-{key}"


# --- worktree and dependencies ---

def create_worktree(run, repo_dir, path, branch: str, default_branch: str) -> tuple[str, bool]:
    """(base sha, created). A folder that exists is reused: a retry never fails on `worktree add`."""
    path = Path(path)
    if path.exists():
        return _out(run, path, "rev-parse", "HEAD").strip(), False
    git(run, repo_dir, "fetch", "origin")
    path.parent.mkdir(parents=True, exist_ok=True)
    git(run, repo_dir, "worktree", "add", str(path), "-b", branch, f"origin/{default_branch}")
    return _out(run, path, "rev-parse", "HEAD").strip(), True


def install(run, path, argv) -> None:
    if not argv:
        return
    r = run_cmd(run, path, argv)
    if not r.ok:
        raise GitopsError(f"`{' '.join(argv)}` failed: {r.out}")


def _is_cdo_worktree(path: Path, key: str) -> bool:
    return (path.name in (f"cdo-{key}", f"cdo-{key}.base", f"cdo-{key}-canary") and path.parent.name.endswith("-worktrees")
            and ".." not in path.parts)


def remove_worktree(run, repo_dir, path, key: str) -> bool:
    """Remove a Phase 2 worktree (never the main checkout, never another ticket's). No --force: if git refuses
    (untracked files), the folder is deleted and the worktree list pruned. The remote branch is never touched."""
    path = Path(path)
    if not _is_cdo_worktree(path, key) or Path(repo_dir).resolve() == path.resolve():
        raise GitopsError(f"{path} is not a Phase 2 worktree of {key}; I did not remove it")
    existed = path.exists()
    if existed and not run_cmd(run, repo_dir, ("git", "worktree", "remove", str(path))).ok:
        shutil.rmtree(path, ignore_errors=True)
    run_cmd(run, repo_dir, ("git", "worktree", "prune"))
    return existed


# --- what changed ---

def stage_changes(run, path, base_sha: str) -> list[Change]:
    """`git add -A` first: Claude cannot commit, and new files are untracked until staged."""
    git(run, path, "add", "-A")
    changes = []
    for line in _out(run, path, "diff", "--cached", "--numstat", "--no-renames", base_sha).splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3:
            num = lambda v: int(v) if v.isdigit() else 0   # binary files show "-"
            changes.append(Change(parts[2], num(parts[0]), num(parts[1])))
    return changes


def staged_mentions(run, path, base_sha: str, text: str) -> bool:
    """True when the staged diff (file names and content) contains `text`, case-insensitive."""
    low = text.lower()
    names = _out(run, path, "diff", "--cached", "--name-only", "--no-renames", base_sha)
    body = _out(run, path, "diff", "--cached", "--no-renames", base_sha)
    return low in names.lower() or low in body.lower()


def _guarded(path: str, patterns) -> bool:
    return any(fnmatch.fnmatch(path, p) or fnmatch.fnmatch(Path(path).name, p) for p in patterns)


def size_problems(changes, *, max_files: int, max_lines: int, guarded, waived=()) -> list[tuple[str, str]]:
    """(key, text) per problem. A key the person waived (`size`, `path:<file>`) is left out."""
    out = []
    lines = sum(c.lines for c in changes)
    if len(changes) > max_files or lines > max_lines:
        out.append(("size", f"the change is {len(changes)} files and {lines} lines (limit {max_files} files, {max_lines} lines)"))
    out += [(f"path:{c.path}", f"`{c.path}` is a guarded file (CI, lockfile, migration, auth or permissions)")
            for c in changes if _guarded(c.path, guarded)]
    return [(k, t) for k, t in out if k not in set(waived)]


def test_files(changes, globs, root) -> list[str]:
    """The new or changed test files that still exist (deleted ones cannot be run)."""
    return [c.path for c in changes if (Path(root) / c.path).is_file() and _guarded(c.path, globs)]


# --- red -> green ---

_INFRA = re.compile(r"command not found|ERR_PNPM|ENOENT|ENOTFOUND|not recognized|timed out", re.IGNORECASE)
_FAILED = re.compile(r"\bFAIL(ED)?\b|\bfailed\b|\bfailing\b|AssertionError|✗|×", re.IGNORECASE)


def _real_failure(r: CmdResult) -> bool:
    return r.rc > 0 and not _INFRA.search(r.out) and bool(_FAILED.search(r.out))


def _expand(argv, files) -> list[str]:
    return [x for a in argv for x in (files if a == "{files}" else [a])]


def red_green(run, repo_dir, fix_path, key: str, base_sha: str, files, test_one, install_argv) -> Proof:
    """The new tests must fail at base_sha (a real test failure) and pass in the fix worktree."""
    if not files:
        return Proof(error="no new or changed test file: a fix needs a test that fails without it")
    fix_path = Path(fix_path)
    base = fix_path.with_name(fix_path.name + ".base")
    if base.exists():
        remove_worktree(run, repo_dir, base, key)
    git(run, repo_dir, "worktree", "add", "--detach", str(base), base_sha)
    try:
        install(run, base, install_argv)
        for f in files:
            (base / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(fix_path / f, base / f)
        red = run_cmd(run, base, _expand(test_one, files))
    finally:
        remove_worktree(run, repo_dir, base, key)
    green = run_cmd(run, fix_path, _expand(test_one, files))
    p = Proof(_real_failure(red), green.ok, red.out, green.out)
    if red.ok:
        p.error = "the new tests pass without the fix (they pass on the base commit too), so they prove nothing"
    elif not p.red_ok:
        p.error = f"the new tests did not fail at the base commit with a test failure (not a test failure): {red.out[-300:]}"
    elif not green.ok:
        p.error = "the new tests do not pass with the fix"
    return p


# --- commit, push, MR ---

def head_sha(run, path) -> str:
    return _out(run, path, "rev-parse", "HEAD").strip()


def is_clean(run, path) -> bool:
    return not _out(run, path, "status", "--porcelain").strip()


def has_staged(run, path) -> bool:
    """Staged changes that are not committed yet (after `git add -A`)."""
    return bool(_out(run, path, "diff", "--cached", "--name-only").strip())


def commit(run, path, message: str) -> str:
    """HUSKY=0: the messaging husky hook appends the main checkout's key in worktrees."""
    env = {**os.environ, "HUSKY": "0"}
    git(run, path, "add", "-A")
    git(run, path, "commit", "-m", message, env=env)
    return head_sha(run, path)


def remote_head(run, path, branch: str) -> str | None:
    line = _out(run, path, "ls-remote", "--heads", "origin", branch).strip().splitlines()
    return line[0].split()[0] if line else None


_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


def push(run, path, branch: str, expect_sha: str) -> str:
    """`git push origin <branch>`, never forced. "already" when the remote branch is already our commit."""
    if not _BRANCH.match(branch or "") or ".." in branch:
        raise GitopsError(f"not a branch name I will push: {branch!r}")
    remote = remote_head(run, path, branch)
    if remote == expect_sha:
        return "already"
    if remote:
        raise GitopsError(f"the branch {branch} already exists on the remote at {remote[:8]} and it is not our "
                          f"commit; I did not push (I never force)")
    git(run, path, "push", "origin", branch)
    return "pushed"


def draft_title(title: str) -> str:
    return title if title.lower().startswith(("draft:", "wip:")) else f"Draft: {title}"


def create_mr(run, cwd, project: str, source: str, target: str, title: str, description: str) -> dict:
    """A draft MR through `glab api -X POST`. The title carries `Draft: ` (GitLab marks a draft from it) and the
    reply must say draft. Returns {iid, web_url}."""
    cmd = ["glab", "api", "-X", "POST", f"projects/{quote(project, safe='')}/merge_requests",
           "-f", f"source_branch={source}", "-f", f"target_branch={target}", "-f", f"title={draft_title(title)}",
           "-f", f"description={description}", "-F", "draft=true"]
    r = _raw(run, cwd, cmd, 120)
    if r.returncode != 0:
        raise GitopsError(f"creating the MR failed: {_tail((r.stdout or '') + (r.stderr or ''))}")
    try:
        data = json.loads(r.stdout or "")
        mr = {"iid": data.get("iid"), "web_url": data.get("web_url", "")}
    except (ValueError, TypeError, AttributeError) as e:
        raise GitopsError(f"creating the MR: GitLab's answer was not JSON ({(r.stdout or '')[:200]})") from e
    if not mr["iid"]:
        raise GitopsError(f"creating the MR: no MR in GitLab's answer ({(r.stdout or '')[:200]})")
    if data.get("draft") is not True and data.get("work_in_progress") is not True:
        raise NotDraft(f"GitLab did not mark {mr['web_url']} as a draft", mr)
    return mr
