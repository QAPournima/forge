# messaging-cdo-agent Phase 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A scheduled local agent, reusable by any teammate, that picks up new MES Support and CDO tickets, classifies and investigates them, and posts the first Jira comment only after the person approves it in a Slack DM (Gate 1).

**Architecture:** A small Python runner (`python -m cdo_agent.runner`) runs every 30 minutes under launchd. It does all exact work itself: Jira/Slack polling, the rotation check, state, the budget, and reading approvals. It calls headless `claude -p` only for classify (Haiku), the 2-hourly Slack read (Haiku, via the claude.ai Slack connector) and investigation (Opus 5.5). Each ticket has a `state/<KEY>/` folder, which is the source of truth across runs. Each run moves every ticket one step forward, then exits.

**Tech Stack:** Python 3.11+ (3.14 on the author's Mac), `requests`, `PyYAML`, `python-dotenv`, `pytest`; Claude Code CLI 2.1+ (`--effort`, `--max-budget-usd`, `--allowedTools`, `--add-dir`); macOS launchd.

## Global Constraints

- Production is read-only. The investigation tool list contains no write tools for Jira, Slack, GitLab or Datadog.
- Nothing is posted to Jira or any team Slack channel in Phase 1, except the Gate 1 comment after the person's `approve` reply. All agent messages go to the person's own DM.
- An approval counts only when it is read from the Slack thread in the same run, and only from the person's own Slack user id.
- The cost cap is enforced by the runner: `daily_cap_usd: 20`. Bands: under 50% normal; 50–75% Opus effort one level lower; 75–90% no new investigations; over 90% no Claude calls. Gate replies always keep working.
- Models: classify and slack_intake `claude-haiku-4-5-20251001`; investigate `claude-opus-5-5` effort `high`; rework `claude-opus-5-5` effort `medium`.
- Slack channel read every `slack_interval_hours: 2`. Jira every run (30 min).
- Pickup: Support Tickets always; CDO tickets only while the person is in the CDO Slack group. Both only when unassigned or assigned to the person, created since the last run, and not in a done status.
- The first run sets a baseline (now) and picks up nothing. Existing tickets are added with `--add KEY`.
- No personal ids or names in code. Everything personal is in `config/profile.yaml` (gitignored) and `.env` (gitignored). Slack user id and Jira account id are looked up and cached in `state/_meta.json`.
- `--dry-run` uses `state-dry-run/`, still sends DMs to the person, and never writes to Jira.
- Phase 1 investigation is read-only: ticket, Jira/Confluence reads, Datadog read tools, local code. Staging reproduction comes with Phase 2's Chrome run.

---

## File structure

```
messaging-cdo-agent/
  .gitignore                      # .env, config/profile.yaml, state/, state-dry-run/, .venv/, __pycache__/
  .env.example
  requirements.txt
  pyproject.toml                  # pytest config only
  install.sh                      # venv, config copies, doctor, launchd install/uninstall
  README.md
  config/settings.yaml            # shared, committed
  config/profile.example.yaml     # copied to profile.yaml by install.sh
  skills/investigate-ticket/SKILL.md
  cdo_agent/
    __init__.py
    config.py         # load_config() -> Config
    state.py          # TicketState, StateStore (+ lock)
    jira.py           # JiraClient, assignee_id(), issue_brief()
    slack.py          # SlackClient
    claude_call.py    # run_claude() -> ClaudeResult
    budget.py         # record(), spent_today(), band(), lower()
    adf.py            # md_to_adf()
    intake.py         # jira_queries(), eligible(), collect_jira()
    slack_intake.py   # due(), build_prompt(), parse_items(), ticket_key()
    classify.py       # build_prompt(), parse()
    investigate.py    # TOOLS, build_prompt(), read_outputs(), add_dirs()
    gate1.py          # parse_reply(), latest_decision(), summary_text(), draft_text()
    runner.py         # Ctx, run_once(), main()
    doctor.py         # setup checks
    install_launchd.py
  tests/
    conftest.py       # make_config(), cfg fixture
    fakes.py          # FakeResponse, FakeSession
    test_*.py         # one per module
```

---

### Task 1: Scaffold and config loading

**Files:**
- Create: `.gitignore`, `.env.example`, `requirements.txt`, `pyproject.toml`, `config/settings.yaml`, `config/profile.example.yaml`, `cdo_agent/__init__.py`, `cdo_agent/config.py`, `tests/conftest.py`, `tests/fakes.py`, `tests/test_config.py`

**Interfaces:**
- Produces: `Config` (frozen dataclass, fields below), `Config.state_dir -> Path`, `Config.model_for(step: str) -> tuple[str, str | None]`, `load_config(root: Path) -> Config`, `ConfigError`. `tests/conftest.py: make_config(root: Path, **over) -> Config` and fixture `cfg`. `tests/fakes.py: FakeResponse(status=200, payload=None)`, `FakeSession(responses)` with `.calls: list[tuple[method, url, kwargs]]`.

- [ ] **Step 1: Write scaffold files**

`.gitignore`:
```
.env
config/profile.yaml
state/
state-dry-run/
.venv/
__pycache__/
*.log
```

`.env.example`:
```
# Your own Atlassian API token: https://id.atlassian.com/manage-profile/security/api-tokens
JIRA_BASE_URL=https://jira.example.com
ATLASSIAN_EMAIL=your.name@qualityhub.io
ATLASSIAN_API_TOKEN=
# Shared Slack bot token (same app as Frontend_Test)
SLACK_BOT_TOKEN=
```

`requirements.txt`:
```
requests>=2.31
PyYAML>=6.0
python-dotenv>=1.0
pytest>=8.0
```

`pyproject.toml`:
```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["."]
```

`config/settings.yaml`:
```yaml
# Shared settings (committed). Personal settings live in config/profile.yaml.
models:
  slack_intake: {model: claude-haiku-4-5-20251001}
  classify: {model: claude-haiku-4-5-20251001}
  investigate: {model: claude-opus-5-5, effort: high}
  rework: {model: claude-opus-5-5, effort: medium}
daily_cap_usd: 20
slack_interval_hours: 2
max_failures: 3
watch_days: 3          # Phase 3
repos: [messaging, hydra, conversation-service, internal-api, messaging-ai-agent, messaging-extension]
```

`config/profile.example.yaml`:
```yaml
# Copy to config/profile.yaml (install.sh does this) and edit the "person" block.
person:
  email: your.name@qualityhub.io
  display_name: Your Name
  repos_root: ~/Documents/Messaging-dev   # folder that contains your local clones
team:                                     # Messaging defaults; change for another team
  jira_project: MES
  support_issue_type: Support Ticket
  cdo_issue_type: CDO
  in_progress_status: In Progress
  done_statuses: [Done, Closed, "Won't Do"]
  cdo_usergroup_id: S016HH7GA02           # @messaging-cdo
  slack_channels:
    - {name: qa-support, id: CC23SB3SS}
    - {name: eng-messaging, id: C05TWG1TCLR}
    - {name: eng-messaging-support, id: C05Q06X6GN4}
schedule:
  weekdays: [1, 2, 3, 4, 5]               # 1 = Monday
  start_hour: 8
  end_hour: 19
  every_minutes: 30
```

`cdo_agent/__init__.py`: empty file.

`tests/fakes.py`:
```python
"""Fake requests session for client tests."""
import json

import requests


class FakeResponse:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._payload = {} if payload is None else payload
        self.text = json.dumps(self._payload)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.auth = None
        self.headers = {}

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0)
```

`tests/conftest.py`:
```python
from pathlib import Path

import pytest

from cdo_agent.config import Config


def make_config(root: Path, **over) -> Config:
    base = dict(
        root=root, email="me@qualityhub.io", display_name="Me", repos_root=root / "repos",
        jira_project="MES", support_issue_type="Support Ticket", cdo_issue_type="CDO",
        in_progress_status="In Progress", done_statuses=("Done", "Closed", "Won't Do"),
        cdo_usergroup_id="S016HH7GA02", slack_channels=(("qa-support", "CC23SB3SS"),),
        weekdays=(1, 2, 3, 4, 5), start_hour=8, end_hour=19, every_minutes=30,
        models={"slack_intake": {"model": "haiku"}, "classify": {"model": "haiku"},
                "investigate": {"model": "opus", "effort": "high"},
                "rework": {"model": "opus", "effort": "medium"}},
        daily_cap_usd=20.0, slack_interval_hours=2.0, max_failures=3, repos=("messaging",),
        jira_base_url="https://jira.example", atlassian_email="me@qualityhub.io",
        atlassian_api_token="t", slack_bot_token="xoxb-test",
    )
    base.update(over)
    return Config(**base)


@pytest.fixture
def cfg(tmp_path):
    return make_config(tmp_path)
```

- [ ] **Step 2: Write the failing config tests**

`tests/test_config.py`:
```python
import shutil
from pathlib import Path

import pytest

from cdo_agent.config import ConfigError, load_config

REPO = Path(__file__).resolve().parents[1]
ENV = {"JIRA_BASE_URL": "https://jira.example", "ATLASSIAN_EMAIL": "a@b.c",
       "ATLASSIAN_API_TOKEN": "t", "SLACK_BOT_TOKEN": "xoxb"}


def _root(tmp_path, email="me@qualityhub.io"):
    (tmp_path / "config").mkdir()
    shutil.copy(REPO / "config" / "settings.yaml", tmp_path / "config" / "settings.yaml")
    text = (REPO / "config" / "profile.example.yaml").read_text().replace("your.name@qualityhub.io", email)
    (tmp_path / "config" / "profile.yaml").write_text(text)
    return tmp_path


def test_loads_profile_settings_and_env(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    cfg = load_config(_root(tmp_path))
    assert cfg.email == "me@qualityhub.io"
    assert cfg.jira_project == "MES"
    assert cfg.slack_channels[0] == ("qa-support", "CC23SB3SS")
    assert cfg.model_for("investigate") == ("claude-opus-5-5", "high")
    assert cfg.model_for("classify") == ("claude-haiku-4-5-20251001", None)
    assert cfg.state_dir == tmp_path / "state"
    assert cfg.daily_cap_usd == 20


def test_missing_env_var_is_named(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("SLACK_BOT_TOKEN")
    with pytest.raises(ConfigError, match="SLACK_BOT_TOKEN"):
        load_config(_root(tmp_path))


def test_placeholder_email_is_rejected(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(ConfigError, match="person.email"):
        load_config(_root(tmp_path, email="your.name@qualityhub.io"))


def test_missing_profile_says_run_install(tmp_path):
    (tmp_path / "config").mkdir()
    with pytest.raises(ConfigError, match="install.sh"):
        load_config(tmp_path)
```

- [ ] **Step 3: Create venv and run tests to see them fail**

Run: `python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt && .venv/bin/pytest tests/test_config.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'cdo_agent.config'`

- [ ] **Step 4: Implement `cdo_agent/config.py`**

```python
"""Load config/profile.yaml (personal + team), config/settings.yaml (shared) and .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml
from dotenv import load_dotenv

ENV_VARS = ("JIRA_BASE_URL", "ATLASSIAN_EMAIL", "ATLASSIAN_API_TOKEN", "SLACK_BOT_TOKEN")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    root: Path
    email: str
    display_name: str
    repos_root: Path
    jira_project: str
    support_issue_type: str
    cdo_issue_type: str
    in_progress_status: str
    done_statuses: tuple[str, ...]
    cdo_usergroup_id: str
    slack_channels: tuple[tuple[str, str], ...]  # (name, id)
    weekdays: tuple[int, ...]
    start_hour: int
    end_hour: int
    every_minutes: int
    models: dict
    daily_cap_usd: float
    slack_interval_hours: float
    max_failures: int
    repos: tuple[str, ...]
    jira_base_url: str
    atlassian_email: str
    atlassian_api_token: str
    slack_bot_token: str

    @property
    def state_dir(self) -> Path:
        return self.root / "state"

    def model_for(self, step: str) -> tuple[str, str | None]:
        m = self.models[step]
        return m["model"], m.get("effort")


def _read_yaml(path: Path) -> dict:
    if not path.is_file():
        raise ConfigError(f"missing {path} (run ./install.sh)")
    return yaml.safe_load(path.read_text()) or {}


def load_config(root: Path) -> Config:
    root = Path(root)
    profile = _read_yaml(root / "config" / "profile.yaml")
    settings = _read_yaml(root / "config" / "settings.yaml")
    load_dotenv(root / ".env", override=False)
    missing = [v for v in ENV_VARS if not os.environ.get(v, "").strip()]
    if missing:
        raise ConfigError(f"missing in .env: {', '.join(missing)}")
    person = profile.get("person") or {}
    team = profile.get("team") or {}
    sched = profile.get("schedule") or {}
    email = str(person.get("email", "")).strip()
    if not email or email.startswith("your."):
        raise ConfigError("set person.email in config/profile.yaml")
    return Config(
        root=root,
        email=email,
        display_name=str(person.get("display_name") or email),
        repos_root=Path(os.path.expanduser(str(person.get("repos_root", "~/Documents")))),
        jira_project=team["jira_project"],
        support_issue_type=team["support_issue_type"],
        cdo_issue_type=team["cdo_issue_type"],
        in_progress_status=team["in_progress_status"],
        done_statuses=tuple(team["done_statuses"]),
        cdo_usergroup_id=team["cdo_usergroup_id"],
        slack_channels=tuple((c["name"], c["id"]) for c in team["slack_channels"]),
        weekdays=tuple(sched.get("weekdays", [1, 2, 3, 4, 5])),
        start_hour=int(sched.get("start_hour", 8)),
        end_hour=int(sched.get("end_hour", 19)),
        every_minutes=int(sched.get("every_minutes", 30)),
        models=settings["models"],
        daily_cap_usd=float(settings["daily_cap_usd"]),
        slack_interval_hours=float(settings["slack_interval_hours"]),
        max_failures=int(settings.get("max_failures", 3)),
        repos=tuple(settings.get("repos", [])),
        jira_base_url=os.environ["JIRA_BASE_URL"].strip().rstrip("/"),
        atlassian_email=os.environ["ATLASSIAN_EMAIL"].strip(),
        atlassian_api_token=os.environ["ATLASSIAN_API_TOKEN"].strip(),
        slack_bot_token=os.environ["SLACK_BOT_TOKEN"].strip(),
    )
```

- [ ] **Step 5: Run tests**

Run: `.venv/bin/pytest tests/test_config.py -q`
Expected: `4 passed`

- [ ] **Step 6: Commit**

```bash
git add .gitignore .env.example requirements.txt pyproject.toml config cdo_agent tests
git commit -m "Add config loading from profile, settings and .env"
```

---

### Task 2: Ticket state store and run lock

**Files:**
- Create: `cdo_agent/state.py`, `tests/test_state.py`

**Interfaces:**
- Produces: `TicketState(key, step="new", source="jira", summary="", ticket_type=None, reason="", needs_code_fix=False, gate1={}, failures=0, history=[])` with `.log(event: str, now: datetime)`. `StateStore(state_dir)` with `.costs_path`, `.dir(key) -> Path`, `.load(key) -> TicketState | None`, `.save(st)`, `.keys() -> list[str]`, `.read_meta() -> dict`, `.write_meta(meta)`, `.lock()` (context manager, raises `AlreadyRunning`).

- [ ] **Step 1: Write the failing tests**

`tests/test_state.py`:
```python
from datetime import datetime, timezone

import pytest

from cdo_agent.state import AlreadyRunning, StateStore, TicketState

NOW = datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc)


def test_save_and_load_round_trip(tmp_path):
    store = StateStore(tmp_path / "state")
    st = TicketState("MES-1", source="slack")
    st.gate1 = {"channel": "D1", "ts": "1.0"}
    st.log("found", NOW)
    store.save(st)
    loaded = store.load("MES-1")
    assert loaded == st
    assert loaded.history[0] == {"at": "2026-10-06T09:00:00+00:00", "event": "found"}


def test_unknown_key_is_none_and_keys_lists_only_tickets(tmp_path):
    store = StateStore(tmp_path / "state")
    assert store.load("MES-9") is None
    store.save(TicketState("MES-2"))
    store.save(TicketState("MES-1"))
    store.write_meta({"last_run_at": "x"})
    assert store.keys() == ["MES-1", "MES-2"]
    assert store.read_meta() == {"last_run_at": "x"}


def test_meta_defaults_to_empty(tmp_path):
    assert StateStore(tmp_path / "state").read_meta() == {}


def test_second_lock_raises_already_running(tmp_path):
    store = StateStore(tmp_path / "state")
    with store.lock():
        with pytest.raises(AlreadyRunning):
            with StateStore(tmp_path / "state").lock():
                pass
    with store.lock():  # released after the first block
        pass
```

- [ ] **Step 2: Run to see it fail**

Run: `.venv/bin/pytest tests/test_state.py -q`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `cdo_agent/state.py`**

```python
"""Per-ticket state files (state/<KEY>/state.json), run metadata and the run lock."""

from __future__ import annotations

import fcntl
import json
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path


class AlreadyRunning(Exception):
    pass


@dataclass
class TicketState:
    key: str
    step: str = "new"
    source: str = "jira"
    summary: str = ""
    ticket_type: str | None = None
    reason: str = ""
    needs_code_fix: bool = False
    gate1: dict = field(default_factory=dict)
    failures: int = 0
    history: list = field(default_factory=list)

    def log(self, event: str, now: datetime) -> None:
        self.history.append({"at": now.isoformat(timespec="seconds"), "event": event})


def _write_json(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(path)


class StateStore:
    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)

    @property
    def costs_path(self) -> Path:
        return self.state_dir / "_costs.jsonl"

    def dir(self, key: str) -> Path:
        d = self.state_dir / key
        d.mkdir(exist_ok=True)
        return d

    def load(self, key: str) -> TicketState | None:
        p = self.state_dir / key / "state.json"
        return TicketState(**json.loads(p.read_text())) if p.is_file() else None

    def save(self, st: TicketState) -> None:
        _write_json(self.dir(st.key) / "state.json", asdict(st))

    def keys(self) -> list[str]:
        return sorted(d.name for d in self.state_dir.iterdir() if (d / "state.json").is_file())

    def read_meta(self) -> dict:
        p = self.state_dir / "_meta.json"
        return json.loads(p.read_text()) if p.is_file() else {}

    def write_meta(self, meta: dict) -> None:
        _write_json(self.state_dir / "_meta.json", meta)

    @contextmanager
    def lock(self):
        fh = open(self.state_dir / ".lock", "w")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fh.close()
            raise AlreadyRunning()
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
            fh.close()
```

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest tests/test_state.py -q`
Expected: `4 passed`

- [ ] **Step 5: Commit**

```bash
git add cdo_agent/state.py tests/test_state.py
git commit -m "Add ticket state store and run lock"
```

---

### Task 3: Jira client

**Files:**
- Create: `cdo_agent/jira.py`, `tests/test_jira.py`

**Interfaces:**
- Consumes: `tests/fakes.py`
- Produces: `JiraClient(base_url, email, token, session=None)` with `.myself() -> dict`, `.search(jql, fields=(...)) -> list[dict]` (v3, paginated), `.get_issue(key) -> dict` (v2: plain-text description/comments), `.add_comment(key, adf_doc: dict) -> str`, `.transition_to(key, status_name) -> bool`, `.assign(key, account_id) -> None`. Module functions `assignee_id(issue) -> str | None`, `issue_brief(issue, max_comments=5) -> str`.

- [ ] **Step 1: Write the failing tests**

`tests/test_jira.py`:
```python
from cdo_agent.jira import JiraClient, assignee_id, issue_brief
from tests.fakes import FakeResponse, FakeSession


def _client(*responses):
    s = FakeSession(responses)
    return JiraClient("https://jira.example/", "a@b.c", "tok", session=s), s


def test_search_follows_next_page_token():
    c, s = _client(
        FakeResponse(payload={"issues": [{"key": "MES-1"}], "nextPageToken": "p2", "isLast": False}),
        FakeResponse(payload={"issues": [{"key": "MES-2"}], "isLast": True}),
    )
    assert [i["key"] for i in c.search("project = MES")] == ["MES-1", "MES-2"]
    assert s.calls[1][2]["params"]["nextPageToken"] == "p2"
    assert s.calls[0][1] == "https://jira.example/rest/api/3/search/jql"
    assert s.auth == ("a@b.c", "tok")


def test_transition_to_picks_transition_by_target_status():
    c, s = _client(
        FakeResponse(payload={"transitions": [{"id": "11", "to": {"name": "To Do"}},
                                              {"id": "21", "to": {"name": "In Progress"}}]}),
        FakeResponse(status=204),
    )
    assert c.transition_to("MES-1", "in progress") is True
    assert s.calls[1][2]["json"] == {"transition": {"id": "21"}}


def test_transition_to_returns_false_when_not_available():
    c, _ = _client(FakeResponse(payload={"transitions": []}))
    assert c.transition_to("MES-1", "In Progress") is False


def test_add_comment_and_assign():
    c, s = _client(FakeResponse(payload={"id": "777"}), FakeResponse(status=204))
    doc = {"type": "doc", "version": 1, "content": []}
    assert c.add_comment("MES-1", doc) == "777"
    c.assign("MES-1", "acc-1")
    assert s.calls[0][2]["json"] == {"body": doc}
    assert s.calls[1][0] == "PUT" and s.calls[1][2]["json"] == {"accountId": "acc-1"}


def test_assignee_id_and_brief():
    issue = {"key": "MES-1", "fields": {
        "summary": "Webhook id wrong", "issuetype": {"name": "CDO"}, "status": {"name": "To Do"},
        "labels": ["webhooks"], "description": "Steps...", "assignee": None,
        "comment": {"comments": [{"author": {"displayName": "Ann"}, "created": "2026-10-05T10:00:00.000+0000", "body": "same here"}]}}}
    assert assignee_id(issue) is None
    assert assignee_id({"fields": {"assignee": {"accountId": "x"}}}) == "x"
    brief = issue_brief(issue)
    assert "Summary: Webhook id wrong" in brief and "Comment by Ann" in brief and "same here" in brief
```

- [ ] **Step 2: Run to see it fail**

Run: `.venv/bin/pytest tests/test_jira.py -q`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `cdo_agent/jira.py`**

```python
"""Small Jira Cloud client: v3 for search/writes, v2 for plain-text issue reads."""

from __future__ import annotations

import requests

ISSUE_FIELDS = "summary,description,status,assignee,labels,issuetype,comment"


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
            if not token or data.get("isLast", True):
                return out

    def get_issue(self, key: str) -> dict:
        return self._req("GET", f"/rest/api/2/issue/{key}", params={"fields": ISSUE_FIELDS})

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


def issue_brief(issue: dict, max_comments: int = 5) -> str:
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
    for c in ((f.get("comment") or {}).get("comments") or [])[-max_comments:]:
        who = (c.get("author") or {}).get("displayName", "?")
        lines += ["", f"Comment by {who} at {str(c.get('created', ''))[:16]}:", (c.get("body") or "")[:2000]]
    return "\n".join(lines)
```

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest tests/test_jira.py -q`
Expected: `5 passed`

- [ ] **Step 5: Commit**

```bash
git add cdo_agent/jira.py tests/test_jira.py
git commit -m "Add Jira client"
```

---

### Task 4: Slack client

**Files:**
- Create: `cdo_agent/slack.py`, `tests/test_slack.py`

**Interfaces:**
- Produces: `SlackClient(token, session=None)` with `.lookup_user_id(email) -> str`, `.usergroup_members(group_id) -> list[str]`, `.post_dm(channel, text, thread_ts=None) -> tuple[str, str]` (channel may be a user id or a `D…` channel; returns `(channel_id, ts)`), `.replies(channel, ts) -> list[dict]`. `SlackError`.

- [ ] **Step 1: Write the failing tests**

`tests/test_slack.py`:
```python
import pytest

from cdo_agent.slack import SlackClient, SlackError
from tests.fakes import FakeResponse, FakeSession


def _client(*responses):
    s = FakeSession(responses)
    return SlackClient("xoxb-1", session=s), s


def test_lookup_and_usergroup():
    c, s = _client(FakeResponse(payload={"ok": True, "user": {"id": "U1"}}),
                   FakeResponse(payload={"ok": True, "users": ["U1", "U2"]}))
    assert c.lookup_user_id("me@qualityhub.io") == "U1"
    assert c.usergroup_members("S1") == ["U1", "U2"]
    assert s.headers["Authorization"] == "Bearer xoxb-1"
    assert s.calls[1][2]["params"] == {"usergroup": "S1"}


def test_post_dm_returns_channel_and_ts_and_threads():
    c, s = _client(FakeResponse(payload={"ok": True, "channel": "D9", "ts": "5.5"}))
    assert c.post_dm("D9", "hi", thread_ts="1.0") == ("D9", "5.5")
    body = s.calls[0][2]["json"]
    assert body["thread_ts"] == "1.0" and body["text"] == "hi" and s.calls[0][0] == "POST"


def test_slack_error_raises_with_method_name():
    c, _ = _client(FakeResponse(payload={"ok": False, "error": "channel_not_found"}))
    with pytest.raises(SlackError, match="conversations.replies: channel_not_found"):
        c.replies("D1", "1.0")
```

- [ ] **Step 2: Run to see it fail**

Run: `.venv/bin/pytest tests/test_slack.py -q`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `cdo_agent/slack.py`**

```python
"""Small Slack Web API client (bot token): DMs, thread replies, user and group lookups."""

from __future__ import annotations

import requests

API = "https://slack.com/api"


class SlackError(Exception):
    pass


class SlackClient:
    def __init__(self, token: str, session=None):
        self.session = session or requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {token}"})

    def _call(self, method: str, http: str = "GET", **params) -> dict:
        if http == "GET":
            r = self.session.request("GET", f"{API}/{method}", params=params, timeout=30)
        else:
            r = self.session.request("POST", f"{API}/{method}", json=params, timeout=30)
        r.raise_for_status()
        data = r.json()
        if not data.get("ok"):
            raise SlackError(f"{method}: {data.get('error')}")
        return data

    def lookup_user_id(self, email: str) -> str:
        return self._call("users.lookupByEmail", email=email)["user"]["id"]

    def usergroup_members(self, group_id: str) -> list[str]:
        return list(self._call("usergroups.users.list", usergroup=group_id).get("users", []))

    def post_dm(self, channel: str, text: str, thread_ts: str | None = None) -> tuple[str, str]:
        params = {"channel": channel, "text": text, "unfurl_links": False}
        if thread_ts:
            params["thread_ts"] = thread_ts
        data = self._call("chat.postMessage", "POST", **params)
        return data["channel"], data["ts"]

    def replies(self, channel: str, ts: str) -> list[dict]:
        return self._call("conversations.replies", channel=channel, ts=ts, limit=200).get("messages", [])
```

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest tests/test_slack.py -q`
Expected: `3 passed`

- [ ] **Step 5: Commit**

```bash
git add cdo_agent/slack.py tests/test_slack.py
git commit -m "Add Slack client"
```

---

### Task 5: Claude CLI call and budget

**Files:**
- Create: `cdo_agent/claude_call.py`, `cdo_agent/budget.py`, `tests/test_claude_call.py`, `tests/test_budget.py`

**Interfaces:**
- Produces: `run_claude(prompt, model, *, effort=None, allowed_tools=(), add_dirs=(), cwd, max_budget_usd=None, timeout_s=1800, runner=subprocess.run) -> ClaudeResult(text: str, cost_usd: float)`. `ClaudeError(msg, cost_usd=0.0)` with `.cost_usd`. `build_command(model, effort, allowed_tools, add_dirs, max_budget_usd) -> list[str]`. Budget: `record(costs_path, *, key, step, model, effort, cost_usd, now)`, `spent_today(costs_path, today: date) -> float`, `band(spent, cap) -> "normal" | "lower_effort" | "no_new_investigations" | "blocked"`, `lower(effort) -> str`.

- [ ] **Step 1: Write the failing tests**

`tests/test_claude_call.py`:
```python
import json
import subprocess

import pytest

from cdo_agent.claude_call import ClaudeError, build_command, run_claude


class Proc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def test_build_command_has_model_effort_budget_tools_and_dirs():
    cmd = build_command("opus", "high", ("Read", "Grep"), ["/r/a", "/r/b"], 3.5)
    assert cmd[:2] == ["claude", "-p"]
    assert cmd[cmd.index("--model") + 1] == "opus"
    assert cmd[cmd.index("--effort") + 1] == "high"
    assert cmd[cmd.index("--max-budget-usd") + 1] == "3.50"
    assert cmd[cmd.index("--allowedTools") + 1] == "Read,Grep"
    assert cmd.count("--add-dir") == 2
    assert "--effort" not in build_command("haiku", None, (), [], None)


def test_prompt_goes_to_stdin_and_cost_is_parsed(tmp_path):
    seen = {}

    def runner(cmd, **kw):
        seen.update(kw)
        return Proc(stdout=json.dumps({"result": "ok", "total_cost_usd": 0.12, "is_error": False}))

    res = run_claude("hello", "haiku", cwd=tmp_path, runner=runner)
    assert (res.text, res.cost_usd) == ("ok", 0.12)
    assert seen["input"] == "hello" and seen["cwd"] == str(tmp_path)


def test_error_result_raises_and_keeps_cost(tmp_path):
    out = json.dumps({"result": "budget exceeded", "total_cost_usd": 0.4, "is_error": True})
    with pytest.raises(ClaudeError) as e:
        run_claude("x", "opus", cwd=tmp_path, runner=lambda c, **k: Proc(stdout=out))
    assert e.value.cost_usd == 0.4


def test_nonzero_exit_and_timeout_raise(tmp_path):
    with pytest.raises(ClaudeError, match="exited 1"):
        run_claude("x", "m", cwd=tmp_path, runner=lambda c, **k: Proc(returncode=1, stderr="boom"))

    def slow(c, **k):
        raise subprocess.TimeoutExpired(c, 1)

    with pytest.raises(ClaudeError, match="timed out"):
        run_claude("x", "m", cwd=tmp_path, runner=slow)
```

`tests/test_budget.py`:
```python
from datetime import date, datetime, timezone

from cdo_agent.budget import band, lower, record, spent_today


def test_spent_today_sums_only_today(tmp_path):
    p = tmp_path / "_costs.jsonl"
    record(p, key="MES-1", step="classify", model="haiku", effort=None, cost_usd=0.5,
           now=datetime(2026, 10, 6, 9, tzinfo=timezone.utc))
    record(p, key="MES-1", step="investigate", model="opus", effort="high", cost_usd=2.0,
           now=datetime(2026, 10, 6, 10, tzinfo=timezone.utc))
    record(p, key="MES-2", step="classify", model="haiku", effort=None, cost_usd=9.0,
           now=datetime(2026, 10, 5, 10, tzinfo=timezone.utc))
    assert spent_today(p, date(2026, 10, 6)) == 2.5
    assert spent_today(tmp_path / "missing.jsonl", date(2026, 10, 6)) == 0.0


def test_bands_and_lower():
    assert band(9.99, 20) == "normal"
    assert band(10, 20) == "lower_effort"
    assert band(15, 20) == "no_new_investigations"
    assert band(18, 20) == "blocked"
    assert [lower("high"), lower("medium"), lower("low")] == ["medium", "low", "low"]
```

- [ ] **Step 2: Run to see them fail**

Run: `.venv/bin/pytest tests/test_claude_call.py tests/test_budget.py -q`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `cdo_agent/claude_call.py`**

```python
"""Run one headless Claude Code session and return its text and cost."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path


class ClaudeError(Exception):
    def __init__(self, msg: str, cost_usd: float = 0.0):
        super().__init__(msg)
        self.cost_usd = cost_usd


@dataclass
class ClaudeResult:
    text: str
    cost_usd: float


def build_command(model, effort, allowed_tools, add_dirs, max_budget_usd) -> list[str]:
    cmd = ["claude", "-p", "--model", model, "--output-format", "json"]
    if effort:
        cmd += ["--effort", effort]
    if max_budget_usd is not None:
        cmd += ["--max-budget-usd", f"{max_budget_usd:.2f}"]
    if allowed_tools:
        cmd += ["--allowedTools", ",".join(allowed_tools)]
    for d in add_dirs:
        cmd += ["--add-dir", str(d)]
    return cmd


def run_claude(prompt: str, model: str, *, effort=None, allowed_tools=(), add_dirs=(), cwd: Path,
               max_budget_usd=None, timeout_s: int = 1800, runner=subprocess.run) -> ClaudeResult:
    cmd = build_command(model, effort, allowed_tools, add_dirs, max_budget_usd)
    try:
        proc = runner(cmd, input=prompt, capture_output=True, text=True, cwd=str(cwd), timeout=timeout_s)
    except subprocess.TimeoutExpired:
        raise ClaudeError(f"claude timed out after {timeout_s}s")
    if proc.returncode != 0:
        raise ClaudeError(f"claude exited {proc.returncode}: {proc.stderr[-500:]}")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise ClaudeError(f"claude output was not JSON: {proc.stdout[:300]}")
    cost = float(data.get("total_cost_usd") or 0.0)
    if data.get("is_error"):
        raise ClaudeError(f"claude error: {str(data.get('result'))[:300]}", cost)
    return ClaudeResult(str(data.get("result", "")), cost)
```

- [ ] **Step 4: Implement `cdo_agent/budget.py`**

```python
"""Daily cost log (state/_costs.jsonl) and the spending bands the runner enforces."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

_LOWER = {"high": "medium", "medium": "low", "low": "low"}


def record(costs_path: Path, *, key: str, step: str, model: str, effort, cost_usd: float, now: datetime) -> None:
    line = {"at": now.isoformat(timespec="seconds"), "date": now.date().isoformat(), "key": key,
            "step": step, "model": model, "effort": effort, "cost_usd": round(cost_usd, 4)}
    with open(costs_path, "a") as fh:
        fh.write(json.dumps(line) + "\n")


def spent_today(costs_path: Path, today: date) -> float:
    if not Path(costs_path).is_file():
        return 0.0
    total = 0.0
    for raw in Path(costs_path).read_text().splitlines():
        if raw.strip():
            entry = json.loads(raw)
            if entry.get("date") == today.isoformat():
                total += float(entry.get("cost_usd", 0))
    return round(total, 4)


def band(spent: float, cap: float) -> str:
    share = spent / cap if cap else 1.0
    if share < 0.5:
        return "normal"
    if share < 0.75:
        return "lower_effort"
    if share < 0.9:
        return "no_new_investigations"
    return "blocked"


def lower(effort: str) -> str:
    return _LOWER.get(effort, effort)
```

- [ ] **Step 5: Run tests**

Run: `.venv/bin/pytest tests/test_claude_call.py tests/test_budget.py -q`
Expected: `6 passed`

- [ ] **Step 6: Commit**

```bash
git add cdo_agent/claude_call.py cdo_agent/budget.py tests/test_claude_call.py tests/test_budget.py
git commit -m "Add headless Claude call and daily budget bands"
```

---

### Task 6: Markdown to Jira ADF

**Files:**
- Create: `cdo_agent/adf.py`, `tests/test_adf.py`

**Interfaces:**
- Produces: `md_to_adf(md: str) -> dict` (ADF `doc`). Supports `#`/`##`/`###` headings (ADF levels 3/4/5), `-`/`*` bullets, fenced code blocks, paragraphs, `**bold**`, `` `code` ``, `[text](https://url)`.

- [ ] **Step 1: Write the failing tests**

`tests/test_adf.py`:
```python
from cdo_agent.adf import md_to_adf


def test_headings_paragraphs_bullets_and_marks():
    doc = md_to_adf("# Bug finding details\nThe **real** id is `abc`.\n\n- one\n- see [MR](https://ci.example.com/x)\n")
    assert doc["type"] == "doc" and doc["version"] == 1
    h, p, ul = doc["content"]
    assert h == {"type": "heading", "attrs": {"level": 3}, "content": [{"type": "text", "text": "Bug finding details"}]}
    assert p["content"][1] == {"type": "text", "text": "real", "marks": [{"type": "strong"}]}
    assert p["content"][3] == {"type": "text", "text": "abc", "marks": [{"type": "code"}]}
    assert ul["type"] == "bulletList" and len(ul["content"]) == 2
    link = ul["content"][1]["content"][0]["content"][1]
    assert link["marks"] == [{"type": "link", "attrs": {"href": "https://ci.example.com/x"}}]


def test_code_block_keeps_lines_and_no_empty_text_nodes():
    doc = md_to_adf("Before\n```\nline 1\nline 2\n```\nAfter")
    assert doc["content"][1] == {"type": "codeBlock", "content": [{"type": "text", "text": "line 1\nline 2"}]}

    def walk(n):
        if n.get("type") == "text":
            assert n["text"] != ""
        for c in n.get("content", []):
            walk(c)

    walk(doc)
```

- [ ] **Step 2: Run to see it fail**

Run: `.venv/bin/pytest tests/test_adf.py -q`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `cdo_agent/adf.py`**

```python
"""Convert the small Markdown subset the investigation writes into a Jira ADF document."""

from __future__ import annotations

import re

_INLINE = re.compile(r"\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\((https?://[^)\s]+)\)")
_HEADING = re.compile(r"^(#{1,3})\s+(.*)$")
_BULLET = re.compile(r"^\s*[-*]\s+(.*)$")


def _inline(text: str) -> list[dict]:
    nodes, pos = [], 0
    for m in _INLINE.finditer(text):
        if m.start() > pos:
            nodes.append({"type": "text", "text": text[pos:m.start()]})
        if m.group(1) is not None:
            nodes.append({"type": "text", "text": m.group(1), "marks": [{"type": "strong"}]})
        elif m.group(2) is not None:
            nodes.append({"type": "text", "text": m.group(2), "marks": [{"type": "code"}]})
        else:
            nodes.append({"type": "text", "text": m.group(3),
                          "marks": [{"type": "link", "attrs": {"href": m.group(4)}}]})
        pos = m.end()
    if pos < len(text):
        nodes.append({"type": "text", "text": text[pos:]})
    return nodes


def _para(text: str) -> dict:
    return {"type": "paragraph", "content": _inline(text)}


def md_to_adf(md: str) -> dict:
    content: list[dict] = []
    para: list[str] = []
    bullets: list[str] = []
    code: list[str] = []
    in_code = False

    def flush():
        if para:
            content.append(_para(" ".join(para)))
            para.clear()
        if bullets:
            content.append({"type": "bulletList",
                            "content": [{"type": "listItem", "content": [_para(b)]} for b in bullets]})
            bullets.clear()

    for raw in md.splitlines():
        line = raw.rstrip()
        if line.startswith("```"):
            if in_code:
                block = {"type": "codeBlock"}
                if code:
                    block["content"] = [{"type": "text", "text": "\n".join(code)}]
                content.append(block)
                code.clear()
                in_code = False
            else:
                flush()
                in_code = True
            continue
        if in_code:
            code.append(raw)
            continue
        heading = _HEADING.match(line)
        bullet = _BULLET.match(line)
        if heading:
            flush()
            content.append({"type": "heading", "attrs": {"level": len(heading.group(1)) + 2},
                            "content": _inline(heading.group(2))})
        elif bullet:
            if para:
                content.append(_para(" ".join(para)))
                para.clear()
            bullets.append(bullet.group(1))
        elif not line.strip():
            flush()
        else:
            if bullets:
                flush()
            para.append(line.strip())
    flush()
    return {"type": "doc", "version": 1, "content": content}
```

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest tests/test_adf.py -q`
Expected: `2 passed`

- [ ] **Step 5: Commit**

```bash
git add cdo_agent/adf.py tests/test_adf.py
git commit -m "Add Markdown to Jira ADF converter"
```

---

### Task 7: Jira intake and Slack intake helpers

**Files:**
- Create: `cdo_agent/intake.py`, `cdo_agent/slack_intake.py`, `tests/test_intake.py`, `tests/test_slack_intake.py`

**Interfaces:**
- Consumes: `Config`, `JiraClient.search`, `assignee_id`
- Produces: `jira_queries(cfg, since: datetime, in_rotation: bool) -> list[str]`, `eligible(issue, my_account_id) -> bool`, `collect_jira(jira, cfg, since, in_rotation, my_account_id) -> list[str]`. Slack: `TOOLS`, `due(meta: dict, now: datetime, interval_hours: float) -> bool`, `build_prompt(channels, since, user_id, usergroup_id | None) -> str`, `parse_items(text) -> list[dict]`, `ticket_key(item, project) -> str | None`.

- [ ] **Step 1: Write the failing tests**

`tests/test_intake.py`:
```python
from datetime import datetime, timezone

from cdo_agent.intake import collect_jira, eligible, jira_queries

SINCE = datetime(2026, 10, 6, 8, 0, tzinfo=timezone.utc)


def test_queries_support_always_cdo_only_in_rotation(cfg):
    off = jira_queries(cfg, SINCE, in_rotation=False)
    on = jira_queries(cfg, SINCE, in_rotation=True)
    assert len(off) == 1 and 'issuetype = "Support Ticket"' in off[0]
    assert len(on) == 2 and 'issuetype = "CDO"' in on[1]
    assert 'project = "MES"' in on[0] and "created >=" in on[0]
    assert 'status NOT IN ("Done", "Closed", "Won\'t Do")' in on[0]


def test_eligible_only_unassigned_or_mine():
    assert eligible({"fields": {"assignee": None}}, "me")
    assert eligible({"fields": {"assignee": {"accountId": "me"}}}, "me")
    assert not eligible({"fields": {"assignee": {"accountId": "ajay"}}}, "me")


class FakeJira:
    def __init__(self, results):
        self.results = results
        self.queries = []

    def search(self, jql):
        self.queries.append(jql)
        return self.results.pop(0)


def test_collect_dedups_and_drops_other_peoples_tickets(cfg):
    jira = FakeJira([
        [{"key": "MES-2", "fields": {"assignee": None}}, {"key": "MES-3", "fields": {"assignee": {"accountId": "ajay"}}}],
        [{"key": "MES-1", "fields": {"assignee": {"accountId": "me"}}}, {"key": "MES-2", "fields": {"assignee": None}}],
    ])
    assert collect_jira(jira, cfg, SINCE, True, "me") == ["MES-1", "MES-2"]
```

`tests/test_slack_intake.py`:
```python
from datetime import datetime, timedelta, timezone

from cdo_agent.slack_intake import build_prompt, due, parse_items, ticket_key

NOW = datetime(2026, 10, 6, 12, 0, tzinfo=timezone.utc)


def test_due_every_interval():
    assert due({}, NOW, 2)
    assert not due({"last_slack_read_at": (NOW - timedelta(hours=1)).isoformat()}, NOW, 2)
    assert due({"last_slack_read_at": (NOW - timedelta(hours=2)).isoformat()}, NOW, 2)


def test_prompt_names_channels_user_and_group_only_in_rotation():
    p = build_prompt((("qa-support", "CC23SB3SS"),), NOW, "U1", "S016HH7GA02")
    assert "CC23SB3SS" in p and "<@U1>" in p and "S016HH7GA02" in p and str(int(NOW.timestamp())) in p
    assert "subteam" not in build_prompt((("qa-support", "C1"),), NOW, "U1", None)


def test_parse_items_finds_json_array_in_text():
    text = 'Here you go:\n[{"channel":"C1","ts":"1.2","permalink":"https://x","jira_key":"MES-9","summary":"s"}]'
    assert parse_items(text) == [{"channel": "C1", "ts": "1.2", "permalink": "https://x", "jira_key": "MES-9", "summary": "s"}]
    assert parse_items("nothing new") == []
    assert parse_items("[not json") == []


def test_ticket_key_only_for_this_project():
    assert ticket_key({"jira_key": "MES-12"}, "MES") == "MES-12"
    assert ticket_key({"jira_key": "AW-1"}, "MES") is None
    assert ticket_key({"jira_key": None}, "MES") is None
```

- [ ] **Step 2: Run to see them fail**

Run: `.venv/bin/pytest tests/test_intake.py tests/test_slack_intake.py -q`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `cdo_agent/intake.py`**

```python
"""Find new Support/CDO tickets in Jira that belong to this person."""

from __future__ import annotations

from datetime import datetime, timedelta

from cdo_agent.config import Config
from cdo_agent.jira import assignee_id

_OVERLAP = timedelta(minutes=5)  # tickets are de-duplicated by key, so a small overlap is safe


def _jql_time(dt: datetime) -> str:
    return dt.astimezone().strftime("%Y/%m/%d %H:%M")


def jira_queries(cfg: Config, since: datetime, in_rotation: bool) -> list[str]:
    done = ", ".join(f'"{s}"' for s in cfg.done_statuses)
    base = (f'project = "{cfg.jira_project}" AND created >= "{_jql_time(since - _OVERLAP)}" '
            f"AND status NOT IN ({done})")
    queries = [f'{base} AND issuetype = "{cfg.support_issue_type}"']
    if in_rotation:
        queries.append(f'{base} AND issuetype = "{cfg.cdo_issue_type}"')
    return queries


def eligible(issue: dict, my_account_id: str) -> bool:
    owner = assignee_id(issue)
    return owner is None or owner == my_account_id


def collect_jira(jira, cfg: Config, since: datetime, in_rotation: bool, my_account_id: str) -> list[str]:
    keys = set()
    for jql in jira_queries(cfg, since, in_rotation):
        for issue in jira.search(jql):
            if eligible(issue, my_account_id):
                keys.add(issue["key"])
    return sorted(keys)
```

- [ ] **Step 4: Implement `cdo_agent/slack_intake.py`**

```python
"""Read the team channels through the claude.ai Slack connector (headless Haiku), every few hours."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

TOOLS = ("mcp__claude_ai_Slack__slack_read_channel", "mcp__claude_ai_Slack__slack_read_thread")


def due(meta: dict, now: datetime, interval_hours: float) -> bool:
    last = meta.get("last_slack_read_at")
    return last is None or now - datetime.fromisoformat(last) >= timedelta(hours=interval_hours)


def build_prompt(channels, since: datetime, user_id: str, usergroup_id: str | None) -> str:
    who = f"<@{user_id}>"
    if usergroup_id:
        who += f" or the user group <!subteam^{usergroup_id}>"
    listed = "\n".join(f"- #{name} ({cid})" for name, cid in channels)
    return f"""Read-only task. Do not post, react or change anything in Slack.

Use mcp__claude_ai_Slack__slack_read_channel with oldest={int(since.timestamp())} on each channel:
{listed}

Keep only messages that mention {who}, including bot posts such as "New Bug has been reported ... Please {who} have a look".

Reply with a JSON array only, no other text:
[{{"channel": "<channel id>", "ts": "<message ts>", "permalink": "<link or empty>", "jira_key": "<ticket key like MES-123 from the message, or null>", "summary": "<max 120 chars>"}}]
Reply [] if there are none."""


def parse_items(text: str) -> list[dict]:
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end <= start:
        return []
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return []
    return [i for i in data if isinstance(i, dict) and i.get("channel") and i.get("ts")]


def ticket_key(item: dict, project: str) -> str | None:
    key = item.get("jira_key") or ""
    return key if re.fullmatch(rf"{re.escape(project)}-\d+", key) else None
```

- [ ] **Step 5: Run tests**

Run: `.venv/bin/pytest tests/test_intake.py tests/test_slack_intake.py -q`
Expected: `7 passed`

- [ ] **Step 6: Commit**

```bash
git add cdo_agent/intake.py cdo_agent/slack_intake.py tests/test_intake.py tests/test_slack_intake.py
git commit -m "Add Jira and Slack intake"
```

---

### Task 8: Classification

**Files:**
- Create: `cdo_agent/classify.py`, `tests/test_classify.py`

**Interfaces:**
- Produces: `TYPES = ("bug", "question", "operational", "unsure")`, `build_prompt(brief: str) -> str`, `parse(text: str) -> tuple[str, str]` (unknown or invalid → `("unsure", reason)`).

- [ ] **Step 1: Write the failing tests**

`tests/test_classify.py`:
```python
from cdo_agent.classify import build_prompt, parse


def test_prompt_contains_ticket_and_all_types():
    p = build_prompt("Summary: delete company data")
    assert "Summary: delete company data" in p
    for t in ("bug", "question", "operational", "unsure"):
        assert t in p


def test_parse_valid_json_even_with_extra_text():
    assert parse('Sure: {"type": "bug", "reason": "wrong id in webhook"}') == ("bug", "wrong id in webhook")


def test_parse_unknown_type_or_garbage_is_unsure():
    assert parse('{"type": "feature", "reason": "x"}')[0] == "unsure"
    assert parse("no json here") == ("unsure", "could not read the classification")
```

- [ ] **Step 2: Run to see it fail**

Run: `.venv/bin/pytest tests/test_classify.py -q`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `cdo_agent/classify.py`**

```python
"""Decide what kind of request a ticket is (one Haiku call)."""

from __future__ import annotations

import json

TYPES = ("bug", "question", "operational", "unsure")


def build_prompt(brief: str) -> str:
    return f"""Classify this support/CDO ticket. Read-only: do not use any tools.

Types:
- bug: something behaves wrongly or unexpectedly and may need a code fix.
- question: asks for information or an explanation (how something works, whether behaviour is expected).
- operational: asks someone to do a task: delete or change customer data, enable a feature or flag, change config, anything needing production database or admin tools.
- unsure: mixed or unclear.

Ticket:
{brief}

Reply with JSON only: {{"type": "bug|question|operational|unsure", "reason": "<one short sentence>"}}"""


def parse(text: str) -> tuple[str, str]:
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start:end + 1]) if start != -1 and end > start else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        return "unsure", "could not read the classification"
    kind = str(data.get("type", "")).lower()
    reason = str(data.get("reason", "")).strip()
    if kind not in TYPES:
        return "unsure", f"unknown type '{kind}': {reason}"
    return kind, reason
```

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest tests/test_classify.py -q`
Expected: `3 passed`

- [ ] **Step 5: Commit**

```bash
git add cdo_agent/classify.py tests/test_classify.py
git commit -m "Add ticket classification"
```

---

### Task 9: Investigation step and its skill

**Files:**
- Create: `cdo_agent/investigate.py`, `skills/investigate-ticket/SKILL.md`, `tests/test_investigate.py`

**Interfaces:**
- Consumes: `Config`
- Produces: `TOOLS: tuple[str, ...]`, `build_prompt(key, brief, skill_path: Path, state_dir: Path, note: str | None = None) -> str`, `read_outputs(state_dir) -> InvestigationOutput | None` (`InvestigationOutput(findings, draft, needs_code_fix, partial)`), `add_dirs(cfg) -> list[Path]`.

- [ ] **Step 1: Write the failing tests**

`tests/test_investigate.py`:
```python
import json
from pathlib import Path

from cdo_agent.investigate import TOOLS, add_dirs, build_prompt, read_outputs


def test_tools_are_read_only():
    writes = [t for t in TOOLS if any(w in t for w in ("addComment", "editJira", "transition", "createJira", "send_message", "update"))]
    assert writes == []
    assert "Write" in TOOLS  # only for its own state folder files


def test_prompt_points_to_skill_state_dir_and_note(tmp_path):
    p = build_prompt("MES-1", "Summary: x", Path("/agent/skills/investigate-ticket/SKILL.md"), tmp_path, note="add Datadog link")
    assert "/agent/skills/investigate-ticket/SKILL.md" in p and str(tmp_path) in p
    assert "add Datadog link" in p and "Summary: x" in p


def test_read_outputs_complete_partial_and_missing(tmp_path):
    assert read_outputs(tmp_path) is None
    (tmp_path / "result.json").write_text(json.dumps({"status": "partial"}))
    assert read_outputs(tmp_path).partial is True
    (tmp_path / "result.json").write_text(json.dumps({"status": "done", "needs_code_fix": True}))
    assert read_outputs(tmp_path) is None  # done but no draft yet
    (tmp_path / "draft_comment.md").write_text("draft")
    (tmp_path / "findings.md").write_text("findings")
    out = read_outputs(tmp_path)
    assert (out.draft, out.findings, out.needs_code_fix, out.partial) == ("draft", "findings", True, False)


def test_add_dirs_only_existing_repos(cfg):
    (cfg.repos_root / "messaging").mkdir(parents=True)
    assert add_dirs(cfg) == [cfg.repos_root / "messaging"]
```

- [ ] **Step 2: Run to see it fail**

Run: `.venv/bin/pytest tests/test_investigate.py -q`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `cdo_agent/investigate.py`**

```python
"""Investigation step: one fresh Opus session that writes findings and the first Jira comment draft."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from cdo_agent.config import Config

TOOLS = (
    "Read", "Grep", "Glob", "Write", "Edit", "Agent",
    "Bash(git log:*)", "Bash(git show:*)", "Bash(git blame:*)",
    "mcp__claude_ai_Atlassian_Rovo_2__getJiraIssue",
    "mcp__claude_ai_Atlassian_Rovo_2__searchJiraIssuesUsingJql",
    "mcp__claude_ai_Atlassian_Rovo_2__getJiraIssueRemoteIssueLinks",
    "mcp__claude_ai_Atlassian_Rovo_2__getConfluencePage",
    "mcp__claude_ai_Datadog__load_datadog_skill",
    "mcp__claude_ai_Datadog__list_datadog_skills",
    "mcp__claude_ai_Datadog__search_datadog_logs",
    "mcp__claude_ai_Datadog__analyze_datadog_logs",
    "mcp__claude_ai_Datadog__search_datadog_spans",
    "mcp__claude_ai_Datadog__get_datadog_trace",
    "mcp__claude_ai_Datadog__search_datadog_monitors",
)


@dataclass
class InvestigationOutput:
    findings: str
    draft: str
    needs_code_fix: bool
    partial: bool


def build_prompt(key: str, brief: str, skill_path: Path, state_dir: Path, note: str | None = None) -> str:
    rework = ""
    if note:
        rework = (f"\nThe person reviewed your previous draft and asked for this change:\n\"{note}\"\n"
                  f"Update findings.md and draft_comment.md in {state_dir} accordingly.\n")
    return f"""Investigate ticket {key}. Read {skill_path} first and follow it exactly.
Your state folder is {state_dir}. If findings.md already exists there, continue from it.
{rework}
Ticket as fetched from Jira:
{brief}"""


def read_outputs(state_dir: Path) -> InvestigationOutput | None:
    state_dir = Path(state_dir)
    result = state_dir / "result.json"
    if not result.is_file():
        return None
    data = json.loads(result.read_text())
    partial = data.get("status") == "partial"
    draft = state_dir / "draft_comment.md"
    if not partial and not draft.is_file():
        return None
    findings = state_dir / "findings.md"
    return InvestigationOutput(
        findings=findings.read_text() if findings.is_file() else "",
        draft=draft.read_text() if draft.is_file() else "",
        needs_code_fix=bool(data.get("needs_code_fix")),
        partial=partial,
    )


def add_dirs(cfg: Config) -> list[Path]:
    return [cfg.repos_root / r for r in cfg.repos if (cfg.repos_root / r).is_dir()]
```

- [ ] **Step 4: Write `skills/investigate-ticket/SKILL.md`**

````markdown
# Investigate a Support/CDO ticket

You are one step of a scheduled agent. You run headless: nobody reads your chat. Only the files you write in the state folder count.

## Rules
- Read-only. Never post, comment, transition, assign or edit anything in Jira, Slack, GitLab or Datadog. Never send to or change a real customer account. Production logs and data may be read.
- Write files only in the state folder named in the prompt.
- Keep your context small: use Datadog log patterns and limits instead of raw dumps, and read only the relevant parts of files. Send heavy reading (many log lines, many files) to a subagent and keep its summary.
- If you are getting close to the end of your budget or context, stop: write what you have to findings.md, write result.json with "status": "partial", and finish. The next run continues from findings.md.
- Do not mention or tag reviewers or teammates in the draft comment.

## Steps
1. QA THINKING first. At the top of findings.md, write: what is claimed; what you think is really happening (quality hypothesis); what could be wrong with the premise; the risks; what evidence would prove or disprove it.
2. Gather evidence: the ticket, its comments and links (Jira/Confluence read tools); production logs and traces read-only (Datadog: use the facets @service:, @line_id:, @message_id:); the code path in the local repos you were given (Grep/Read, git log/blame).
3. Decide: is this a bug, expected behaviour, or a question with an answer? Does it need a code change, and in which repo?
4. Write findings.md, draft_comment.md and result.json (formats below). Then stop.

## findings.md
- QA THINKING block (step 1).
- Plain explanation in simple English, with a short everyday analogy.
- Technical details: services, code paths (file:line), log evidence with Datadog links, timestamps.
- Risk: who is affected and what could break.
- Open questions.

## draft_comment.md (the first Jira comment, Markdown)
For a bug:

```
<2-4 sentence plain explanation of what is happening and why>

## Bug finding details
- <evidence bullets: what was checked, ids, timestamps, links>

## The actual issue in code
- <file:line and what it does wrong>

## Proposed fix
- <the change, and how it will be tested>
```

For a question: the direct answer first, then "## Details" with the evidence. If the question turns out to be a bug, use the bug format.
Use only `#`/`##` headings, `-` bullets, **bold**, `code`, [links](https://...) and fenced code blocks.

## result.json
```json
{"status": "done", "type": "bug|question", "needs_code_fix": true, "repo": "messaging", "confidence": "high|medium|low", "open_questions": []}
```
Use "status": "partial" when you stopped early.
````

- [ ] **Step 5: Run tests**

Run: `.venv/bin/pytest tests/test_investigate.py -q`
Expected: `4 passed`

- [ ] **Step 6: Commit**

```bash
git add cdo_agent/investigate.py skills tests/test_investigate.py
git commit -m "Add investigation step and investigate-ticket skill"
```

---

### Task 10: Gate 1 reply parsing and messages

**Files:**
- Create: `cdo_agent/gate1.py`, `tests/test_gate1.py`

**Interfaces:**
- Produces: `Decision(action, note, ts, text)`, `parse_reply(text) -> tuple[str | None, str]`, `latest_decision(replies, user_id, after_ts) -> Decision | None`, `summary_text(key, url, summary, ticket_type, needs_code_fix) -> str`, `draft_text(draft) -> str`.

- [ ] **Step 1: Write the failing tests**

`tests/test_gate1.py`:
```python
from cdo_agent.gate1 import latest_decision, parse_reply, summary_text


def test_parse_reply_words():
    assert parse_reply("approve") == ("approve", "")
    assert parse_reply("  Approve ✅") == ("approve", "")
    assert parse_reply("change: add the Datadog link") == ("change", "add the Datadog link")
    assert parse_reply("Change:shorter") == ("change", "shorter")
    assert parse_reply("skip") == ("skip", "")
    assert parse_reply("looks good I think") == (None, "")
    assert parse_reply("change:") == (None, "")


def test_latest_decision_only_counts_my_replies_after_the_draft():
    replies = [
        {"ts": "100.0", "user": "BOT", "bot_id": "B1", "text": "draft"},
        {"ts": "99.0", "user": "U1", "text": "approve"},              # before the draft
        {"ts": "101.0", "user": "U2", "text": "approve"},             # someone else
        {"ts": "102.0", "user": "U1", "text": "change: shorter"},
        {"ts": "103.0", "user": "U1", "text": "hmm"},                 # not a decision
    ]
    d = latest_decision(replies, "U1", after_ts="100.0")
    assert (d.action, d.note, d.ts, d.text) == ("change", "shorter", "102.0", "change: shorter")
    assert latest_decision(replies[:3], "U1", after_ts="100.0") is None


def test_summary_text_has_link_and_reply_options():
    t = summary_text("MES-1", "https://jira/browse/MES-1", "Webhook id", "bug", True)
    assert "MES-1" in t and "https://jira/browse/MES-1" in t
    assert "approve" in t and "change:" in t and "skip" in t
```

- [ ] **Step 2: Run to see it fail**

Run: `.venv/bin/pytest tests/test_gate1.py -q`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `cdo_agent/gate1.py`**

```python
"""Gate 1: the person approves the first Jira comment by replying in the DM thread."""

from __future__ import annotations

import re
from dataclasses import dataclass

_CHANGE = re.compile(r"^change\s*:\s*(.+)$", re.IGNORECASE | re.DOTALL)


@dataclass
class Decision:
    action: str  # approve | change | skip
    note: str
    ts: str
    text: str


def parse_reply(text: str) -> tuple[str | None, str]:
    t = (text or "").strip()
    low = t.lower()
    if low.startswith("approve"):
        return "approve", ""
    if low.startswith("skip"):
        return "skip", ""
    m = _CHANGE.match(t)
    if m and m.group(1).strip():
        return "change", m.group(1).strip()
    return None, ""


def latest_decision(replies: list[dict], user_id: str, after_ts: str) -> Decision | None:
    mine = [r for r in replies
            if r.get("user") == user_id and not r.get("bot_id") and float(r.get("ts", 0)) > float(after_ts)]
    for r in sorted(mine, key=lambda r: float(r["ts"]), reverse=True):
        action, note = parse_reply(r.get("text", ""))
        if action:
            return Decision(action, note, r["ts"], r.get("text", "").strip())
    return None


def summary_text(key: str, url: str, summary: str, ticket_type: str, needs_code_fix: bool) -> str:
    fix = "needs a code fix" if needs_code_fix else "no code change needed"
    return (f":mag: *{key}* — {summary}\n{url}\nType: {ticket_type} · {fix}\n"
            f"The draft first Jira comment is in this thread. Reply in the thread with:\n"
            f"• `approve` — post it, move to In Progress, assign to you\n"
            f"• `change: <what to change>` — I rework the draft\n"
            f"• `skip` — leave this ticket to you")


def draft_text(draft: str) -> str:
    return f"*Draft Jira comment:*\n```\n{draft.strip()}\n```"
```

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest tests/test_gate1.py -q`
Expected: `3 passed`

- [ ] **Step 5: Commit**

```bash
git add cdo_agent/gate1.py tests/test_gate1.py
git commit -m "Add Gate 1 reply parsing and DM messages"
```

---

### Task 11: Runner (one run, one step per ticket)

**Files:**
- Create: `cdo_agent/runner.py`, `tests/test_runner.py`

**Interfaces:**
- Consumes: everything above.
- Produces: `Ctx(cfg, store, jira, slack, claude, now, dry_run, slack_user_id="", jira_account_id="", log=[])`, `run_once(ctx) -> list[str]`, `main(argv=None) -> int` (flags `--dry-run`, `--add KEY`).

- [ ] **Step 1: Write the failing tests**

`tests/test_runner.py`:
```python
import json
from datetime import datetime, timedelta, timezone

from cdo_agent.claude_call import ClaudeResult
from cdo_agent.runner import Ctx, run_once
from cdo_agent.state import StateStore, TicketState

NOW = datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc)


class FakeJira:
    def __init__(self):
        self.search_results = []
        self.issues = {}
        self.comments, self.transitions, self.assigned = [], [], []

    def myself(self):
        return {"accountId": "me"}

    def search(self, jql):
        return self.search_results.pop(0) if self.search_results else []

    def get_issue(self, key):
        return self.issues.get(key, {"key": key, "fields": {"summary": f"{key} summary", "assignee": None,
                                                            "status": {"name": "To Do"}, "issuetype": {"name": "CDO"}}})

    def add_comment(self, key, doc):
        self.comments.append((key, doc))
        return "900"

    def transition_to(self, key, status):
        self.transitions.append((key, status))
        return True

    def assign(self, key, account_id):
        self.assigned.append((key, account_id))


class FakeSlack:
    def __init__(self, members=("U1",)):
        self.members = list(members)
        self.posts = []
        self.thread_replies = []
        self._n = 0

    def lookup_user_id(self, email):
        return "U1"

    def usergroup_members(self, group):
        return self.members

    def post_dm(self, channel, text, thread_ts=None):
        self._n += 1
        self.posts.append((channel, text, thread_ts))
        return "D1", f"{2000 + self._n}.0"

    def replies(self, channel, ts):
        return self.thread_replies


class FakeClaude:
    """Answers by step; for investigation it writes the output files like the real session."""

    def __init__(self, classify='{"type": "bug", "reason": "r"}', slack="[]", partial=False):
        self.classify, self.slack, self.partial = classify, slack, partial
        self.calls = []

    def __call__(self, prompt, model, *, effort=None, allowed_tools=(), add_dirs=(), cwd, max_budget_usd=None):
        self.calls.append({"model": model, "effort": effort, "cwd": cwd, "prompt": prompt})
        if prompt.startswith("Classify"):
            return ClaudeResult(self.classify, 0.01)
        if prompt.startswith("Read-only task"):
            return ClaudeResult(self.slack, 0.02)
        (cwd / "findings.md").write_text("findings")
        if self.partial:
            (cwd / "result.json").write_text(json.dumps({"status": "partial"}))
        else:
            (cwd / "draft_comment.md").write_text("# Bug finding details\nThe id is wrong.")
            (cwd / "result.json").write_text(json.dumps({"status": "done", "needs_code_fix": True}))
        return ClaudeResult("done", 1.0)


def _ctx(cfg, store, jira=None, slack=None, claude=None, now=NOW, dry_run=False):
    return Ctx(cfg=cfg, store=store, jira=jira or FakeJira(), slack=slack or FakeSlack(),
               claude=claude or FakeClaude(), now=now, dry_run=dry_run)


def _seed(store, now=NOW):
    store.write_meta({"last_run_at": (now - timedelta(minutes=30)).isoformat(),
                      "last_slack_read_at": now.isoformat(), "slack_user_id": "U1", "jira_account_id": "me"})


def test_first_run_sets_baseline_and_does_nothing(cfg):
    store = StateStore(cfg.state_dir)
    jira = FakeJira()
    jira.search_results = [[{"key": "MES-1", "fields": {"assignee": None}}]]
    run_once(_ctx(cfg, store, jira=jira))
    assert store.keys() == []
    assert store.read_meta()["last_run_at"] == NOW.isoformat()


def test_new_ticket_is_found_then_classified_then_investigated_and_sent_to_gate1(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    jira, slack, claude = FakeJira(), FakeSlack(), FakeClaude()
    jira.search_results = [[{"key": "MES-1", "fields": {"assignee": None}}], []]
    run_once(_ctx(cfg, store, jira, slack, claude))
    assert store.load("MES-1").step == "classified"          # found + classified in run 1
    run_once(_ctx(cfg, store, jira, slack, claude, now=NOW + timedelta(minutes=30)))
    st = store.load("MES-1")
    assert st.step == "gate1_pending" and st.needs_code_fix is True
    assert st.gate1["channel"] == "D1" and st.gate1["last_seen_ts"] == "2002.0"
    assert "approve" in slack.posts[0][1] and slack.posts[1][2] == "2001.0"   # draft is in the thread
    assert claude.calls[1]["effort"] == "high"
    assert jira.comments == []                                 # nothing posted before approval


def test_operational_ticket_is_skipped_with_a_dm_and_no_jira_write(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    jira, slack = FakeJira(), FakeSlack()
    jira.search_results = [[{"key": "MES-2", "fields": {"assignee": None}}], []]
    run_once(_ctx(cfg, store, jira, slack, FakeClaude(classify='{"type": "operational", "reason": "delete data"}')))
    assert store.load("MES-2").step == "skipped_needs_human"
    assert "needs a human" in slack.posts[0][1] and jira.comments == []


def _pending(store, step="gate1_pending"):
    st = TicketState("MES-1", step=step, ticket_type="bug", summary="s")
    st.gate1 = {"channel": "D1", "ts": "1001.0", "last_seen_ts": "1002.0"}
    store.save(st)
    (store.dir("MES-1") / "draft_comment.md").write_text("# Bug finding details\nThe id is wrong.")


def test_approve_posts_moves_and_assigns_and_records_the_words(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    jira, slack = FakeJira(), FakeSlack()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(cfg, store, jira, slack))
    st = store.load("MES-1")
    assert st.step == "gate1_done"
    assert st.gate1["approved_text"] == "approve" and st.gate1["comment_id"] == "900"
    assert jira.comments[0][1]["content"][0]["type"] == "heading"
    assert jira.transitions == [("MES-1", "In Progress")] and jira.assigned == [("MES-1", "me")]
    assert "focusedCommentId=900" in slack.posts[-1][1]


def test_approve_does_not_post_if_someone_else_took_the_ticket(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    jira, slack = FakeJira(), FakeSlack()
    jira.issues["MES-1"] = {"key": "MES-1", "fields": {"assignee": {"accountId": "ajay"}}}
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(cfg, store, jira, slack))
    assert store.load("MES-1").step == "needs_you" and jira.comments == []


def test_someone_elses_approve_is_ignored(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    jira, slack = FakeJira(), FakeSlack()
    slack.thread_replies = [{"ts": "1003.0", "user": "U9", "text": "approve"}]
    run_once(_ctx(cfg, store, jira, slack))
    assert store.load("MES-1").step == "gate1_pending" and jira.comments == []


def test_change_reworks_with_the_note_and_sends_a_new_draft(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    slack, claude = FakeSlack(), FakeClaude()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "change: add the Datadog link"}]
    run_once(_ctx(cfg, store, slack=slack, claude=claude))
    st = store.load("MES-1")
    assert st.step == "gate1_pending" and st.gate1["last_seen_ts"] == "2001.0"  # newer than the change reply
    assert "add the Datadog link" in claude.calls[0]["prompt"] and claude.calls[0]["effort"] == "medium"
    assert slack.posts[-1][2] == "1001.0"


def test_dry_run_approve_writes_nothing_to_jira(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    jira, slack = FakeJira(), FakeSlack()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(cfg, store, jira, slack, dry_run=True))
    assert store.load("MES-1").step == "gate1_done_dry_run" and jira.comments == [] and jira.assigned == []


def test_budget_blocked_makes_no_claude_calls(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1"))
    store.costs_path.write_text(json.dumps({"date": NOW.date().isoformat(), "cost_usd": 19.0}) + "\n")
    claude = FakeClaude()
    slack = FakeSlack()
    run_once(_ctx(cfg, store, slack=slack, claude=claude))
    run_once(_ctx(cfg, store, slack=slack, claude=claude, now=NOW + timedelta(minutes=30)))
    assert claude.calls == [] and store.load("MES-1").step == "new"
    assert [p[1] for p in slack.posts if "budget" in p[1]] != [] and len(slack.posts) == 1  # one note per day


def test_three_failures_in_a_row_mark_needs_you(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug", failures=2))

    class Broken(FakeJira):
        def get_issue(self, key):
            raise RuntimeError("jira down")

    slack = FakeSlack()
    run_once(_ctx(cfg, store, jira=Broken(), slack=slack))
    st = store.load("MES-1")
    assert st.step == "needs_you" and st.failures == 3 and "jira down" in slack.posts[-1][1]


def test_cdo_paused_when_not_in_rotation(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    jira = FakeJira()
    queries = []
    jira.search = lambda jql: queries.append(jql) or []
    run_once(_ctx(cfg, store, jira=jira, slack=FakeSlack(members=["U2"])))
    assert len(queries) == 1 and "Support Ticket" in queries[0]


def test_slack_intake_adds_known_project_keys_and_dms_untracked(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    meta = store.read_meta()
    meta["last_slack_read_at"] = (NOW - timedelta(hours=3)).isoformat()
    store.write_meta(meta)
    items = [{"channel": "C1", "ts": "1.0", "jira_key": "MES-5", "summary": "x", "permalink": ""},
             {"channel": "C1", "ts": "2.0", "jira_key": None, "summary": "please check sms", "permalink": "https://p"}]
    slack = FakeSlack()
    run_once(_ctx(cfg, store, slack=slack, claude=FakeClaude(slack=json.dumps(items))))
    assert store.load("MES-5").source == "slack"
    assert any("please check sms" in p[1] for p in slack.posts)
    assert store.read_meta()["last_slack_read_at"] == NOW.isoformat()
```

- [ ] **Step 2: Run to see it fail**

Run: `.venv/bin/pytest tests/test_runner.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'cdo_agent.runner'`

- [ ] **Step 3: Implement `cdo_agent/runner.py`**

```python
"""One scheduled run: find new tickets, move each ticket one step forward, then exit.

    .venv/bin/python -m cdo_agent.runner              # normal run (launchd)
    .venv/bin/python -m cdo_agent.runner --dry-run    # state-dry-run/, DMs only, no Jira writes
    .venv/bin/python -m cdo_agent.runner --add MES-1  # add an existing ticket, then exit
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from cdo_agent import budget, classify, gate1, intake, investigate, slack_intake
from cdo_agent.adf import md_to_adf
from cdo_agent.claude_call import ClaudeError, run_claude
from cdo_agent.config import Config, ConfigError, load_config
from cdo_agent.jira import JiraClient, assignee_id, issue_brief
from cdo_agent.slack import SlackClient
from cdo_agent.state import AlreadyRunning, StateStore, TicketState

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "investigate-ticket" / "SKILL.md"


@dataclass
class Ctx:
    cfg: Config
    store: StateStore
    jira: object
    slack: object
    claude: Callable
    now: datetime
    dry_run: bool
    slack_user_id: str = ""
    jira_account_id: str = ""
    log: list = field(default_factory=list)

    def say(self, msg: str) -> None:
        self.log.append(msg)
        print(f"{self.now.isoformat(timespec='seconds')} {msg}", flush=True)

    def url(self, key: str) -> str:
        return f"{self.cfg.jira_base_url}/browse/{key}"

    def dm(self, text: str, thread: tuple[str, str] | None = None) -> tuple[str, str]:
        if thread:
            return self.slack.post_dm(thread[0], text, thread_ts=thread[1])
        return self.slack.post_dm(self.slack_user_id, text)


def _band(ctx: Ctx) -> str:
    return budget.band(budget.spent_today(ctx.store.costs_path, ctx.now.date()), ctx.cfg.daily_cap_usd)


def _ask_claude(ctx: Ctx, step: str, key: str, prompt: str, cwd: Path, *, tools=(), add_dirs=(), effort=None) -> str:
    model, default_effort = ctx.cfg.model_for(step)
    effort = effort or default_effort
    remaining = max(ctx.cfg.daily_cap_usd - budget.spent_today(ctx.store.costs_path, ctx.now.date()), 0.0)
    try:
        res = ctx.claude(prompt, model, effort=effort, allowed_tools=tools, add_dirs=add_dirs,
                         cwd=cwd, max_budget_usd=remaining)
    except ClaudeError as e:
        budget.record(ctx.store.costs_path, key=key, step=step, model=model, effort=effort,
                      cost_usd=e.cost_usd, now=ctx.now)
        raise
    budget.record(ctx.store.costs_path, key=key, step=step, model=model, effort=effort,
                  cost_usd=res.cost_usd, now=ctx.now)
    return res.text


def _add(ctx: Ctx, key: str, source: str) -> None:
    if ctx.store.load(key) is None:
        st = TicketState(key, source=source)
        st.log(f"found via {source}", ctx.now)
        ctx.store.save(st)
        ctx.say(f"{key}: new ticket (via {source})")


def step_new(ctx: Ctx, st: TicketState) -> None:
    if _band(ctx) == "blocked":
        ctx.say(f"{st.key}: budget used up, classify later")
        return
    issue = ctx.jira.get_issue(st.key)
    st.summary = (issue.get("fields") or {}).get("summary", "")
    text = _ask_claude(ctx, "classify", st.key, classify.build_prompt(issue_brief(issue)), ctx.store.dir(st.key))
    st.ticket_type, st.reason = classify.parse(text)
    st.log(f"classified {st.ticket_type}: {st.reason}", ctx.now)
    if st.ticket_type in ("operational", "unsure"):
        ctx.dm(f":raised_hand: *{st.key}* needs a human ({st.ticket_type}): {st.reason}\n{ctx.url(st.key)}")
        st.step = "skipped_needs_human"
    else:
        st.step = "classified"


def _run_investigation(ctx: Ctx, st: TicketState, note: str | None = None):
    step = "rework" if note else "investigate"
    _, effort = ctx.cfg.model_for(step)
    if _band(ctx) == "lower_effort" and effort:
        effort = budget.lower(effort)
    d = ctx.store.dir(st.key)
    (d / "result.json").unlink(missing_ok=True)
    issue = ctx.jira.get_issue(st.key)
    prompt = investigate.build_prompt(st.key, issue_brief(issue, max_comments=20), SKILL, d, note)
    _ask_claude(ctx, step, st.key, prompt, d, tools=investigate.TOOLS,
                add_dirs=investigate.add_dirs(ctx.cfg), effort=effort)
    out = investigate.read_outputs(d)
    if out is None:
        raise RuntimeError("investigation ended without result.json and draft_comment.md")
    return out


def step_investigate(ctx: Ctx, st: TicketState) -> None:
    if _band(ctx) in ("no_new_investigations", "blocked"):
        ctx.say(f"{st.key}: budget band {_band(ctx)}, investigation waits")
        return
    st.step = "investigating"
    out = _run_investigation(ctx, st)
    if out.partial:
        st.log("investigation partial, continues next run", ctx.now)
        return
    st.needs_code_fix = out.needs_code_fix
    thread = ctx.dm(gate1.summary_text(st.key, ctx.url(st.key), st.summary, st.ticket_type or "", out.needs_code_fix))
    _, draft_ts = ctx.dm(gate1.draft_text(out.draft), thread=thread)
    st.gate1 = {"channel": thread[0], "ts": thread[1], "last_seen_ts": draft_ts}
    st.step = "gate1_pending"
    st.log("gate 1 draft sent", ctx.now)


def step_gate1(ctx: Ctx, st: TicketState) -> None:
    g = st.gate1
    thread = (g["channel"], g["ts"])
    decision = gate1.latest_decision(ctx.slack.replies(*thread), ctx.slack_user_id, after_ts=g["last_seen_ts"])
    if decision is None:
        return
    st.log(f'user replied "{decision.text}"', ctx.now)
    if decision.action == "skip":
        st.step = "skipped_by_user"
        ctx.dm("OK, leaving this ticket to you.", thread)
        return
    if decision.action == "change":
        if _band(ctx) in ("no_new_investigations", "blocked"):
            ctx.say(f"{st.key}: change requested but budget band is {_band(ctx)}; retry next run")
            return
        out = _run_investigation(ctx, st, note=decision.note)
        if out.partial:
            return
        _, draft_ts = ctx.dm(gate1.draft_text(out.draft), thread)
        g["last_seen_ts"] = draft_ts
        return
    issue = ctx.jira.get_issue(st.key)
    owner = assignee_id(issue)
    if owner not in (None, ctx.jira_account_id):
        st.step = "needs_you"
        ctx.dm(f"{st.key} is now assigned to someone else, so I did not post anything.", thread)
        return
    g.update({"approved_text": decision.text, "approved_ts": decision.ts, "approved_at": ctx.now.isoformat()})
    if ctx.dry_run:
        st.step = "gate1_done_dry_run"
        ctx.dm("Dry run: approved, but nothing was posted to Jira.", thread)
        return
    if not g.get("comment_id"):
        draft = (ctx.store.dir(st.key) / "draft_comment.md").read_text()
        g["comment_id"] = ctx.jira.add_comment(st.key, md_to_adf(draft))
        ctx.store.save(st)  # never post twice, even if a later call fails
    moved = ctx.jira.transition_to(st.key, ctx.cfg.in_progress_status)
    if owner is None:
        ctx.jira.assign(st.key, ctx.jira_account_id)
    st.step = "gate1_done"
    note = "" if moved else f"\nI could not move it to {ctx.cfg.in_progress_status}; please move it by hand."
    ctx.dm(f"Posted: {ctx.url(st.key)}?focusedCommentId={g['comment_id']}{note}", thread)


STEPS = {"new": step_new, "classified": step_investigate, "investigating": step_investigate,
         "gate1_pending": step_gate1}


def _slack_intake(ctx: Ctx, meta: dict, in_rotation: bool) -> None:
    since = datetime.fromisoformat(meta.get("last_slack_read_at") or meta["last_run_at"])
    group = ctx.cfg.cdo_usergroup_id if in_rotation else None
    prompt = slack_intake.build_prompt(ctx.cfg.slack_channels, since, ctx.slack_user_id, group)
    text = _ask_claude(ctx, "slack_intake", "_slack", prompt, ctx.store.state_dir, tools=slack_intake.TOOLS)
    for item in slack_intake.parse_items(text):
        key = slack_intake.ticket_key(item, ctx.cfg.jira_project)
        if key is None:
            ctx.dm(f"Untracked request in <#{item['channel']}>: {item.get('summary', '')}\n"
                   f"{item.get('permalink', '')}\nCreate a ticket if it needs one.")
            continue
        if ctx.store.load(key) is not None:
            continue
        f = ctx.jira.get_issue(key).get("fields") or {}
        if (f.get("status") or {}).get("name") in ctx.cfg.done_statuses:
            continue
        if (f.get("issuetype") or {}).get("name") == ctx.cfg.cdo_issue_type and not in_rotation:
            continue
        if ((f.get("assignee") or {}).get("accountId")) not in (None, ctx.jira_account_id):
            continue
        _add(ctx, key, "slack")
    meta["last_slack_read_at"] = ctx.now.isoformat()


def _advance_all(ctx: Ctx) -> None:
    for key in ctx.store.keys():
        st = ctx.store.load(key)
        if st.step not in STEPS:
            continue
        try:
            STEPS[st.step](ctx, st)
            st.failures = 0
        except Exception as e:  # one ticket's failure must not stop the others
            st.failures += 1
            st.log(f"error: {e}", ctx.now)
            ctx.say(f"{key}: error ({st.failures}x): {e}")
            if st.failures >= ctx.cfg.max_failures:
                st.step = "needs_you"
                try:
                    ctx.dm(f":warning: *{key}* failed {st.failures} runs in a row: {str(e)[:300]}\n"
                           f"State: {ctx.store.dir(key) / 'state.json'}")
                except Exception as dm_error:
                    ctx.say(f"{key}: could not send the failure DM: {dm_error}")
        ctx.store.save(st)


def run_once(ctx: Ctx) -> list[str]:
    meta = ctx.store.read_meta()
    if not meta.get("slack_user_id"):
        meta["slack_user_id"] = ctx.slack.lookup_user_id(ctx.cfg.email)
    if not meta.get("jira_account_id"):
        meta["jira_account_id"] = ctx.jira.myself()["accountId"]
    ctx.slack_user_id, ctx.jira_account_id = meta["slack_user_id"], meta["jira_account_id"]
    if "last_run_at" not in meta:
        meta["last_run_at"] = meta["last_slack_read_at"] = ctx.now.isoformat()
        ctx.store.write_meta(meta)
        ctx.say("First run: starting from now. Add an existing ticket with --add KEY.")
        return ctx.log
    if _band(ctx) == "blocked" and meta.get("budget_note_date") != ctx.now.date().isoformat():
        ctx.dm(f":money_with_wings: Today's Claude budget (${ctx.cfg.daily_cap_usd:.0f}) is over 90% used. "
               "No new Claude calls until tomorrow; replies to drafts still work.")
        meta["budget_note_date"] = ctx.now.date().isoformat()
    since = datetime.fromisoformat(meta["last_run_at"])
    in_rotation = ctx.slack_user_id in ctx.slack.usergroup_members(ctx.cfg.cdo_usergroup_id)
    for key in intake.collect_jira(ctx.jira, ctx.cfg, since, in_rotation, ctx.jira_account_id):
        _add(ctx, key, "jira")
    if slack_intake.due(meta, ctx.now, ctx.cfg.slack_interval_hours) and _band(ctx) != "blocked":
        try:
            _slack_intake(ctx, meta, in_rotation)
        except Exception as e:
            ctx.say(f"slack intake failed, retrying next run: {e}")
    _advance_all(ctx)
    meta["last_run_at"] = ctx.now.isoformat()
    ctx.store.write_meta(meta)
    return ctx.log


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="messaging-cdo-agent: one run")
    parser.add_argument("--dry-run", action="store_true", help="use state-dry-run/, DM only, never write to Jira")
    parser.add_argument("--add", metavar="KEY", help="add an existing ticket, then exit")
    args = parser.parse_args(argv)
    try:
        cfg = load_config(ROOT)
    except ConfigError as e:
        print(f"Config error: {e}", file=sys.stderr)
        return 2
    store = StateStore(cfg.root / ("state-dry-run" if args.dry_run else "state"))
    try:
        with store.lock():
            now = datetime.now().astimezone()
            if args.add:
                st = TicketState(args.add.strip().upper(), source="manual")
                if store.load(st.key) is None:
                    st.log("added by hand", now)
                    store.save(st)
                print(f"{st.key} is queued; the next run picks it up.")
                return 0
            ctx = Ctx(cfg=cfg, store=store,
                      jira=JiraClient(cfg.jira_base_url, cfg.atlassian_email, cfg.atlassian_api_token),
                      slack=SlackClient(cfg.slack_bot_token), claude=run_claude, now=now, dry_run=args.dry_run)
            run_once(ctx)
    except AlreadyRunning:
        print("Another run is in progress; exiting.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest tests/test_runner.py -q`
Expected: `12 passed`

- [ ] **Step 5: Run the full suite**

Run: `.venv/bin/pytest -q`
Expected: all pass (`53 passed`)

- [ ] **Step 6: Commit**

```bash
git add cdo_agent/runner.py tests/test_runner.py
git commit -m "Add runner: intake, classify, investigate and Gate 1, one step per run"
```

---

### Task 12: Setup checks, launchd install and README (reusable by teammates)

**Files:**
- Create: `cdo_agent/doctor.py`, `cdo_agent/install_launchd.py`, `install.sh`, `README.md`, `tests/test_install_launchd.py`

**Interfaces:**
- Consumes: `load_config`, `JiraClient`, `SlackClient`
- Produces: `calendar_intervals(weekdays, start_hour, end_hour, every_minutes) -> list[dict]`, `build_plist(*, label, python, root, claude_dir, log_path, intervals) -> bytes`, `job_label() -> str`, `install_launchd.main(argv) -> int` (`--install` / `--uninstall`), `doctor.main() -> int`.

- [ ] **Step 1: Write the failing tests**

`tests/test_install_launchd.py`:
```python
import plistlib
from pathlib import Path

from cdo_agent.install_launchd import build_plist, calendar_intervals, job_label


def test_intervals_every_30_min_inclusive_end_hour():
    iv = calendar_intervals([1], 8, 19, 30)
    assert iv[0] == {"Weekday": 1, "Hour": 8, "Minute": 0}
    assert iv[-1] == {"Weekday": 1, "Hour": 19, "Minute": 0}
    assert len(iv) == 23
    assert len(calendar_intervals([1, 2, 3, 4, 5], 8, 19, 30)) == 115


def test_plist_runs_the_runner_from_this_project_with_claude_on_path():
    data = plistlib.loads(build_plist(label="com.me.messaging-cdo-agent", python=Path("/p/.venv/bin/python"),
                                      root=Path("/p"), claude_dir=Path("/n/bin"), log_path=Path("/l.log"),
                                      intervals=[{"Weekday": 1, "Hour": 8, "Minute": 0}]))
    assert data["ProgramArguments"] == ["/p/.venv/bin/python", "-m", "cdo_agent.runner"]
    assert data["WorkingDirectory"] == "/p"
    assert data["EnvironmentVariables"]["PATH"].startswith("/n/bin:")
    assert data["StandardOutPath"] == "/l.log"
    assert data["StartCalendarInterval"][0]["Hour"] == 8


def test_label_uses_the_mac_user(monkeypatch):
    monkeypatch.setattr("getpass.getuser", lambda: "alex")
    assert job_label() == "com.alex.messaging-cdo-agent"
```

- [ ] **Step 2: Run to see it fail**

Run: `.venv/bin/pytest tests/test_install_launchd.py -q`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `cdo_agent/install_launchd.py`**

```python
"""Generate and load the launchd job for whoever runs it (path, claude location and hours from their machine)."""

from __future__ import annotations

import argparse
import getpass
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

from cdo_agent.config import ConfigError, load_config

ROOT = Path(__file__).resolve().parents[1]
LOG = Path.home() / "Library" / "Logs" / "messaging-cdo-agent.log"


def job_label() -> str:
    return f"com.{getpass.getuser()}.messaging-cdo-agent"


def calendar_intervals(weekdays, start_hour: int, end_hour: int, every_minutes: int) -> list[dict]:
    out = []
    for wd in weekdays:
        minute = start_hour * 60
        while minute <= end_hour * 60:
            out.append({"Weekday": wd, "Hour": minute // 60, "Minute": minute % 60})
            minute += every_minutes
    return out


def build_plist(*, label, python, root, claude_dir, log_path, intervals) -> bytes:
    return plistlib.dumps({
        "Label": label,
        "ProgramArguments": [str(python), "-m", "cdo_agent.runner"],
        "WorkingDirectory": str(root),
        "EnvironmentVariables": {"PATH": f"{claude_dir}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
        "StartCalendarInterval": intervals,
        "StandardOutPath": str(log_path),
        "StandardErrorPath": str(log_path),
        "RunAtLoad": False,
    })


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--install", action="store_true")
    group.add_argument("--uninstall", action="store_true")
    args = parser.parse_args(argv)
    label = job_label()
    plist_path = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", domain, str(plist_path)], capture_output=True)
    if args.uninstall:
        plist_path.unlink(missing_ok=True)
        print(f"Removed {plist_path}")
        return 0
    claude = shutil.which("claude")
    if not claude:
        print("Cannot find the claude CLI on PATH.", file=sys.stderr)
        return 1
    try:
        cfg = load_config(ROOT)
    except ConfigError as e:
        print(f"Config error: {e}", file=sys.stderr)
        return 2
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    plist_path.write_bytes(build_plist(
        label=label, python=ROOT / ".venv" / "bin" / "python", root=ROOT, claude_dir=Path(claude).parent,
        log_path=LOG, intervals=calendar_intervals(cfg.weekdays, cfg.start_hour, cfg.end_hour, cfg.every_minutes)))
    subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)], check=True)
    print(f"Installed {label}: every {cfg.every_minutes} min, {cfg.start_hour}:00-{cfg.end_hour}:00, "
          f"weekdays {list(cfg.weekdays)}. Log: {LOG}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 4: Implement `cdo_agent/doctor.py`**

```python
"""Check a person's setup before installing the schedule: config, Jira, Slack, CDO group, claude CLI, repos."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from cdo_agent.config import ConfigError, load_config
from cdo_agent.jira import JiraClient
from cdo_agent.slack import SlackClient

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    try:
        cfg = load_config(ROOT)
    except ConfigError as e:
        print(f"FAIL config: {e}")
        return 1
    ok = True

    def check(name, fn):
        nonlocal ok
        try:
            print(f"OK   {name}: {fn()}")
        except Exception as e:
            ok = False
            print(f"FAIL {name}: {e}")

    jira = JiraClient(cfg.jira_base_url, cfg.atlassian_email, cfg.atlassian_api_token)
    slack = SlackClient(cfg.slack_bot_token)
    check("Jira login", lambda: jira.myself()["displayName"])
    check("Slack user", lambda: slack.lookup_user_id(cfg.email))
    check("CDO group", lambda: "member now" if slack.lookup_user_id(cfg.email)
          in slack.usergroup_members(cfg.cdo_usergroup_id) else "not a member now (CDO tickets paused until you are)")
    check("claude CLI", lambda: subprocess.run(["claude", "--version"], capture_output=True, text=True,
                                               check=True).stdout.strip())
    found = [r for r in cfg.repos if (cfg.repos_root / r).is_dir()]
    print(f"INFO repos under {cfg.repos_root}: {', '.join(found) or 'none (investigation reads no code)'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 5: Write `install.sh`**

```bash
#!/bin/bash
# Set up messaging-cdo-agent for the person running it.
#   ./install.sh              first time: creates config files to edit; second time: checks and installs the schedule
#   ./install.sh --uninstall  removes the schedule
set -euo pipefail
cd "$(dirname "$0")"

if [[ "${1:-}" == "--uninstall" ]]; then
  .venv/bin/python -m cdo_agent.install_launchd --uninstall
  exit 0
fi

[[ -d .venv ]] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt

created=0
if [[ ! -f config/profile.yaml ]]; then
  cp config/profile.example.yaml config/profile.yaml
  echo "Created config/profile.yaml: set your email, name and repos_root."
  created=1
fi
if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "Created .env: add your Atlassian API token and the Slack bot token."
  created=1
fi
if [[ $created == 1 ]]; then
  echo "Then run ./install.sh again."
  exit 0
fi

.venv/bin/python -m cdo_agent.doctor
.venv/bin/python -m cdo_agent.install_launchd --install
echo "Next: .venv/bin/python -m cdo_agent.runner --dry-run --add MES-1234 && .venv/bin/python -m cdo_agent.runner --dry-run"
```

Then: `chmod +x install.sh`

- [ ] **Step 6: Write `README.md`**

````markdown
# messaging-cdo-agent

A local agent that picks up your Messaging Support and CDO tickets, investigates them, and drafts the first Jira comment for you to approve in a Slack DM. It never merges, never deploys, and never writes to production.

## Set up (anyone on the team)

1. Clone this repo and run `./install.sh`. It creates `config/profile.yaml` and `.env`.
2. In `config/profile.yaml`, set `person.email`, `display_name` and `repos_root` (the folder with your local clones). Change the `team` block only if you are not on Messaging.
3. In `.env`, add your own Atlassian API token and the shared Slack bot token.
4. Run `./install.sh` again. It checks Jira, Slack, your CDO group membership and the `claude` CLI, then installs a launchd job that runs every 30 min, Mon–Fri 08:00–19:00.

Your Slack and Jira ids are looked up from your email and token; nothing personal is in the code.

## How it works

- **Support tickets** (new MES "Support Ticket", unassigned or yours) are always picked up.
- **CDO tickets** are picked up only while you are in @messaging-cdo, and only when unassigned or yours.
- The Slack channels in your profile are read every 2 hours, to catch requests that never became a ticket.
- For each ticket it classifies the request (bug, question, or operational). Operational and unclear requests get a DM saying a human is needed. Bugs and questions are investigated, and the draft comment comes to your DM.
- Reply in the DM thread with `approve` (post the comment, move to In Progress, assign to you), `change: <what to change>`, or `skip`.
- Cost cap: $20/day (`config/settings.yaml`). The log is at `~/Library/Logs/messaging-cdo-agent.log`; costs are in `state/_costs.jsonl`.

## Commands

```bash
.venv/bin/python -m cdo_agent.runner --dry-run --add MES-1234   # queue an existing ticket in the dry-run state
.venv/bin/python -m cdo_agent.runner --dry-run                  # one run: DMs only, never writes to Jira
.venv/bin/python -m cdo_agent.runner --add MES-1234             # queue an existing ticket for real
./install.sh --uninstall                                        # stop the schedule
.venv/bin/pytest -q                                             # tests
```
````

- [ ] **Step 7: Run tests**

Run: `.venv/bin/pytest -q`
Expected: all pass (`56 passed`)

- [ ] **Step 8: Commit**

```bash
git add cdo_agent/doctor.py cdo_agent/install_launchd.py install.sh README.md tests/test_install_launchd.py
git commit -m "Add setup checks, launchd install and README for any teammate"
```

---

### Task 13: Live dry run on real tickets (manual, with the person)

No code. This proves Phase 1 against real Jira/Slack before the schedule is trusted.

- [ ] **Step 1: Set up as a teammate would**

Run `./install.sh` and fill in `config/profile.yaml` and `.env`. Run `./install.sh` again.
Expected: doctor prints `OK` for Jira login, Slack user, CDO group and the claude CLI, and the launchd job is installed. Then `launchctl print gui/$(id -u)/com.$(whoami).messaging-cdo-agent | head -20` shows the job.

- [ ] **Step 2: Unload the schedule during the dry run**

Run: `./install.sh --uninstall` (so a scheduled real run can't overlap the test).

- [ ] **Step 3: Baseline, then queue the two example tickets**

```bash
.venv/bin/python -m cdo_agent.runner --dry-run                      # first run: baseline only
.venv/bin/python -m cdo_agent.runner --dry-run --add MES-5291
.venv/bin/python -m cdo_agent.runner --dry-run --add MES-5218
.venv/bin/python -m cdo_agent.runner --dry-run                      # classify
.venv/bin/python -m cdo_agent.runner --dry-run                      # investigate + Gate 1 DMs
```
Expected: two DMs, each with a ticket summary and a draft in the thread. `state-dry-run/MES-5291/findings.md` starts with a QA THINKING block. `state-dry-run/_costs.jsonl` has one line per Claude call.

- [ ] **Step 4: Compare drafts with the real comments**

Compare `state-dry-run/MES-5291/draft_comment.md` with the real first comment on MES-5291 (focusedCommentId=1921976), and the MES-5218 draft with its real answer (carrier-side rejection, no code change). Record differences in `ticket-notes/messaging-cdo-agent.md`. Fix the skill if it misses something important, then rerun with a `change:` reply.

- [ ] **Step 5: Exercise the gate replies in the DM**

Reply `change: shorter` on one draft and run again: a new draft appears in the same thread. Reply `approve` and run again: the DM says "Dry run: approved, but nothing was posted to Jira", and Jira is unchanged. Reply `skip` on the other and run again: the state is `skipped_by_user`.

- [ ] **Step 6: Reinstall the schedule**

Only after the person confirms the dry-run results: run `./install.sh`, and record the date in `ticket-notes/messaging-cdo-agent.md`.
