"""Per-ticket state files (state/<KEY>/state.json), run metadata and the run lock."""

from __future__ import annotations

import fcntl
import json
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path


class AlreadyRunning(Exception):
    pass


@dataclass
class TicketState:
    key: str
    step: str = "new"
    source: str = "jira"  # jira | slack | manual | ask (a look ask) | task (a `task:` ask)
    asked: bool = False  # the person asked for this directly: it keeps advancing while the agent is stopped
    source_link: str = ""  # the Slack message the ask came from, when found via Slack
    ask_link: str = ""  # the review-channel message of a look ask: ours to refer to, never given to a prompt as a source
    comment_only: bool = False  # approve posts the comment only (done ticket asked for directly)
    summary: str = ""
    ticket_type: str | None = None
    issue_type: str = ""  # the Jira issue type (Support Ticket, CDO, ...); empty = unknown, treated as CDO
    reason: str = ""
    needs_code_fix: bool = False
    plan_ok: bool = False  # the person said ok to the plan check-in
    pickup_noted: bool = False  # the "picked up" note went to the review channel (once per ticket)
    repo: str = ""  # the repo the investigation says needs the code fix (from result.json)
    fix: dict = field(default_factory=dict)  # Phase 2: plan_ts, worktree, branch, base_sha, commit_sha, check_spec, reviewed_sha, mr, canary
    watch: dict = field(default_factory=dict)  # Phase 3: check, repo, mr, since, told, runs, failed
    gate1: dict = field(default_factory=dict)
    task: dict = field(default_factory=dict)  # ad-hoc tasks (source "task"): ask, kind, checks, mrs, one-off check
    failures: int = 0
    partials: int = 0  # investigations that ended partial (two in a row escalate to Opus)
    escalation: dict = field(default_factory=dict)  # {reason, at, status: running|done|failed|skipped_budget}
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
        if not p.is_file():
            return None
        known = {f.name for f in fields(TicketState)}  # fields from newer or older code never make a ticket unreadable
        return TicketState(**{k: v for k, v in json.loads(p.read_text()).items() if k in known})

    def exists(self, key: str) -> bool:
        """Tracked already? Checks the file only, so a corrupt state.json still counts as tracked."""
        return (self.state_dir / key / "state.json").is_file()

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
