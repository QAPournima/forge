"""The results.json data model for a validation run.

A validation check (UI or backend) writes one of these; post_validation.py
turns it into a Jira comment. Plain data only -- no Playwright or Jira
imports -- so Backend_Test can write the same JSON shape without
depending on this package (the file is the contract).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

PASS, FAIL, PARTIAL, BLOCKED = "pass", "fail", "partial", "blocked"  # blocked: setup never reached the screen under test
STATUSES = (PASS, FAIL, PARTIAL, BLOCKED)
STATUS_EMOJI = {PASS: "✅", FAIL: "❌", PARTIAL: "⚠️", BLOCKED: "⛔"}
STATUS_CELL = {**STATUS_EMOJI, BLOCKED: "⛔ BLOCKED"}  # status column text: a blocked row must not look like a bare symbol
_VERDICT_WORD = {PASS: "PASSED", FAIL: "FAILED", PARTIAL: "PARTIAL", BLOCKED: "BLOCKED"}

STAGE_LABELS = {"local": "Local", "preview": "MR preview", "staging": "Staging (post-merge)"}
# Default (before, after) column names of the scenarios table, per stage.
_STAGE_COLUMNS = {
    "local": ("Current code", "With the fix"),
    "preview": ("Staging main", "MR preview"),
    "staging": ("Before merge", "After merge"),
}
APP_LABELS = {"storefront": "Storefront", "overview": "Overview", "settings_hub": "Settings Hub", "backend": "Backend"}
SEVERITY_LABELS = {
    "bug": "Bug",
    "risk": "Risk",
    "ux": "UX improvement",
    "copy": "Copy",
    "observation": "Observation",
    "question": "Question for the developer",
}

DISCLAIMER = (
    "⚠️ This validation was run by automated tests with AI assistance, not by a person. "
    "It covers the acceptance criteria and the extra checks listed above, not every scenario. "
    "Please do a human check before closing this ticket."
)
_FOOTER_UI = "🤖 Verified via messaging-frontend-canary-dev-qa-test"
_FOOTER_BACKEND = "🤖 Verified via Backend_Test-dev-qa-test"


def _require_choice(value: str, allowed, name: str) -> None:
    if value not in allowed:
        raise ValueError(f"unknown {name} {value!r}; expected one of {sorted(allowed)}")


def _require_text(obj, names, what: str) -> None:
    """Jira rejects empty text nodes -- catch blanks when results are built,
    not after every screenshot has already been uploaded."""
    for name in names:
        if not str(getattr(obj, name)).strip():
            raise ValueError(f"{what} is missing {name}")


@dataclass
class Evidence:
    path: str = ""
    caption: str = ""
    kind: str = "image"  # image | video | text
    text: str = ""  # request/response excerpt when kind == "text"

    def __post_init__(self):
        _require_choice(self.kind, ("image", "video", "text"), "evidence kind")
        if self.kind == "text" and not self.text.strip():
            raise ValueError(f"text evidence {self.caption!r} is missing its text")
        if self.kind != "text" and not self.path.strip():
            raise ValueError(f"{self.kind} evidence {self.caption!r} is missing its path")


@dataclass
class AcResult:
    ac_id: str
    title: str
    status: str
    actual: str
    evidence: list[Evidence] = field(default_factory=list)
    # How a reader reproduces it: required when the AC failed.
    steps: list[str] = field(default_factory=list)
    expected: str = ""
    preconditions: str = ""
    # Short text shown next to the status in the before/after layout.
    note: str = ""
    # Set by ticket CI when the ticket text and the merged diff disagree on the contract; a pass with a mismatch is only partial.
    ac_mismatch: str = ""

    def __post_init__(self):
        _require_choice(self.status, STATUSES, "status")
        _require_text(self, ("ac_id", "title", "actual"), f"AC {self.ac_id!r}")
        self.evidence = [e if isinstance(e, Evidence) else Evidence(**e) for e in self.evidence]
        if self.status == FAIL:
            if not [s for s in self.steps if s.strip()]:
                raise ValueError(f"failed AC {self.ac_id!r} is missing steps to reproduce")
            _require_text(self, ("expected",), f"failed AC {self.ac_id!r}")


@dataclass
class Scenario:
    """One row of the before/after table: what was run, what the old build did
    (before) and what the build under test did (after)."""
    number: str
    title: str
    data: str  # test data, e.g. a conversation id; "n/a" when there is none
    before: str
    after: str
    status: str
    evidence: list[Evidence] = field(default_factory=list)
    # How a reader reproduces it: required when the scenario failed.
    why: str = ""
    steps: list[str] = field(default_factory=list)
    expected: str = ""
    preconditions: str = ""

    def __post_init__(self):
        _require_choice(self.status, STATUSES, "status")
        _require_text(self, ("number", "title", "data", "before", "after"), f"scenario {self.number!r}")
        self.evidence = [e if isinstance(e, Evidence) else Evidence(**e) for e in self.evidence]
        if self.status == FAIL:
            if not [s for s in self.steps if s.strip()]:
                raise ValueError(f"failed scenario {self.number!r} is missing steps to reproduce")
            _require_text(self, ("expected", "why"), f"failed scenario {self.number!r}")


@dataclass
class Finding:
    severity: str
    title: str
    where: str
    steps: list[str]
    expected: str
    actual: str
    why: str
    fix: str
    evidence: list[Evidence] = field(default_factory=list)

    def __post_init__(self):
        _require_choice(self.severity, SEVERITY_LABELS, "severity")
        self.evidence = [e if isinstance(e, Evidence) else Evidence(**e) for e in self.evidence]
        self.validate()

    def validate(self) -> None:
        """A finding is only useful if a reader can reproduce and judge it
        without asking -- every detail field is required."""
        for name in ("title", "where", "expected", "actual", "why", "fix"):
            if not str(getattr(self, name)).strip():
                raise ValueError(f"finding {self.title!r} is missing {name}")
        if not [s for s in self.steps if s.strip()]:
            raise ValueError(f"finding {self.title!r} is missing steps to reproduce")

    @property
    def severity_label(self) -> str:
        return SEVERITY_LABELS[self.severity]


@dataclass
class ProbeResult:
    title: str
    status: str
    detail: str

    def __post_init__(self):
        _require_choice(self.status, STATUSES, "status")
        _require_text(self, ("title", "detail"), f"exploratory check {self.title!r}")


@dataclass
class ValidationReport:
    ticket_key: str
    ticket_title: str
    stage: str
    app: str
    build: str
    tested_on: str
    date: str
    acs: list[AcResult]
    findings: list[Finding] = field(default_factory=list)
    probes: list[ProbeResult] = field(default_factory=list)
    videos: list[Evidence] = field(default_factory=list)
    mr_url: str = ""
    # Optional before/after layout: used only when scenarios is non-empty.
    summary: str = ""
    what_changed: str = ""
    next_step: str = ""
    before_label: str = ""
    after_label: str = ""
    scenarios: list[Scenario] = field(default_factory=list)
    # Set by CI when the check process cannot be trusted (e.g. non-zero exit): the report then says BLOCKED.
    blocked_reason: str = field(default="", compare=False)
    # Ticket CI: the ticket decisions the plan used (each with its source), shown as "Ticket decisions used".
    decisions: list[str] = field(default_factory=list)
    # Ticket CI: cases staging cannot produce, and where to check them, shown as "Not testable on staging".
    covered_elsewhere: list[str] = field(default_factory=list)
    _base_dir: str = field(default="", compare=False, repr=False)

    def __post_init__(self):
        _require_choice(self.stage, STAGE_LABELS, "stage")
        _require_choice(self.app, APP_LABELS, "app")
        self.acs = [a if isinstance(a, AcResult) else AcResult(**a) for a in self.acs]
        self.findings = [f if isinstance(f, Finding) else Finding(**f) for f in self.findings]
        self.probes = [p if isinstance(p, ProbeResult) else ProbeResult(**p) for p in self.probes]
        self.videos = [v if isinstance(v, Evidence) else Evidence(**v) for v in self.videos]
        self.scenarios = [x if isinstance(x, Scenario) else Scenario(**x) for x in self.scenarios]
        if not self.acs:
            raise ValueError("a validation report needs at least one acceptance criterion result")

    @property
    def verdict(self) -> str:
        statuses = {ac.status for ac in self.acs} | {sc.status for sc in self.scenarios}
        if FAIL in statuses:
            return FAIL
        if statuses == {BLOCKED}:
            return BLOCKED
        if PARTIAL in statuses or BLOCKED in statuses or self.mismatched:
            return PARTIAL
        return PASS

    @property
    def mismatched(self) -> list:
        return [ac for ac in self.acs if ac.ac_mismatch]

    @property
    def ac_mismatch_summary(self) -> str:
        n = len(self.mismatched)
        if not n:
            return ""
        return f"AC mismatch: {n} check(s) follow a different design than the ticket text; AC mismatch needs a human decision."

    @property
    def verdict_line(self) -> str:
        if self.blocked_reason:
            return "Validation BLOCKED \u26d4"
        return f"Validation {_VERDICT_WORD[self.verdict]} {STATUS_EMOJI[self.verdict]}"

    @property
    def before_heading(self) -> str:
        return self.before_label or _STAGE_COLUMNS[self.stage][0]

    @property
    def after_heading(self) -> str:
        return self.after_label or _STAGE_COLUMNS[self.stage][1]

    @property
    def title_line(self) -> str:
        """Heading of the before/after layout; still starts with verdict_line."""
        return f"{self.verdict_line}: {self.after_heading} vs {self.before_heading} (build {self.build})"

    @property
    def footer_line(self) -> str:
        return _FOOTER_BACKEND if self.app == "backend" else _FOOTER_UI

    def resolve(self, path: str) -> str:
        """Evidence paths may be relative to the results.json file."""
        if not path or Path(path).is_absolute() or not self._base_dir:
            return path
        return str(Path(self._base_dir) / path)

    def to_dict(self) -> dict:
        data = asdict(self)
        data.pop("_base_dir", None)
        return data

    def save(self, path) -> None:
        path = Path(path).resolve()
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False))
        self._base_dir = str(path.parent)

    @classmethod
    def load(cls, path) -> "ValidationReport":
        path = Path(path).resolve()
        report = cls(**json.loads(path.read_text()))
        report._base_dir = str(path.parent)
        return report
