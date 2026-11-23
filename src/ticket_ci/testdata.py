"""Staging test-data registry: accounts, lines, templates, conversations.

Only non-secret ids live in test-data/staging.yaml. Credentials come from
TD_<LABEL>_EMAIL / TD_<LABEL>_PASSWORD env vars; validate() never puts a
credential value (or an email) into a Problem.
"""

import base64
import binascii
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

KNOWN_KINDS = frozenset(
    {"sms_agent", "overview_admin", "whatsapp_line", "settings_hub_admin", "backend_api", "aima", "multi_waba"}
)

# One capability sentence per kind, shown to the planner (no ids or numbers).
KIND_DESCRIPTIONS = {
    "sms_agent": "A Storefront agent login with an SMS and MMS line and existing conversations.",
    "overview_admin": "A Overview admin login for settings, numbers and message templates.",
    "whatsapp_line": "A Storefront agent login with a WhatsApp line and WhatsApp conversations.",
    "settings_hub_admin": "An Settings Hub admin login.",
    "backend_api": "Credentials to call the messaging backend API directly on staging.",
    "aima": "A line with the AI Messaging agent (AIMA) available on its WhatsApp line.",
    "multi_waba": "A Storefront agent on a company with multiple WhatsApp Business Accounts (multi-WABA enabled), "
                  "with WhatsApp lines on two different WABAs.",
}


@dataclass(frozen=True)
class Problem:
    kind: str  # missing_env | duplicate_label | unknown_kind | login_failed
    message: str

    def __str__(self) -> str:
        return f"{self.kind}: {self.message}"


@dataclass(frozen=True)
class Account:
    label: str
    kind: tuple[str, ...]
    agent_id: int | None = None
    company_id: int | None = None
    lines: tuple[dict, ...] = ()

    @property
    def email_var(self) -> str:
        return f"TD_{self.label}_EMAIL"

    @property
    def password_var(self) -> str:
        return f"TD_{self.label}_PASSWORD"


@dataclass
class TestData:
    __test__ = False  # not a pytest class

    accounts: list[Account] = field(default_factory=list)
    templates: list[dict] = field(default_factory=list)
    conversations: list[dict] = field(default_factory=list)
    urls: dict[str, str] = field(default_factory=dict)
    backend_vars: tuple[str, ...] = ()

    def app_url(self, app: str) -> str | None:
        return self.urls.get(app)

    def accounts_with(self, kind: str) -> list[Account]:
        return [a for a in self.accounts if kind in a.kind]

    def kinds(self) -> set[str]:
        kinds = {k for a in self.accounts for k in a.kind}
        if self.backend_vars:
            kinds.add("backend_api")
        return kinds


def load(path) -> TestData:
    raw = yaml.safe_load(Path(path).read_text()) or {}
    accounts = [
        Account(
            label=str(a["label"]),
            kind=tuple(a.get("kind") or ()),
            agent_id=a.get("agent_id"),
            company_id=a.get("company_id"),
            lines=tuple(a.get("lines") or ()),
        )
        for a in raw.get("accounts") or []
    ]
    return TestData(
        accounts=accounts,
        templates=list(raw.get("templates") or []),
        conversations=list(raw.get("conversations") or []),
        urls={str(k): str(v) for k, v in (raw.get("urls") or {}).items()},
        backend_vars=tuple(str(v) for v in ((raw.get("backend_api") or {}).get("vars") or ())),
    )


def _is_set(env, var: str) -> bool:
    """Values under 8 chars can't be masked in GitLab, so CI holds them as <NAME>_B64."""
    return bool(env.get(var) or env.get(f"{var}_B64"))


def value(env, var: str) -> str | None:
    """The plain value of var, decoding <NAME>_B64 when only that is set. Bad base64 counts as not set."""
    if env.get(var):
        return env[var]
    raw = env.get(f"{var}_B64")
    if not raw:
        return None
    try:
        return base64.b64decode(raw, validate=True).decode("utf-8") or None
    except (binascii.Error, ValueError):
        return None


def validate(td: TestData, env=os.environ, check_login=None) -> list[Problem]:
    """check_login(email, password) -> bool is optional and only called for
    accounts whose env vars are both set."""
    problems: list[Problem] = []
    seen: set[str] = set()
    for a in td.accounts:
        if a.label in seen:
            problems.append(Problem("duplicate_label", f"label {a.label} appears more than once"))
        seen.add(a.label)
        for k in a.kind:
            if k not in KNOWN_KINDS:
                problems.append(Problem("unknown_kind", f"{a.label}: unknown kind {k!r}"))
        missing = [v for v in (a.email_var, a.password_var) if not _is_set(env, v)]
        for v in missing:
            problems.append(Problem("missing_env", f"{a.label}: env var {v} is not set"))
        if not missing and check_login is not None:
            try:
                ok = check_login(value(env, a.email_var), value(env, a.password_var))
            except Exception as e:  # message may echo input, so only the type is kept
                problems.append(Problem("login_failed", f"{a.label}: login check raised {type(e).__name__}"))
                continue
            if not ok:
                problems.append(Problem("login_failed", f"{a.label}: login check failed"))
    for what, items in (("conversations", td.conversations), ("templates", td.templates)):
        for i, item in enumerate(items):
            for key, var in item.items():
                if key.endswith("_var") and isinstance(var, str) and not _is_set(env, var):
                    problems.append(Problem("missing_env", f"{what}[{i}].{key}: env var {var} is not set"))
    for var in td.backend_vars:
        if not _is_set(env, var):
            problems.append(Problem("missing_env", f"backend_api: env var {var} is not set"))
    return problems
