"""Load config/profile.yaml (personal + team), config/settings.yaml (shared) and .env."""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import yaml
from dotenv import load_dotenv

# claude.ai connector tool-name prefixes; override in config/settings.yaml `connectors:`.
DEFAULT_CONNECTORS = {"atlassian": "mcp__claude_ai_Atlassian_Rovo_2", "datadog": "mcp__claude_ai_Datadog",
                      "slack": "mcp__claude_ai_Slack"}
ENV_VARS = ("JIRA_BASE_URL", "ATLASSIAN_EMAIL", "ATLASSIAN_API_TOKEN", "SLACK_BOT_TOKEN")


ATTENTION_MODES = ("always_ask", "ask_when_unsure", "just_tell_me")
CHECKINS = ("plan",)
# Ad-hoc task steps use these models when settings.yaml has no entry of their own.
# New steps do the same for older settings files that predate them.
MODEL_FALLBACK = {"task_plan": "investigate", "task_work": "investigate", "task_rework": "rework",
                  "plan": "investigate", "investigate_deep": "investigate", "rework_text": "rework",
                  "fix_plan": "investigate", "fix": "investigate", "fix_deep": "investigate", "fix_rework": "rework",
                  "canary_promote": "rework", "reply_intent": "classify",
                  "answer": "rework"}
# Most one Claude call may spend, per step (USD). Override in settings.yaml `step_caps_usd`.
DEFAULT_STEP_CAPS = {"classify": 0.10, "slack_intake": 0.15, "plan": 1.0, "investigate": 4.0,
                     "investigate_deep": 7.0, "rework_text": 0.30, "rework": 1.5, "task_plan": 1.0,
                     "task_work": 3.0, "task_rework": 1.0, "fix_plan": 1.0, "fix": 6.0, "fix_deep": 7.0,
                     "fix_rework": 2.0, "canary_promote": 2.0, "reply_intent": 0.05, "answer": 0.5}
DEFAULT_TASK_STAGING_URL = "https://app.example.com"


class ConfigError(Exception):
    pass


def _staging_url(value) -> str:
    """The base URL ad-hoc task checks run against: https and a staging host, never production."""
    url = str(value or DEFAULT_TASK_STAGING_URL).strip().rstrip("/")
    parts = urlparse(url)
    if parts.scheme != "https" or "staging" not in (parts.hostname or ""):
        raise ConfigError(f"tasks.staging_url must be an https staging host (for example "
                          f"{DEFAULT_TASK_STAGING_URL}), got {url!r}")
    return url


@dataclass(frozen=True)
class ValidationSettings:
    canary_root: Path
    projects: dict
    max_wait_hours: float = 48
    check_timeout_minutes: int = 15
    auto_watch: bool = False  # enrol approved code-fix tickets on their own; --watch by hand always works


# Files a Phase 2 fix may not touch without the person's go-ahead (fnmatch on the repo path; `*` also matches `/`).
GUARDED_DEFAULT = (".gitlab-ci.yml", "*/.gitlab-ci.yml", ".gitlab/*", "*yarn.lock", "*pnpm-lock.yaml",
                   "*package-lock.json", "*migrations/*", "*/migrate/*", "*auth*", "*permission*")
# What counts as a test file (the new or changed ones are the red -> green proof).
TEST_GLOBS_DEFAULT = ("*.test.*", "*.spec.*", "*/__tests__/*", "*/tests/*", "*/test/*", "test_*.py", "*/test_*.py",
                      "*_test.py", "*_spec.rb")


@dataclass(frozen=True)
class RepoFix:
    """How Phase 2 builds, tests and opens an MR in one repo (settings.yaml phase2.repos.<name>)."""
    name: str
    project: str                    # GitLab project path, for the MR
    default_branch: str = "main"
    install: tuple = ()             # argv
    checks: tuple = ()              # ((label, argv), ...): the full test / lint / typecheck commands
    test_one: tuple = ()            # argv with "{files}": run only the new or changed test files
    test_globs: tuple = TEST_GLOBS_DEFAULT
    guarded: tuple = GUARDED_DEFAULT
    check_kind: str = ""            # frontend | backend | "" (no live check)
    local_run: dict = field(default_factory=dict)  # hydra: {command, ready_path, timeout_s}


@dataclass(frozen=True)
class Phase2Settings:
    enabled: bool = False
    repos: dict = field(default_factory=dict)  # name -> RepoFix
    max_files: int = 15
    max_lines: int = 600
    keep_days: float = 7           # a skipped fix keeps its worktree this long
    fix_timeout_s: int = 3600
    canary_project: str = ""       # GitLab project of the Frontend Test (canary MR); "" = no canary MRs
    canary_branch: str = "main"
    skills: dict = field(default_factory=dict)  # repo name | "canary" -> SKILL.md the fix session Reads
    qodo_enabled: bool = True      # local Qodo review of the fix before the review message
    qodo_timeout_minutes: int = 10
    qodo_binary: str = "~/.qodo/bin/qodo"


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
    slack_bot_token: str  # shared bot (same app as Frontend_Test)
    review_channel_id: str | None  # where review messages go; None = DM the person
    connectors: dict
    repo_paths: dict = field(default_factory=dict)  # name -> path, for checkouts outside repos_root
    # How much the person reviews, per step: always_ask | ask_when_unsure | just_tell_me
    attention: dict = field(default_factory=lambda: {"jira_comment": "always_ask"})
    # Progress check-ins even when the setting would go ahead; "plan" = review the plan before digging in
    checkins: tuple = ()
    max_parallel: int = 1  # fresh investigations run at the same time in one run
    validation: ValidationSettings = field(default_factory=lambda: ValidationSettings(canary_root=Path("."), projects={}))
    task_staging_url: str = DEFAULT_TASK_STAGING_URL  # CANARY_BASE_URL for checks an ad-hoc task runs
    task_followup_days: float = 3  # how long a drafted task still takes `change:` replies
    review_comment_watch_days: float = 3  # default for task_followup_days; a future MR review-comment watch uses it too
    step_caps_usd: dict = field(default_factory=lambda: dict(DEFAULT_STEP_CAPS))
    idle_hours: float = 3  # working hours of silence before a thread waiting for a reply is left alone
    slack_direct_interval_hours: float = 0.5  # read interval when the bot reads every channel itself (free)
    ack_watch_hours: float = 3  # working hours a thread is still watched after "looks good" / a thumbs-up
    phase2: Phase2Settings = field(default_factory=Phase2Settings)  # the bot fixes the bug and drafts the MR (off)
    daily_status_time: tuple = (8, 0)  # (hour, minute) local: the daily CDO / support status post goes out at the first run after
    channel_use: dict = field(default_factory=dict)  # channel id -> "support" | "cdo"; a channel not listed is cdo

    @property
    def support_channels(self) -> tuple[tuple[str, str], ...]:
        return tuple(c for c in self.slack_channels if self.channel_use.get(c[1], "cdo") == "support")

    @property
    def cdo_channels(self) -> tuple[tuple[str, str], ...]:
        return tuple(c for c in self.slack_channels if self.channel_use.get(c[1], "cdo") != "support")

    @property
    def state_dir(self) -> Path:
        return self.root / "state"

    def repo_path(self, name: str) -> Path:
        return self.repo_paths.get(name) or self.repos_root / name

    def step_cap(self, step: str) -> float | None:
        return self.step_caps_usd.get(step)

    def model_for(self, step: str) -> tuple[str, str | None]:
        m = self.models.get(step) or self.models[MODEL_FALLBACK.get(step, step)]
        return m["model"], m.get("effort")


def _read_yaml(path: Path) -> dict:
    if not path.is_file():
        raise ConfigError(f"missing {path} (run ./install.sh)")
    return yaml.safe_load(path.read_text()) or {}


# Phase 3 keys a person may set in config/profile.yaml; the projects stay shared in config/settings.yaml.
PERSONAL_VALIDATION_KEYS = {"auto_watch", "canary_root"}


def _validation_settings(v: dict) -> ValidationSettings:
    projects = {}
    for name, p in (v.get("projects") or {}).items():
        p = p or {}
        if not str(p.get("path") or "").strip():
            raise ConfigError(f"validation.projects.{name}: set `path` (the GitLab project path) in config/settings.yaml")
        hosts = tuple(p.get("preview_hosts") or ())
        for pat in hosts:
            try:
                re.compile(str(pat))
            except re.error as e:
                raise ConfigError(f"validation.projects.{name}.preview_hosts: {pat!r} is not a valid regex ({e})") from e
        projects[str(name)] = {"path": str(p["path"]), "preview_marker": p.get("preview_marker"),
                               "preview_hosts": tuple(str(h) for h in hosts),
                               "staging_job": str(p.get("staging_job", "")),
                               "staging_url": str(p.get("staging_url") or "")}
    auto_watch = v.get("auto_watch", False)
    if not isinstance(auto_watch, bool):
        raise ConfigError(f"validation.auto_watch must be true or false (got {auto_watch!r})")
    return ValidationSettings(
        canary_root=Path(os.path.expanduser(str(v.get("canary_root", "~/Documents")))),
        projects=projects,
        max_wait_hours=float(v.get("max_wait_hours", 48)),
        check_timeout_minutes=int(v.get("check_timeout_minutes", 15)),
        auto_watch=auto_watch,
    )


def _argv(value, where: str) -> tuple:
    if isinstance(value, (list, tuple)):
        return tuple(str(v) for v in value)
    try:
        return tuple(shlex.split(str(value or "")))
    except ValueError as e:
        raise ConfigError(f"{where}: cannot read the command {value!r} ({e})") from e


def _repo_fix(name: str, r: dict) -> RepoFix:
    where = f"phase2.repos.{name}"
    if not str(r.get("project") or "").strip():
        raise ConfigError(f"{where}: set `project` (the GitLab project path) in config/settings.yaml")
    checks = tuple((str(label), _argv(r[label], f"{where}.{label}")) for label in ("test", "lint", "typecheck")
                   if r.get(label))
    if r.get("test_one") and "{files}" not in " ".join(_argv(r["test_one"], where)):
        raise ConfigError(f"{where}.test_one must contain {{files}}")
    kind = str(r.get("check") or "")
    if kind not in ("", "frontend", "backend"):
        raise ConfigError(f"{where}.check must be frontend or backend (got {kind!r})")
    local = dict(r.get("local_run") or {})
    if local:
        local["command"] = _argv(local.get("command"), f"{where}.local_run.command")
    return RepoFix(
        name=name, project=str(r["project"]).strip(), default_branch=str(r.get("default_branch") or "main"),
        install=_argv(r.get("install"), f"{where}.install"), checks=checks, test_one=_argv(r.get("test_one"), where),
        test_globs=tuple(r.get("test_globs") or TEST_GLOBS_DEFAULT),
        guarded=GUARDED_DEFAULT + tuple(r.get("guarded") or ()), check_kind=kind, local_run=local)


def _phase2_settings(p: dict) -> Phase2Settings:
    enabled = p.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ConfigError(f"phase2.enabled must be true or false (got {enabled!r})")
    repos = {str(n): _repo_fix(str(n), r or {}) for n, r in (p.get("repos") or {}).items()}
    canary = p.get("canary") or {}
    return Phase2Settings(
        enabled=enabled, repos=repos, max_files=int(p.get("max_files", 15)), max_lines=int(p.get("max_lines", 600)),
        keep_days=float(p.get("keep_days", 7)), fix_timeout_s=int(p.get("fix_timeout_s", 3600)),
        canary_project=str(canary.get("project") or "").strip(), canary_branch=str(canary.get("default_branch") or "main"),
        skills={str(k): Path(os.path.expanduser(str(v))) for k, v in (p.get("skills") or {}).items()},
        qodo_enabled=_qodo_enabled(p.get("qodo_enabled", True)),
        qodo_timeout_minutes=int(p.get("qodo_timeout_minutes", 10)),
        qodo_binary=os.path.expanduser(str(p.get("qodo_binary") or "~/.qodo/bin/qodo")))


def _qodo_enabled(value) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"phase2.qodo_enabled must be true or false (got {value!r})")
    return value


def _daily_cap(settings: dict) -> float:
    """`daily_spending_cap` (current name) or `daily_cap_usd` (older name); both set must agree."""
    new, old = settings.get("daily_spending_cap"), settings.get("daily_cap_usd")
    if new is None and old is None:
        raise ConfigError("set daily_spending_cap in config/settings.yaml")
    if new is not None and old is not None and float(new) != float(old):
        raise ConfigError(f"daily_spending_cap ({new}) and daily_cap_usd ({old}) differ; keep only daily_spending_cap")
    return float(new if new is not None else old)


def _working_hours(settings: dict, name: str) -> float:
    try:
        hours = float(settings.get(name, 3))
    except (TypeError, ValueError):
        raise ConfigError(f"{name} must be a number of working hours (got {settings.get(name)!r})") from None
    if not hours > 0:
        raise ConfigError(f"{name} must be above 0 (got {settings.get(name)!r})")
    return hours


def _daily_status_time(value) -> tuple:
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(value if value is not None else "08:00").strip())
    if not m:
        raise ConfigError(f"daily_status_time must be HH:MM, 00:00 to 23:59 (got {value!r})")
    return int(m[1]), int(m[2])


def _step_caps(raw) -> dict:
    caps = dict(DEFAULT_STEP_CAPS)
    for step, value in (raw or {}).items():
        try:
            cap = float(value)
        except (TypeError, ValueError):
            raise ConfigError(f"step_caps_usd.{step} must be a number (got {value!r})") from None
        if not cap > 0:
            raise ConfigError(f"step_caps_usd.{step} must be above 0 (got {value!r})")
        caps[str(step)] = cap
    return caps


CHANNEL_USES = ("support", "cdo")


def _channel_use(channels: list) -> dict:
    use = {str(c["id"]): str(c.get("use") or "cdo").strip().lower() for c in channels}
    bad = [f"#{c['name']}: {c['use']}" for c in channels if use[str(c["id"])] not in CHANNEL_USES]
    if bad:
        raise ConfigError(f"slack_channels use must be one of {', '.join(CHANNEL_USES)} (got {', '.join(bad)})")
    return use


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
    attention = {"jira_comment": "always_ask", **{str(k): str(v) for k, v in (profile.get("attention") or {}).items()}}
    bad = [f"{k}: {v}" for k, v in attention.items() if v not in ATTENTION_MODES]
    if bad:
        raise ConfigError(f"attention values must be one of {', '.join(ATTENTION_MODES)} (got {', '.join(bad)})")
    checkins = tuple(profile.get("checkins", ["plan"]) or ())
    if any(c not in CHECKINS for c in checkins):
        raise ConfigError(f"checkins can only contain {', '.join(CHECKINS)}")
    mine = profile.get("validation") or {}
    if not isinstance(mine, dict):
        raise ConfigError(f"config/profile.yaml validation must be a mapping (got {mine!r})")
    mine = {k: v for k, v in mine.items() if v is not None and str(v).strip()}  # a blank value keeps the shared one
    if set(mine) - PERSONAL_VALIDATION_KEYS:
        raise ConfigError(f"config/profile.yaml validation: only {sorted(PERSONAL_VALIDATION_KEYS)} can be set "
                          f"per person (got {sorted(set(mine) - PERSONAL_VALIDATION_KEYS)})")
    validation = _validation_settings({**(settings.get("validation") or {}), **mine})
    tasks = settings.get("tasks") or {}
    watch_days = float(settings.get("review_comment_watch_days", 3))
    return Config(
        attention=attention,
        checkins=checkins,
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
        channel_use=_channel_use(team["slack_channels"]),
        weekdays=tuple(sched.get("weekdays", [1, 2, 3, 4, 5])),
        start_hour=int(sched.get("start_hour", 8)),
        end_hour=int(sched.get("end_hour", 19)),
        every_minutes=int(sched.get("every_minutes", 30)),
        models=settings["models"],
        daily_cap_usd=_daily_cap(settings),
        slack_interval_hours=float(settings["slack_interval_hours"]),
        max_failures=int(settings.get("max_failures", 3)),
        max_parallel=max(1, min(int(settings.get("max_parallel", 1)), 5)),
        repos=tuple(settings.get("repos", [])),
        repo_paths={str(k): Path(os.path.expanduser(str(v))) for k, v in (person.get("repo_paths") or {}).items()},
        jira_base_url=os.environ["JIRA_BASE_URL"].strip().rstrip("/"),
        atlassian_email=os.environ["ATLASSIAN_EMAIL"].strip(),
        atlassian_api_token=os.environ["ATLASSIAN_API_TOKEN"].strip(),
        slack_bot_token=os.environ["SLACK_BOT_TOKEN"].strip(),
        review_channel_id=str(person.get("review_channel_id") or "").strip() or None,
        connectors={**DEFAULT_CONNECTORS, **(settings.get("connectors") or {})},
        validation=validation,
        task_staging_url=_staging_url(tasks.get("staging_url")),
        task_followup_days=float(tasks.get("followup_days", watch_days)),
        review_comment_watch_days=watch_days,
        step_caps_usd=_step_caps(settings.get("step_caps_usd")),
        idle_hours=_working_hours(settings, "idle_hours"),
        ack_watch_hours=_working_hours(settings, "ack_watch_hours"),
        slack_direct_interval_hours=float(settings.get("slack_direct_interval_hours", 0.5)),
        phase2=_phase2_settings(settings.get("phase2") or {}),
        daily_status_time=_daily_status_time(settings.get("daily_status_time")),
    )
