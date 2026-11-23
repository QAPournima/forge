# Phase 3 Validation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When a ticket's fix is in an MR, the agent reruns the person's existing canary check on the MR preview (when the project has one) and on staging after merge, posts the result and a draft Jira validation report in the ticket's review thread, and posts the report through the canary's `post_validation.py` after approval.

**Architecture:** Plain Python, no Claude calls. `gitlab.py` reads GitLab through `glab api` (read-only). `validation.py` runs canary checks and the canary's report tool as subprocesses. New runner steps move a watched ticket `watching → waiting_preview → preview_review → waiting_staging → staging_review → validated`, reusing the review thread, replies, hints, stop switch and failure handling. A small canary change lets checks take their target from `CANARY_*` environment variables.

**Tech Stack:** Python 3.14, pytest, `glab` CLI, subprocess; Frontend_Test (Playwright template, `post_validation.py`), Backend_Test (`lib/validation_results.py`).

## Global Constraints

- Spec: `docs/superpowers/specs/2026-10-06-phase3-validation-design.md`. Repo `~/Documents/Messaging-dev/messaging-cdo-agent`, branch `feat/phase1` (local, no remote). Run tests with `.venv/bin/python -m pytest -q`.
- No Claude calls in Phase 3. GitLab access is read-only (`glab api` GET only).
- The only write is the Jira validation comment, through `post_validation.py --post`, after approval (or `attention.validation_report` allows it for a passing run). A failing run is never posted as a pass and never auto-posted.
- Approval line format (canary MR !28): `APPROVED-POST <TICKET> <stage> <run-folder> -- user said "<words>" (<YYYY-MM-DD>)`, appended to `progress.md` in the stage folder.
- Run folder: `state/<KEY>/validation/<stage>/<YYYYMMDD-HHMMSS>/`; stage folder: `state/<KEY>/validation/<stage>/`.
- Check spec: `frontend:<path relative to canary root>` or `backend:<module under Backend_Test/checks>`.
- Checks get `CANARY_BASE_URL`, `CANARY_STAGE`, `CANARY_OUT_DIR`, `CANARY_MR_URL`, `CANARY_BUILD`.
- Projects without a preview environment (messaging backend) skip the preview stage.
- Dry run: checks run and drafts are posted in the thread; `--post` never runs.
- Real values: hydra `example/group/app`, preview comment marker `Airbot Preview`, preview host `^[a-z0-9-]+--preview\.example\.com$`, staging job `deploy-aw-web-staging: [/storefront]`, staging URL `https://app.example.com`; messaging `example/group/service`, no preview, staging job `deploy-staging: [us-west-2, pdx]`.
- Never name the person's private review channel or real ticket keys in shared files (README, examples): use `MES-1234`.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

---

### Task 1: Canary checks take their target from the environment (Frontend_Test)

**Files:**
- Create worktree: `~/Documents/Messaging-dev/Frontend_Test-worktrees/canary-env-targets` on branch `chore/canary-env-targets` from `origin/main`
- Modify: `templates/verify_fix_live_template.py` (the `TODO` constants block)
- Modify: `Backend_Test/lib/validation_results.py` (add `env_target`)
- Create: `tests/test_template_env.py`
- Test: `Backend_Test/tests/test_validation_results.py` (append)

**Interfaces:**
- Produces: `env_target(default_stage="local", default_dir=".") -> dict` with keys `stage`, `out_dir`, `base_url`, `mr_url`, `build` (backend helper). Template constants read `CANARY_*` with today's values as defaults.

- [ ] **Step 1: Create the worktree**

```bash
cd ~/Documents/Messaging-dev/Frontend_Test && git fetch -q origin
git worktree add -b chore/canary-env-targets ../Frontend_Test-worktrees/canary-env-targets origin/main
```

- [ ] **Step 2: Write the failing tests**

`tests/test_template_env.py`:
```python
"""The live-check template reads its target from CANARY_* variables, so the same script reruns on preview/staging."""
import re
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "verify_fix_live_template.py"


def _constants_block():
    text = TEMPLATE.read_text()
    return text[text.index("# --- TODO"):text.index("# ------------------------------------------------------------")]


def test_target_constants_come_from_the_environment_with_defaults():
    block = _constants_block()
    for var in ("CANARY_STAGE", "CANARY_BASE_URL", "CANARY_MR_URL", "CANARY_BUILD", "CANARY_OUT_DIR"):
        assert f'os.environ.get("{var}"' in block, var
    assert re.search(r'STAGE = os\.environ\.get\("CANARY_STAGE", "local"\)', block)
    assert 'BASE_URL = os.environ.get("CANARY_BASE_URL", "http://localhost:3006")' in block
```

Append to `Backend_Test/tests/test_validation_results.py`:
```python
def test_env_target_reads_canary_variables(monkeypatch, tmp_path):
    from lib.validation_results import env_target
    monkeypatch.setenv("CANARY_STAGE", "staging")
    monkeypatch.setenv("CANARY_OUT_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("CANARY_MR_URL", "https://ci.example.com/mr/1")
    monkeypatch.setenv("CANARY_BUILD", "abc123")
    t = env_target()
    assert t == {"stage": "staging", "out_dir": str(tmp_path / "run"), "base_url": "",
                 "mr_url": "https://ci.example.com/mr/1", "build": "abc123"}


def test_env_target_defaults_when_unset(monkeypatch):
    from lib.validation_results import env_target
    for v in ("CANARY_STAGE", "CANARY_OUT_DIR", "CANARY_BASE_URL", "CANARY_MR_URL", "CANARY_BUILD"):
        monkeypatch.delenv(v, raising=False)
    assert env_target(default_stage="local", default_dir="/tmp/x")["out_dir"] == "/tmp/x"
    assert env_target()["stage"] == "local"
```

- [ ] **Step 3: Run to verify they fail**

Run (no `.env` in the worktree, so live tests skip): `cd ~/Documents/Messaging-dev/Frontend_Test-worktrees/canary-env-targets && ../../Frontend_Test/.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_template_env.py Backend_Test/tests/test_validation_results.py`
Expected: FAIL (`os.environ.get("CANARY_STAGE"` not found; `env_target` not defined).

- [ ] **Step 4: Implement**

In `templates/verify_fix_live_template.py`, replace these constants inside the TODO block:
```python
STAGE = os.environ.get("CANARY_STAGE", "local")  # local | preview | staging
BUILD = os.environ.get("CANARY_BUILD", "TODO: commit SHA under test")
MR_URL = os.environ.get("CANARY_MR_URL", "")  # used as the video fallback link if Jira rejects the video
BASE_URL = os.environ.get("CANARY_BASE_URL", "http://localhost:3006")
# One folder per run, so a rerun never picks up an earlier run's video or screenshots.
# CANARY_* lets the cdo agent rerun this same script against preview and staging.
OUT_DIR = os.environ.get("CANARY_OUT_DIR") or os.path.join(
    _REPO_ROOT, "tmp-artifacts", "verify-fix-live", TICKET, STAGE, datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
```

In `Backend_Test/lib/validation_results.py`, add `import os` at the top and:
```python
def env_target(default_stage="local", default_dir="."):
    """Where and what to check, from CANARY_* variables (set by the cdo agent); defaults for a hand run."""
    return {
        "stage": os.environ.get("CANARY_STAGE", default_stage),
        "out_dir": os.environ.get("CANARY_OUT_DIR") or default_dir,
        "base_url": os.environ.get("CANARY_BASE_URL", ""),
        "mr_url": os.environ.get("CANARY_MR_URL", ""),
        "build": os.environ.get("CANARY_BUILD", ""),
    }
```

Add one line to the README's "Before investigating or testing a ticket" area (or the `post_validation` section): `Checks can take their target from CANARY_STAGE / CANARY_BASE_URL / CANARY_OUT_DIR / CANARY_MR_URL / CANARY_BUILD (the template and lib/validation_results.env_target do); the cdo agent uses this to rerun a check on preview and staging.`

- [ ] **Step 5: Run the full suite (no .env present)**

Run: `../../Frontend_Test/.venv/bin/python -m pytest -q -p no:cacheprovider` and the backend tests the same way from `Backend_Test/`.
Expected: all pass; live tests skipped.

- [ ] **Step 6: Commit (local; MR is opened at the end after a Qodo review and the user's OK)**

```bash
git add templates/verify_fix_live_template.py Backend_Test/lib/validation_results.py tests/test_template_env.py Backend_Test/tests/test_validation_results.py README.md
git commit -m "MES-000: Let canary checks take their target from CANARY_* variables" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: Validation settings (cdo agent)

**Files:**
- Modify: `cdo_agent/config.py`
- Modify: `config/settings.yaml`
- Modify: `tests/conftest.py` (make_config gets `validation`)
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `Config.validation: ValidationSettings` (frozen dataclass) with `canary_root: Path`, `projects: dict[str, dict]` (each `{"path": str, "preview_marker": str|None, "preview_hosts": tuple[str, ...], "staging_job": str, "staging_url": str}`), `max_wait_hours: float`, `check_timeout_minutes: int`; `ATTENTION_MODES` unchanged; `attention` may contain `validation_report`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_config.py`:
```python
def test_validation_settings_load_with_real_project_values(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    cfg = load_config(_root(tmp_path))
    v = cfg.validation
    assert v.projects["hydra"]["path"] == "example/group/app"
    assert v.projects["hydra"]["preview_marker"] == "Airbot Preview"
    assert v.projects["messaging"]["preview_marker"] is None          # backend: no preview stage
    assert v.projects["messaging"]["staging_job"] == "deploy-staging: [us-west-2, pdx]"
    assert v.max_wait_hours == 48 and v.check_timeout_minutes == 15
    assert cfg.attention.get("validation_report", "always_ask") == "always_ask"
```

- [ ] **Step 2: Run to verify it fails**

Run: `.venv/bin/python -m pytest -q tests/test_config.py -k validation`
Expected: FAIL (`Config` has no `validation`).

- [ ] **Step 3: Implement**

`config/settings.yaml`, append:
```yaml
validation:                       # Phase 3: rerun the person's canary check on preview and staging
  canary_root: ~/Documents/Messaging-dev/Frontend_Test
  max_wait_hours: 48              # tell the person if an MR, pipeline or staging deploy takes longer
  check_timeout_minutes: 15
  projects:
    hydra:
      path: example/group/app
      preview_marker: Airbot Preview          # MR comment that holds the preview URL
      preview_hosts: ['^[a-z0-9-]+--preview\.example\.com$']
      staging_job: 'deploy-aw-web-staging: [/storefront]'
      staging_url: https://app.example.com
    messaging:
      path: example/group/service
      preview_marker: null                    # backend: no preview, straight to staging
      preview_hosts: []
      staging_job: 'deploy-staging: [us-west-2, pdx]'
      staging_url: ''
```

`cdo_agent/config.py`: add near the top
```python
@dataclass(frozen=True)
class ValidationSettings:
    canary_root: Path
    projects: dict
    max_wait_hours: float = 48
    check_timeout_minutes: int = 15
```
add the field after `max_parallel` in `Config`:
```python
    validation: ValidationSettings = field(default_factory=lambda: ValidationSettings(canary_root=Path("."), projects={}))
```
and in `load_config`, before `return Config(`:
```python
    v = settings.get("validation") or {}
    validation = ValidationSettings(
        canary_root=Path(os.path.expanduser(str(v.get("canary_root", "~/Documents")))),
        projects={str(name): {"path": str(p["path"]), "preview_marker": p.get("preview_marker"),
                              "preview_hosts": tuple(p.get("preview_hosts") or ()),
                              "staging_job": str(p.get("staging_job", "")), "staging_url": str(p.get("staging_url") or "")}
                  for name, p in (v.get("projects") or {}).items()},
        max_wait_hours=float(v.get("max_wait_hours", 48)),
        check_timeout_minutes=int(v.get("check_timeout_minutes", 15)),
    )
```
pass `validation=validation,` into `Config(...)`.

`tests/conftest.py` make_config: no change needed (default factory).

- [ ] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add cdo_agent/config.py config/settings.yaml tests/test_config.py
git commit -m "Phase 3: validation settings with the real hydra and messaging values" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Read-only GitLab wrapper

**Files:**
- Create: `cdo_agent/gitlab.py`
- Create: `tests/test_gitlab.py`

**Interfaces:**
- Produces:
  - `glab_api(path: str) -> object` (runs `glab api <path>`, returns parsed JSON; raises `GitlabError`)
  - `find_mr(api, project_path: str, key: str) -> dict | None` → `{"iid", "web_url", "state", "sha", "merge_commit_sha", "pipeline": str|None}`
  - `get_mr(api, project_path, iid) -> dict` (same keys)
  - `preview_url(api, project_path, iid, marker, allowed_hosts) -> tuple[str | None, bool]` (url, trusted)
  - `staging_status(api, project_path, sha, job_name) -> str` one of `"success"`, `"running"`, `"failed"`, `"missing"`
  - `api` is any callable `api(path) -> object`; tests pass a fake.

- [ ] **Step 1: Write the failing tests** (`tests/test_gitlab.py`)

```python
from cdo_agent import gitlab


def fake_api(routes):
    calls = []

    def api(path):
        calls.append(path)
        for prefix, value in routes.items():
            if path.startswith(prefix):
                return value
        raise AssertionError(f"unexpected GET {path}")
    api.calls = calls
    return api


P = "qualityhub%2Fshared%2Fhydra"
MR = {"iid": 7, "web_url": "https://ci.example.com/mr/7", "state": "opened", "sha": "abc",
      "merge_commit_sha": None, "title": "fix: [MES-1234] thing", "source_branch": "fix/MES-1234-x",
      "head_pipeline": {"status": "success"}}


def test_find_mr_matches_the_key_in_title_or_branch_and_reads_the_pipeline():
    api = fake_api({f"projects/{P}/merge_requests?": [{"iid": 9, "title": "other MES-12345", "source_branch": "x"},
                                                        {"iid": 7, "title": MR["title"], "source_branch": MR["source_branch"]}],
                    f"projects/{P}/merge_requests/7": MR})
    mr = gitlab.find_mr(api, "example/group/app", "MES-1234")
    assert mr == {"iid": 7, "web_url": MR["web_url"], "state": "opened", "sha": "abc",
                  "merge_commit_sha": None, "pipeline": "success"}


def test_find_mr_returns_none_without_a_match():
    api = fake_api({f"projects/{P}/merge_requests?": [{"iid": 9, "title": "MES-12345", "source_branch": "x"}]})
    assert gitlab.find_mr(api, "example/group/app", "MES-1234") is None


def test_preview_url_is_trusted_only_for_allowed_hosts():
    notes = [{"body": "🤖 Airbot Preview\n- https://evil.example.com/login"},
             {"body": "🤖 Airbot Preview\n- https://fix-x--hubspot-cti.netlify.app\n- https://fix-x--preview.example.com"}]
    api = fake_api({f"projects/{P}/merge_requests/7/notes": notes})
    allowed = (r"^[a-z0-9-]+--preview\.example\.com$",)
    assert gitlab.preview_url(api, "example/group/app", 7, "Airbot Preview", allowed) == (
        "https://fix-x--preview.example.com", True)
    api2 = fake_api({f"projects/{P}/merge_requests/7/notes": notes[:1]})
    assert gitlab.preview_url(api2, "example/group/app", 7, "Airbot Preview", allowed) == (
        "https://evil.example.com/login", False)
    api3 = fake_api({f"projects/{P}/merge_requests/7/notes": []})
    assert gitlab.preview_url(api3, "example/group/app", 7, "Airbot Preview", allowed) == (None, False)


def test_staging_status_reads_the_named_job_on_the_merge_commit_pipeline():
    job = "deploy-aw-web-staging: [/storefront]"
    api = fake_api({f"projects/{P}/pipelines?sha=m1": [{"id": 5}],
                    f"projects/{P}/pipelines/5/jobs": [{"name": "deploy-aw-web-preview", "status": "success"},
                                                       {"name": job, "status": "waiting_for_resource"}]})
    assert gitlab.staging_status(api, "example/group/app", "m1", job) == "running"
    for status, expected in (("success", "success"), ("failed", "failed"), ("canceled", "failed")):
        api = fake_api({f"projects/{P}/pipelines?sha=m1": [{"id": 5}],
                        f"projects/{P}/pipelines/5/jobs": [{"name": job, "status": status}]})
        assert gitlab.staging_status(api, "example/group/app", "m1", job) == expected
    api = fake_api({f"projects/{P}/pipelines?sha=m1": []})
    assert gitlab.staging_status(api, "example/group/app", "m1", job) == "missing"


def test_only_get_paths_are_ever_requested():
    api = fake_api({f"projects/{P}/merge_requests?": []})
    gitlab.find_mr(api, "example/group/app", "MES-1")
    assert all(not c.startswith("-X") for c in api.calls)
```

- [ ] **Step 2: Run to verify they fail**

Run: `.venv/bin/python -m pytest -q tests/test_gitlab.py`
Expected: FAIL (`No module named cdo_agent.gitlab`).

- [ ] **Step 3: Implement** (`cdo_agent/gitlab.py`)

```python
"""Read-only GitLab access for Phase 3, through the already-authenticated `glab` CLI. No write calls exist here."""

from __future__ import annotations

import json
import re
import subprocess
from urllib.parse import quote, urlparse


class GitlabError(Exception):
    pass


def glab_api(path: str) -> object:
    r = subprocess.run(["glab", "api", path], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise GitlabError(f"glab api {path}: {(r.stderr or r.stdout).strip()[:300]}")
    return json.loads(r.stdout or "null")


def _p(project_path: str) -> str:
    return quote(project_path, safe="")


def _mr_summary(mr: dict) -> dict:
    return {"iid": mr["iid"], "web_url": mr.get("web_url", ""), "state": mr.get("state", ""), "sha": mr.get("sha"),
            "merge_commit_sha": mr.get("merge_commit_sha") or mr.get("squash_commit_sha"),
            "pipeline": (mr.get("head_pipeline") or {}).get("status")}


def get_mr(api, project_path: str, iid: int) -> dict:
    return _mr_summary(api(f"projects/{_p(project_path)}/merge_requests/{iid}"))


def find_mr(api, project_path: str, key: str) -> dict | None:
    """Newest MR whose title or source branch contains the key as a whole word (MES-1234, not MES-12345)."""
    word = re.compile(rf"(?<![A-Z0-9-]){re.escape(key)}(?!\d)", re.IGNORECASE)
    mrs = api(f"projects/{_p(project_path)}/merge_requests?search={quote(key)}&in=title,source_branch"
              f"&state=all&order_by=updated_at&sort=desc&per_page=20") or []
    for mr in mrs:
        if word.search(mr.get("title", "")) or word.search(mr.get("source_branch", "")):
            return get_mr(api, project_path, mr["iid"])
    return None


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
            host = urlparse(url).hostname or ""
            if any(re.match(pat, host) for pat in allowed_hosts):
                return url.rstrip(".,"), True
            first_untrusted = first_untrusted or url.rstrip(".,")
    return first_untrusted, False


def staging_status(api, project_path: str, sha: str, job_name: str) -> str:
    pipelines = api(f"projects/{_p(project_path)}/pipelines?sha={sha}&per_page=5") or []
    for pl in pipelines:
        for job in api(f"projects/{_p(project_path)}/pipelines/{pl['id']}/jobs?per_page=100") or []:
            if job.get("name") == job_name:
                s = job.get("status")
                if s == "success":
                    return "success"
                if s in ("failed", "canceled"):
                    return "failed"
                return "running"
    return "missing"
```

- [ ] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest -q tests/test_gitlab.py` then the full suite.
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add cdo_agent/gitlab.py tests/test_gitlab.py
git commit -m "Phase 3: read-only GitLab wrapper (MR, pipeline, trusted preview URL, staging job)" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Run checks and the canary report tool

**Files:**
- Create: `cdo_agent/validation.py`
- Create: `tests/test_validation.py`

**Interfaces:**
- Consumes: `ValidationSettings.canary_root` (Task 2).
- Produces:
  - `parse_check(spec: str) -> tuple[str, str]` (`("frontend", path)` / `("backend", module)`; raises `ValueError`)
  - `CheckRun` dataclass: `results: Path | None`, `code: int`, `tail: str`; property `ok` (`results is not None and code == 0`)
  - `run_check(spec, *, canary_root, stage, base_url, out_dir, mr_url, build, timeout_s, run=subprocess.run) -> CheckRun`
  - `draft_report(results: Path, *, canary_root, run=subprocess.run) -> tuple[str, str]` (comment preview text, verdict line)
  - `post_report(results: Path, *, ticket, stage, approved_text, today: str, canary_root, run=subprocess.run) -> str` (posted comment URL or "")
  - `approval_line(ticket, stage, run_folder, approved_text, today) -> str`

- [ ] **Step 1: Write the failing tests** (`tests/test_validation.py`)

```python
import json
import subprocess
from pathlib import Path

import pytest

from cdo_agent import validation


class FakeRun:
    def __init__(self, write_results=True, code=0, out="", timeout=False):
        self.write_results, self.code, self.out, self.timeout, self.calls = write_results, code, out, timeout, []

    def __call__(self, cmd, cwd=None, env=None, capture_output=True, text=True, timeout=None):
        self.calls.append({"cmd": cmd, "cwd": cwd, "env": env, "timeout": timeout})
        if self.timeout:
            raise subprocess.TimeoutExpired(cmd, timeout)
        if self.write_results and env and env.get("CANARY_OUT_DIR"):
            Path(env["CANARY_OUT_DIR"]).mkdir(parents=True, exist_ok=True)
            (Path(env["CANARY_OUT_DIR"]) / "results.json").write_text(json.dumps({"ticket_key": "MES-1234"}))
        if "post_validation.py" in " ".join(map(str, cmd)):
            results = Path(cmd[2])
            (results.parent / "jira_comment_preview.md").write_text("Validation PASSED ✅\nAC table")
        return subprocess.CompletedProcess(cmd, self.code, stdout=self.out, stderr="")


def test_parse_check():
    assert validation.parse_check("frontend:tmp/checks/mes1234.py") == ("frontend", "tmp/checks/mes1234.py")
    assert validation.parse_check("backend:mes_1234_webhook") == ("backend", "mes_1234_webhook")
    for bad in ("", "frontend:", "playwright:x", "backend:../x", "frontend:/abs/path.py"):
        with pytest.raises(ValueError):
            validation.parse_check(bad)


def test_frontend_check_gets_the_target_in_canary_variables(tmp_path):
    run = FakeRun()
    r = validation.run_check("frontend:tmp/checks/a.py", canary_root=tmp_path, stage="preview",
                             base_url="https://x--preview.example.com", out_dir=tmp_path / "out",
                             mr_url="https://ci.example.com/mr/7", build="abc", timeout_s=60, run=run)
    c = run.calls[0]
    assert c["cmd"] == [str(tmp_path / ".venv/bin/python"), str(tmp_path / "tmp/checks/a.py")]
    assert c["cwd"] == str(tmp_path)
    assert c["env"]["CANARY_STAGE"] == "preview" and c["env"]["CANARY_BASE_URL"].startswith("https://x--")
    assert c["env"]["CANARY_OUT_DIR"] == str(tmp_path / "out") and c["env"]["CANARY_BUILD"] == "abc"
    assert r.ok and r.results == tmp_path / "out" / "results.json"


def test_backend_check_runs_as_a_module_from_the_api_canary(tmp_path):
    run = FakeRun()
    validation.run_check("backend:mes_1234_webhook", canary_root=tmp_path, stage="staging", base_url="",
                         out_dir=tmp_path / "out", mr_url="", build="", timeout_s=60, run=run)
    c = run.calls[0]
    assert c["cmd"] == [str(tmp_path / ".venv/bin/python"), "-m", "checks.mes_1234_webhook"]
    assert c["cwd"] == str(tmp_path / "Backend_Test")


def test_failures_are_never_ok(tmp_path):
    for run in (FakeRun(code=1), FakeRun(write_results=False), FakeRun(timeout=True)):
        r = validation.run_check("backend:x", canary_root=tmp_path, stage="staging", base_url="",
                                 out_dir=tmp_path / f"o{id(run)}", mr_url="", build="", timeout_s=1, run=run)
        assert not r.ok
    r = validation.run_check("backend:x", canary_root=tmp_path, stage="staging", base_url="",
                             out_dir=tmp_path / "t", mr_url="", build="", timeout_s=1, run=FakeRun(timeout=True))
    assert "timed out" in r.tail


def test_draft_report_returns_the_preview_and_verdict(tmp_path):
    results = tmp_path / "staging" / "20261006-120000" / "results.json"
    results.parent.mkdir(parents=True)
    results.write_text("{}")
    text, verdict = validation.draft_report(results, canary_root=tmp_path, run=FakeRun())
    assert verdict == "Validation PASSED ✅" and "AC table" in text


def test_post_report_writes_the_approval_line_then_posts(tmp_path):
    results = tmp_path / "staging" / "20261006-120000" / "results.json"
    results.parent.mkdir(parents=True)
    results.write_text("{}")
    run = FakeRun(out="Posted Validation PASSED ✅ to MES-1234: https://jira.example/browse/MES-1234?focusedCommentId=42\n")
    url = validation.post_report(results, ticket="MES-1234", stage="staging", approved_text="approve",
                                 today="2026-10-06", canary_root=tmp_path, run=run)
    progress = (tmp_path / "staging" / "progress.md").read_text()
    assert 'APPROVED-POST MES-1234 staging 20261006-120000 -- user said "approve" (2026-10-06)' in progress
    assert run.calls[-1]["cmd"][-1] == "--post"
    assert url == "https://jira.example/browse/MES-1234?focusedCommentId=42"


def test_post_report_raises_when_the_tool_refuses(tmp_path):
    results = tmp_path / "staging" / "r" / "results.json"
    results.parent.mkdir(parents=True)
    results.write_text("{}")
    with pytest.raises(RuntimeError, match="post_validation"):
        validation.post_report(results, ticket="MES-1", stage="staging", approved_text="approve", today="2026-10-06",
                               canary_root=tmp_path, run=FakeRun(code=2, out="Cannot post"))
```

- [ ] **Step 2: Run to verify they fail**

Run: `.venv/bin/python -m pytest -q tests/test_validation.py`
Expected: FAIL (`No module named cdo_agent.validation`).

- [ ] **Step 3: Implement** (`cdo_agent/validation.py`)

```python
"""Run the person's canary check against a target, and the canary's own report tool. No Claude calls."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

_SPEC = re.compile(r"^(frontend):([A-Za-z0-9_./-]+\.py)$|^(backend):([A-Za-z0-9_.]+)$")


def parse_check(spec: str) -> tuple[str, str]:
    m = _SPEC.match((spec or "").strip())
    if not m or ".." in spec or spec.split(":", 1)[1].startswith("/"):
        raise ValueError(f"check must be frontend:<path.py> or backend:<module>, got {spec!r}")
    return ("frontend", m.group(2)) if m.group(1) else ("backend", m.group(4))


@dataclass
class CheckRun:
    results: Path | None
    code: int
    tail: str

    @property
    def ok(self) -> bool:
        return self.results is not None and self.code == 0


def _python(canary_root: Path) -> str:
    return str(Path(canary_root) / ".venv" / "bin" / "python")


def run_check(spec: str, *, canary_root, stage: str, base_url: str, out_dir, mr_url: str, build: str,
              timeout_s: int, run=subprocess.run) -> CheckRun:
    kind, target = parse_check(spec)
    root, out = Path(canary_root), Path(out_dir)
    if kind == "frontend":
        cmd, cwd = [_python(root), str(root / target)], str(root)
    else:
        cmd, cwd = [_python(root), "-m", f"checks.{target}"], str(root / "Backend_Test")
    env = {**os.environ, "CANARY_STAGE": stage, "CANARY_BASE_URL": base_url, "CANARY_OUT_DIR": str(out),
           "CANARY_MR_URL": mr_url, "CANARY_BUILD": build}
    try:
        r = run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return CheckRun(None, -1, f"timed out after {timeout_s // 60 or 1} min")
    tail = "\n".join(((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-15:])
    results = out / "results.json"
    return CheckRun(results if results.is_file() else None, r.returncode, tail)


def draft_report(results: Path, *, canary_root, run=subprocess.run) -> tuple[str, str]:
    root = Path(canary_root)
    r = run([_python(root), "scripts/post_validation.py", str(results)], cwd=str(root), capture_output=True,
            text=True, timeout=300)
    preview = Path(results).parent / "jira_comment_preview.md"
    if r.returncode != 0 or not preview.is_file():
        raise RuntimeError(f"post_validation draft failed: {(r.stdout or '')[-300:]}")
    text = preview.read_text()
    return text, (text.strip().splitlines() or [""])[0]


def approval_line(ticket: str, stage: str, run_folder: str, approved_text: str, today: str) -> str:
    words = " ".join(approved_text.split()).replace('"', "'")
    return f'APPROVED-POST {ticket} {stage} {run_folder} -- user said "{words}" ({today})'


def post_report(results: Path, *, ticket: str, stage: str, approved_text: str, today: str, canary_root,
                run=subprocess.run) -> str:
    """Record the approval where the canary's guard looks for it, then post through the canary's tool."""
    results = Path(results)
    stage_folder = results.parent.parent
    with open(stage_folder / "progress.md", "a") as fh:
        fh.write(approval_line(ticket, stage, results.parent.name, approved_text, today) + "\n")
    root = Path(canary_root)
    r = run([_python(root), "scripts/post_validation.py", str(results), "--post"], cwd=str(root),
            capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        raise RuntimeError(f"post_validation --post failed: {((r.stdout or '') + (r.stderr or ''))[-300:]}")
    m = re.search(r"https://\S+focusedCommentId=\d+", r.stdout or "")
    return m.group(0) if m else ""
```

- [ ] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest -q tests/test_validation.py` then the full suite.
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add cdo_agent/validation.py tests/test_validation.py
git commit -m "Phase 3: run canary checks and the canary report tool" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: Watching tickets: state, --watch, check: reply, automatic entry

**Files:**
- Modify: `cdo_agent/state.py` (TicketState gets `watch: dict`)
- Modify: `cdo_agent/gate1.py` (add `parse_check_reply`)
- Modify: `cdo_agent/runner.py` (`main` gets `--watch`/`--check`/`--repo`; `STEPS["gate1_done"]`, `STEPS["gate1_done_dry_run"]` → `step_enter_watch`)
- Test: `tests/test_runner.py`, `tests/test_gate1.py`

**Interfaces:**
- Consumes: `validation.parse_check` (Task 4).
- Produces:
  - `TicketState.watch: dict` keys: `since` (iso), `check` (spec or None), `repo` (name or None), `mr` (dict or None), `told` (list of note ids already sent), `runs` (dict stage → run folder), `failed` (bool for the current review)
  - `gate1.parse_check_reply(text) -> str | None` (spec after `check:`)
  - `runner.step_enter_watch(ctx, st)`: from `gate1_done*` with `needs_code_fix` → `watching`; otherwise leaves the ticket.
  - CLI: `runner --watch KEY --check SPEC [--repo NAME] [--dry-run]`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_gate1.py`:
```python
def test_parse_check_reply():
    from cdo_agent.gate1 import parse_check_reply
    assert parse_check_reply("check: backend:mes_1234_webhook") == "backend:mes_1234_webhook"
    assert parse_check_reply("Check:frontend:tmp/checks/a.py ") == "frontend:tmp/checks/a.py"
    assert parse_check_reply("check this please") is None
```

Append to `tests/test_runner.py`:
```python
def test_watch_cli_queues_a_ticket_with_its_check(tmp_path, monkeypatch, cfg):
    store = StateStore(cfg.state_dir)
    monkeypatch.setattr(runner, "load_config", lambda root: cfg)
    monkeypatch.setattr(runner, "StateStore", lambda path: store)
    assert runner.main(["--watch", "MES-1234", "--check", "backend:mes_1234_webhook", "--repo", "messaging"]) == 0
    st = store.load("MES-1234")
    assert st.step == "watching" and st.watch["check"] == "backend:mes_1234_webhook" and st.watch["repo"] == "messaging"
    assert runner.main(["--watch", "MES-1234", "--check", "nonsense"]) == 2


def test_an_approved_fix_ticket_starts_watching_and_others_do_not(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="gate1_done", ticket_type="bug", needs_code_fix=True))
    store.save(TicketState("MES-2", step="gate1_done", ticket_type="question", needs_code_fix=False))
    run_once(_ctx(cfg, store))
    assert store.load("MES-1").step == "watching" and store.load("MES-1").watch["check"] is None
    assert store.load("MES-2").step == "gate1_done"
```

- [ ] **Step 2: Run to verify they fail**

Run: `.venv/bin/python -m pytest -q tests/test_gate1.py tests/test_runner.py -k "check_reply or watch"`
Expected: FAIL.

- [ ] **Step 3: Implement**

`cdo_agent/state.py` TicketState, after `plan_ok`:
```python
    watch: dict = field(default_factory=dict)  # Phase 3: check, repo, mr, since, told, runs, failed
```

`cdo_agent/gate1.py`, add:
```python
_CHECK = re.compile(r"^check\s*:\s*(\S+)\s*$", re.IGNORECASE)


def parse_check_reply(text: str) -> str | None:
    m = _CHECK.match((text or "").strip())
    return m.group(1) if m else None
```

`cdo_agent/runner.py`:
```python
def _start_watch(st: TicketState, now: datetime, check: str | None = None, repo: str | None = None) -> None:
    st.watch = {"since": now.isoformat(), "check": check, "repo": repo, "mr": None, "told": [], "runs": {},
                "failed": False}
    st.step = "watching"
    st.log(f"watching for the fix MR (check: {check or 'not set'})", now)


def step_enter_watch(ctx: Ctx, st: TicketState) -> None:
    if st.needs_code_fix and not st.watch:
        _start_watch(st, ctx.now)
```
Add to `STEPS`: `"gate1_done": step_enter_watch, "gate1_done_dry_run": step_enter_watch`.

In `main`, add arguments and handling (before the `--add` branch uses `key`):
```python
    parser.add_argument("--watch", metavar="KEY", help="validate this ticket's fix on preview and staging")
    parser.add_argument("--check", metavar="SPEC", help="frontend:<path.py> or backend:<module> (with --watch)")
    parser.add_argument("--repo", metavar="NAME", help="project name from settings validation.projects (with --watch)")
```
and inside the lock, before the `if args.add is not None:` block:
```python
            if args.watch is not None:
                wkey = args.watch.strip().upper()
                if not KEY_RE.match(wkey):
                    print(f"Error: {args.watch!r} is not a Jira key like MES-123.", file=sys.stderr)
                    return 2
                try:
                    validation.parse_check(args.check or "")
                except ValueError as e:
                    print(f"Error: {e}", file=sys.stderr)
                    return 2
                st = store.load(wkey) or TicketState(wkey, source="manual")
                _start_watch(st, now, check=args.check.strip(), repo=args.repo)
                store.save(st)
                print(f"{wkey} is watched; the next run looks for its MR.")
                return 0
```
Import `validation` at the top: `from cdo_agent import ..., validation`.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass (existing gate1 tests still see `gate1_done` right after approve, because `step_enter_watch` runs on the next run).

- [ ] **Step 5: Commit**

```bash
git add cdo_agent/state.py cdo_agent/gate1.py cdo_agent/runner.py tests/test_gate1.py tests/test_runner.py
git commit -m "Phase 3: watch tickets by hand (--watch) or after an approved fix; check: reply" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: Runner steps for preview and staging validation

**Files:**
- Create: `cdo_agent/phase3.py` (the step functions, to keep `runner.py` from growing further)
- Modify: `cdo_agent/runner.py` (register the steps; `Ctx` gets `gitlab_api` and `run_proc` for injection)
- Create: `tests/test_phase3.py`

**Interfaces:**
- Consumes: Task 2 settings, Task 3 `gitlab.*`, Task 4 `validation.*`, Task 5 `TicketState.watch`, `gate1.parse_check_reply`, runner `Ctx.dm`, `gate1.latest_decision`, `gate1.unrecognised_replies`, `gate1.draft_messages`.
- Produces: steps `watching`, `waiting_preview`, `preview_review`, `waiting_staging`, `staging_review`, `validated` (terminal). `Ctx.gitlab_api: Callable = gitlab.glab_api`, `Ctx.run_proc: Callable = subprocess.run`.

Behaviour (spec "Flow" and "Stop rules"):
- Every message goes to the ticket's thread; if the ticket has none (hand-watched), the first message opens one with a header `:test_tube: *KEY* validation`.
- `_tell_once(ctx, st, note_id, text)`: sends `text` only if `note_id` not in `st.watch["told"]`.
- `watching`: read `check:` replies; no check → `_tell_once("ask_check", ...)`. With a check: find the MR in `watch["repo"]`'s project, or across all configured projects. None and older than `max_wait_hours` → `_tell_once("no_mr", ...)`. Found → store `mr`, `project`; next step `waiting_preview` if the project has a `preview_marker`, else `waiting_staging`.
- `waiting_preview`: refresh the MR. Merged → `_tell_once("preview_missed")`, go to `waiting_staging`. Pipeline `failed` → `_tell_once("pipeline_failed_<sha>")`. Pipeline `success` → `preview_url`; untrusted → `_tell_once("untrusted_<url>")` with the URL and "add the host to validation.preview_hosts or reply `skip`"; trusted → `_run_stage(ctx, st, "preview", url)`. Over `max_wait_hours` since `since` → `_tell_once("preview_wait")`, go to `waiting_staging`. A `skip` reply in the thread moves to `waiting_staging`.
- `waiting_staging`: refresh the MR; not merged → wait. Merged → `staging_status` on `merge_commit_sha`: `success` → `_run_stage(ctx, st, "staging", project staging_url)`; `failed` → `_tell_once("staging_failed")`; `running`/`missing` over `max_wait_hours` since merge was first seen → `_tell_once("staging_wait")`.
- `_run_stage`: out_dir = `store.dir(KEY)/validation/<stage>/<YYYYmmdd-HHMMSS>`; `run_check(...)`; failed → post "❌ <stage> check failed" + tail, `watch["failed"]=True`, step `<stage>_review`. Passed → `draft_report` → post header `Validation report (<stage>): <verdict>` and the draft via `draft_messages`; `watch["failed"]=False`; record `runs[stage]`; step `<stage>_review`; set `gate1.last_seen_ts` to the last message ts. Then, if `attention.validation_report` is `ask_when_unsure` or `just_tell_me` and the verdict starts with `Validation PASSED`, publish immediately (see review).
- `<stage>_review`: `latest_decision` after `last_seen_ts`. None → hint once per message (unrecognised replies). `skip` → next stage (`waiting_staging` or `validated`). `change:` → rerun `_run_stage`. `approve` on a failed run → reply "This run failed, so there is nothing to post. Reply `change: rerun` or `skip`." `approve` on a passing run → dry run: "Approved, but nothing was posted to Jira." ; live: `post_report(...)` → "Posted the <stage> validation report: <url>"; then next stage.
- `stop CDO` already stops everything before steps run. Errors raise and use the existing failure counting.

- [ ] **Step 1: Write the failing tests** (`tests/test_phase3.py`)

```python
import json
import subprocess
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from cdo_agent.config import ValidationSettings
from cdo_agent.runner import Ctx, run_once
from cdo_agent.state import StateStore, TicketState
from tests.test_runner import NOW, FakeClaude, FakeJira, FakeSlack, _seed

HYDRA = {"path": "example/group/app", "preview_marker": "Airbot Preview",
         "preview_hosts": (r"^[a-z0-9-]+--preview\.example\.com$",),
         "staging_job": "deploy-aw-web-staging: [/storefront]", "staging_url": "https://app.example.com"}
MESSAGING = {"path": "example/group/service", "preview_marker": None, "preview_hosts": (),
             "staging_job": "deploy-staging: [us-west-2, pdx]", "staging_url": ""}


class FakeGitlab:
    def __init__(self):
        self.mr = {"iid": 7, "web_url": "https://ci.example.com/mr/7", "state": "opened", "sha": "abc",
                   "merge_commit_sha": None, "head_pipeline": {"status": "running"},
                   "title": "fix: [MES-1] x", "source_branch": "fix/MES-1"}
        self.notes = []
        self.staging = "running"

    def __call__(self, path):
        if "/merge_requests?" in path:
            return [{"iid": 7, "title": self.mr["title"], "source_branch": self.mr["source_branch"]}]
        if path.endswith("/merge_requests/7"):
            return self.mr
        if "/notes" in path:
            return self.notes
        if "/pipelines?sha=" in path:
            return [{"id": 5}]
        if "/pipelines/5/jobs" in path:
            return [{"name": "deploy-aw-web-staging: [/storefront]", "status": self.staging},
                    {"name": "deploy-staging: [us-west-2, pdx]", "status": self.staging}]
        raise AssertionError(path)


class FakeProc:
    def __init__(self, passed=True):
        self.passed, self.calls = passed, []

    def __call__(self, cmd, cwd=None, env=None, capture_output=True, text=True, timeout=None):
        self.calls.append(cmd)
        joined = " ".join(map(str, cmd))
        if "post_validation.py" in joined:
            results = Path(cmd[2])
            (results.parent / "jira_comment_preview.md").write_text(
                ("Validation PASSED ✅" if self.passed else "Validation FAILED ❌") + "\nAC table")
            out = "Posted: https://jira.example/browse/MES-1?focusedCommentId=42" if cmd[-1] == "--post" else ""
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
        out_dir = Path(env["CANARY_OUT_DIR"])
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "results.json").write_text(json.dumps({"ticket_key": "MES-1"}))
        return subprocess.CompletedProcess(cmd, 0 if self.passed else 1, stdout="done", stderr="")


def _cfg(cfg, **attention):
    v = ValidationSettings(canary_root=Path("/canary"), projects={"hydra": HYDRA, "messaging": MESSAGING},
                           max_wait_hours=48, check_timeout_minutes=15)
    return replace(cfg, validation=v, attention={"jira_comment": "always_ask", **attention})


def _ctx(cfg, store, gl, proc, slack=None, now=NOW, dry_run=False):
    c = Ctx(cfg=cfg, store=store, jira=FakeJira(), slack=slack or FakeSlack(), claude=FakeClaude(), now=now,
            dry_run=dry_run)
    c.gitlab_api, c.run_proc = gl, proc
    return c


def _watched(store, check="frontend:tmp/checks/a.py", repo="hydra"):
    st = TicketState("MES-1", step="watching")
    st.watch = {"since": NOW.isoformat(), "check": check, "repo": repo, "mr": None, "told": [], "runs": {},
                "failed": False}
    store.save(st)


def test_full_hydra_path_preview_then_staging_with_approvals(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(), FakeSlack()
    _seed(store)
    _watched(store)
    c = _cfg(cfg)
    run_once(_ctx(c, store, gl, proc, slack))
    assert store.load("MES-1").step == "waiting_preview"
    gl.mr["head_pipeline"] = {"status": "success"}
    gl.notes = [{"body": "🤖 Airbot Preview\n- https://fix-mes-1--preview.example.com"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    st = store.load("MES-1")
    assert st.step == "preview_review"
    env_call = [x for x in proc.calls if "tmp/checks/a.py" in " ".join(map(str, x))]
    assert env_call and any("Validation PASSED" in p[1] for p in slack.posts)
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    st = store.load("MES-1")
    assert st.step == "waiting_staging" and any(x[-1] == "--post" for x in proc.calls)
    assert 'APPROVED-POST MES-1 preview' in (cfg.state_dir / "MES-1" / "validation" / "preview" / "progress.md").read_text()
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=90)))
    assert store.load("MES-1").step == "staging_review"


def test_messaging_skips_preview(cfg):
    store, gl, proc = StateStore(cfg.state_dir), FakeGitlab(), FakeProc()
    _seed(store)
    _watched(store, check="backend:mes_1_webhook", repo="messaging")
    run_once(_ctx(_cfg(cfg), store, gl, proc))
    assert store.load("MES-1").step == "waiting_staging"


def test_untrusted_preview_host_never_runs_the_check(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(), FakeSlack()
    _seed(store)
    _watched(store)
    gl.mr["head_pipeline"] = {"status": "success"}
    gl.notes = [{"body": "🤖 Airbot Preview\n- https://evil.example.com/login"}]
    run_once(_ctx(_cfg(cfg), store, gl, proc, slack))
    run_once(_ctx(_cfg(cfg), store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    assert not [x for x in proc.calls if "tmp/checks" in " ".join(map(str, x))]
    assert len([p for p in slack.posts if "evil.example.com" in p[1]]) == 1


def test_no_check_asks_once_then_check_reply_is_used(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(), FakeSlack()
    _seed(store)
    _watched(store, check=None, repo=None)
    run_once(_ctx(_cfg(cfg), store, gl, proc, slack))
    run_once(_ctx(_cfg(cfg), store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    assert len([p for p in slack.posts if "check:" in p[1]]) == 1
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "check: backend:mes_1_webhook"}]
    run_once(_ctx(_cfg(cfg), store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    st = store.load("MES-1")
    assert st.watch["check"] == "backend:mes_1_webhook" and st.step in ("waiting_preview", "waiting_staging")


def test_a_failed_run_is_never_posted_even_on_approve_or_auto_settings(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(passed=False), FakeSlack()
    _seed(store)
    _watched(store, check="backend:mes_1_webhook", repo="messaging")
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    c = _cfg(cfg, validation_report="just_tell_me")
    run_once(_ctx(c, store, gl, proc, slack))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    assert store.load("MES-1").step == "staging_review"
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    assert not any(x[-1] == "--post" for x in proc.calls)
    assert any("nothing to post" in p[1] for p in slack.posts)


def test_dry_run_never_posts(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(), FakeSlack()
    _seed(store)
    _watched(store, check="backend:mes_1_webhook", repo="messaging")
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    c = _cfg(cfg)
    run_once(_ctx(c, store, gl, proc, slack, dry_run=True))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30), dry_run=True))
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60), dry_run=True))
    assert not any(x[-1] == "--post" for x in proc.calls)
    assert store.load("MES-1").step == "validated"


def test_just_tell_me_posts_a_passing_report_on_its_own(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(), FakeSlack()
    _seed(store)
    _watched(store, check="backend:mes_1_webhook", repo="messaging")
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    c = _cfg(cfg, validation_report="just_tell_me")
    run_once(_ctx(c, store, gl, proc, slack))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    assert any(x[-1] == "--post" for x in proc.calls) and store.load("MES-1").step == "validated"
```

- [ ] **Step 2: Run to verify they fail**

Run: `.venv/bin/python -m pytest -q tests/test_phase3.py`
Expected: FAIL (`Ctx` has no `gitlab_api`; steps unknown).

- [ ] **Step 3: Implement** (`cdo_agent/phase3.py`)

```python
"""Phase 3 steps: rerun the person's canary check on the MR preview and on staging, review, post. No Claude calls."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from cdo_agent import gate1, gitlab, validation


def _thread(ctx, st) -> tuple[str, str]:
    g = st.gate1
    if not g.get("ts"):
        ch, ts = ctx.dm(f":test_tube: *{st.key}* validation\n{ctx.url(st.key)}")
        g.update({"channel": ch, "ts": ts, "last_seen_ts": ts})
    return g["channel"], g["ts"]


def _say(ctx, st, text: str) -> str:
    _, ts = ctx.dm(text, _thread(ctx, st))
    return ts


def _tell_once(ctx, st, note_id: str, text: str) -> None:
    told = st.watch.setdefault("told", [])
    if note_id not in told:
        _say(ctx, st, text)
        told.append(note_id)


def _project(ctx, st) -> tuple[str, dict] | None:
    projects = ctx.cfg.validation.projects
    name = st.watch.get("project") or st.watch.get("repo")
    if name and name in projects:
        return name, projects[name]
    return None


def _replies(ctx, st):
    g = st.gate1
    if not g.get("ts"):
        return [], None
    replies = ctx.slack.replies(g["channel"], g["ts"])
    return replies, gate1.latest_decision(replies, ctx.slack_user_id, after_ts=g.get("last_seen_ts", g["ts"]))


def _overdue(ctx, since_iso: str | None) -> bool:
    return bool(since_iso) and ctx.now - datetime.fromisoformat(since_iso) > timedelta(hours=ctx.cfg.validation.max_wait_hours)


def step_watching(ctx, st) -> None:
    w = st.watch
    if not w.get("check"):
        replies, _ = _replies(ctx, st)
        for r in replies:
            if r.get("user") == ctx.slack_user_id and not r.get("bot_id"):
                spec = gate1.parse_check_reply(r.get("text", ""))
                if spec:
                    try:
                        validation.parse_check(spec)
                    except ValueError as e:
                        _say(ctx, st, f"{e}")
                        continue
                    w["check"] = spec
        if not w.get("check"):
            _tell_once(ctx, st, "ask_check", f"Which check proves the fix for {st.key}? Reply `check: frontend:<path.py>` "
                                             f"(a script in the Frontend Test) or `check: backend:<module>`.")
            return
    names = [w["repo"]] if w.get("repo") else list(ctx.cfg.validation.projects)
    for name in names:
        p = ctx.cfg.validation.projects.get(name)
        if not p:
            continue
        mr = gitlab.find_mr(ctx.gitlab_api, p["path"], st.key)
        if mr:
            w.update(mr=mr, project=name, stage_since=ctx.now.isoformat())
            st.step = "waiting_preview" if p.get("preview_marker") else "waiting_staging"
            _say(ctx, st, f"Found the fix MR: {mr['web_url']}. I'll check it on "
                          f"{'the preview, then ' if p.get('preview_marker') else ''}staging with `{w['check']}`.")
            return
    if _overdue(ctx, w.get("since")):
        _tell_once(ctx, st, "no_mr", f"No MR with {st.key} yet. I keep watching; reply `skip` in this thread to stop.")


def _skip_requested(ctx, st) -> bool:
    _, d = _replies(ctx, st)
    if d and d.action == "skip":
        st.gate1["last_seen_ts"] = d.ts
        return True
    return False


def step_waiting_preview(ctx, st) -> None:
    w = st.watch
    name, p = _project(ctx, st)
    if _skip_requested(ctx, st):
        st.step = "waiting_staging"
        return
    mr = gitlab.get_mr(ctx.gitlab_api, p["path"], w["mr"]["iid"])
    w["mr"] = mr
    if mr["state"] == "merged":
        _tell_once(ctx, st, "preview_missed", "The MR was merged before its preview was ready; I'll check staging.")
        st.step, w["stage_since"] = "waiting_staging", ctx.now.isoformat()
        return
    if mr["pipeline"] == "failed":
        _tell_once(ctx, st, f"pipeline_failed_{mr['sha']}", f"The MR pipeline failed ({mr['web_url']}); waiting for a new one.")
    elif mr["pipeline"] == "success":
        url, trusted = gitlab.preview_url(ctx.gitlab_api, p["path"], mr["iid"], p["preview_marker"], p["preview_hosts"])
        if url and not trusted:
            _tell_once(ctx, st, f"untrusted_{url}", f"The preview link {url} is not on the trusted list, so I did not log in. "
                                                    f"Add its host to validation.preview_hosts, or reply `skip`.")
        elif url:
            _run_stage(ctx, st, "preview", url)
            return
    if _overdue(ctx, w.get("stage_since")):
        _tell_once(ctx, st, "preview_wait", "The preview wasn't ready in time; I'll check staging after the merge.")
        st.step, w["stage_since"] = "waiting_staging", ctx.now.isoformat()


def step_waiting_staging(ctx, st) -> None:
    w = st.watch
    name, p = _project(ctx, st)
    if _skip_requested(ctx, st):
        st.step = "validated"
        return
    mr = gitlab.get_mr(ctx.gitlab_api, p["path"], w["mr"]["iid"])
    w["mr"] = mr
    if mr["state"] != "merged" or not mr.get("merge_commit_sha"):
        return
    w.setdefault("merged_seen", ctx.now.isoformat())
    status = gitlab.staging_status(ctx.gitlab_api, p["path"], mr["merge_commit_sha"], p["staging_job"])
    if status == "success":
        _run_stage(ctx, st, "staging", p.get("staging_url", ""))
    elif status == "failed":
        _tell_once(ctx, st, "staging_failed", f"The staging deploy for {mr['web_url']} failed; I'll wait for you.")
    elif _overdue(ctx, w["merged_seen"]):
        _tell_once(ctx, st, "staging_wait", "Staging hasn't deployed this merge yet; I keep watching.")


def _run_stage(ctx, st, stage: str, base_url: str) -> None:
    w, v = st.watch, ctx.cfg.validation
    out_dir = ctx.store.dir(st.key) / "validation" / stage / ctx.now.strftime("%Y%m%d-%H%M%S")
    run = validation.run_check(w["check"], canary_root=v.canary_root, stage=stage, base_url=base_url, out_dir=out_dir,
                               mr_url=w["mr"]["web_url"], build=w["mr"].get("sha") or "",
                               timeout_s=v.check_timeout_minutes * 60, run=ctx.run_proc)
    w.setdefault("runs", {})[stage] = str(out_dir)
    st.step = f"{stage}_review"
    if not run.ok:
        w["failed"] = True
        st.gate1["last_seen_ts"] = _say(ctx, st, f":x: The {stage} check failed.\n```{run.tail[-1500:]}```\n"
                                                  f"Reply `change: rerun` to run it again, or `skip`.")
        return
    w["failed"] = False
    text, verdict = validation.draft_report(run.results, canary_root=v.canary_root, run=ctx.run_proc)
    _say(ctx, st, f"*Validation report ({stage}):* {verdict}\nReply `approve` to post it to Jira, `change: rerun`, or `skip`.")
    ts = None
    for msg in gate1.draft_messages(text):
        ts = _say(ctx, st, msg.replace("Draft Jira comment", "Draft Jira validation report"))
    st.gate1["last_seen_ts"] = ts
    mode = ctx.cfg.attention.get("validation_report", "always_ask")
    if mode != "always_ask" and verdict.startswith("Validation PASSED"):
        _post(ctx, st, stage, approved_text=f"auto: {mode}")


def _next(stage: str) -> str:
    return "waiting_staging" if stage == "preview" else "validated"


def _post(ctx, st, stage: str, approved_text: str) -> None:
    w = st.watch
    if ctx.dry_run:
        _say(ctx, st, "Approved, but nothing was posted to Jira.")
    else:
        results = Path(w["runs"][stage]) / "results.json"
        url = validation.post_report(results, ticket=st.key, stage=stage, approved_text=approved_text,
                                     today=ctx.now.date().isoformat(), canary_root=ctx.cfg.validation.canary_root,
                                     run=ctx.run_proc)
        _say(ctx, st, f"Posted the {stage} validation report: {url or ctx.url(st.key)}")
    st.log(f"{stage} validation report done ({approved_text})", ctx.now)
    st.step = _next(stage)
    if st.step == "waiting_staging":
        w["stage_since"] = ctx.now.isoformat()


def _review(ctx, st, stage: str) -> None:
    replies, d = _replies(ctx, st)
    g = st.gate1
    if d is None:
        hinted = g.get("hinted_ts", g.get("last_seen_ts"))
        unknown = gate1.unrecognised_replies(replies, ctx.slack_user_id, after_ts=hinted)
        if unknown:
            _say(ctx, st, "I didn't act on that. Reply `approve` to post the report, `change: rerun`, or `skip`.")
            g["hinted_ts"] = unknown[-1]["ts"]
        return
    g["last_seen_ts"] = d.ts
    if d.action == "skip":
        st.step = _next(stage)
        _say(ctx, st, f"OK, no {stage} report.")
        return
    if d.action == "change":
        url = ctx.cfg.validation.projects[st.watch["project"]]["staging_url"] if stage == "staging" else None
        if stage == "preview":
            name, p = _project(ctx, st)
            url, _ = gitlab.preview_url(ctx.gitlab_api, p["path"], st.watch["mr"]["iid"], p["preview_marker"], p["preview_hosts"])
        _run_stage(ctx, st, stage, url or "")
        return
    if st.watch.get("failed"):
        _say(ctx, st, "This run failed, so there is nothing to post. Reply `change: rerun` or `skip`.")
        return
    _post(ctx, st, stage, approved_text=d.text)


def step_preview_review(ctx, st) -> None:
    _review(ctx, st, "preview")


def step_staging_review(ctx, st) -> None:
    _review(ctx, st, "staging")


STEPS = {"watching": step_watching, "waiting_preview": step_waiting_preview, "preview_review": step_preview_review,
         "waiting_staging": step_waiting_staging, "staging_review": step_staging_review}
```

In `cdo_agent/runner.py`:
- imports: `import subprocess`; `from cdo_agent import ..., gitlab, phase3`.
- `Ctx` fields (after `lock`): 
```python
    gitlab_api: Callable = field(default=gitlab.glab_api, repr=False)
    run_proc: Callable = field(default=subprocess.run, repr=False)
```
- after the `STEPS = {...}` dict: `STEPS.update(phase3.STEPS)`.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest -q tests/test_phase3.py` then the full suite.
Expected: all pass. If a test reveals a gap in the behaviour list above, fix the code (not the test) unless the test contradicts the spec.

- [ ] **Step 5: Commit**

```bash
git add cdo_agent/phase3.py cdo_agent/runner.py tests/test_phase3.py
git commit -m "Phase 3: preview and staging validation steps with review, stop rules and dry run" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 7: Setup check, docs and a live dry run

**Files:**
- Modify: `cdo_agent/doctor.py` (check `glab auth status` and `validation.canary_root/.venv/bin/python` exist)
- Modify: `README.md` (Phase 3 section)
- Test: `tests/test_runner.py` (none new; doctor has no tests today) — run the full suite

- [ ] **Step 1: doctor**

Add after the claude CLI check in `cdo_agent/doctor.py`:
```python
    check("glab login", lambda: "ok" if subprocess.run(["glab", "auth", "status"], capture_output=True).returncode == 0
          else (_ for _ in ()).throw(RuntimeError("run: glab auth login")))
    check("canary for validation", lambda: str(cfg.validation.canary_root) if
          (cfg.validation.canary_root / ".venv" / "bin" / "python").is_file()
          else (_ for _ in ()).throw(RuntimeError(f"no .venv in {cfg.validation.canary_root}")))
```
(import `subprocess` at the top if missing.)

- [ ] **Step 2: README**

Add a "Phase 3: validation" section:
```markdown
## Phase 3: validation on preview and staging

When a ticket's fix is in an MR, the agent reruns the check that proved the fix: on the MR preview (projects that have one) and on staging after merge. It posts the result and a draft Jira validation report in the ticket's thread; `approve` posts it through the canary's `post_validation.py`, `change: rerun` reruns, `skip` drops that stage. A failed run is never posted.

- Tickets join automatically after you approve the comment on a ticket that needs a code fix, or by hand:
  `.venv/bin/python -m cdo_agent.runner --watch MES-1234 --check backend:mes_1234_webhook --repo messaging`
- Check format: `frontend:<path to a script in the Frontend Test>` or `backend:<module in Backend_Test/checks>`. Checks read their target from `CANARY_*` variables (see the canary README).
- If no check is set, the agent asks once in the thread; reply `check: <spec>`.
- Only trusted preview hosts are tested (`validation.preview_hosts` in `config/settings.yaml`); anything else is reported, never logged into.
- `attention.validation_report` (profile) works like `jira_comment`; a failing report always waits for you.
```

- [ ] **Step 3: Full suite and doctor**

Run: `.venv/bin/python -m pytest -q && .venv/bin/python -m cdo_agent.doctor`
Expected: all tests pass; doctor prints OK for `glab login` and `canary for validation`.

- [ ] **Step 4: Commit**

```bash
git add cdo_agent/doctor.py README.md
git commit -m "Phase 3: setup checks and README" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

- [ ] **Step 5: Live dry run (manual, with the person)**

Pick one past ticket that has a backend check and a merged MR (ask the person which), then:
```bash
.venv/bin/python -m cdo_agent.runner --dry-run --watch <KEY> --check backend:<module> --repo messaging
.venv/bin/python -m cdo_agent.runner --dry-run   # finds the MR, sees it merged and deployed, runs the check
```
Expected: a thread in the review channel with the result and the draft report; `approve` answers "nothing was posted to Jira". Record the outcome in `ticket-notes/messaging-cdo-agent.md`.
