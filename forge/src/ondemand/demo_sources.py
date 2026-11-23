"""Local stand-in for Jira and GitHub during a demo.

The dummy token is what selects this path. A different token is not sent anywhere:
this module never opens a network connection.
"""

import os
from pathlib import Path

import yaml

DUMMY_JIRA_TOKEN = "dummy-jira-token"
DUMMY_GITHUB_TOKEN = "dummy-github-token"
DUMMY_DIR = Path(__file__).resolve().parents[3] / "fixtures" / "dummy"


def enabled(env: dict | None = None) -> bool:
    env = os.environ if env is None else env
    jira = env.get("JIRA_API_TOKEN", "")
    github = env.get("GITHUB_TOKEN", "")
    if jira and jira != DUMMY_JIRA_TOKEN:
        return False
    if github and github != DUMMY_GITHUB_TOKEN:
        return False
    return True


def read(text: str, env: dict | None = None) -> dict | None:
    """Ticket and change for this text, from the configured tracker and Git host."""
    from ondemand.providers import read_sources
    return read_sources(text, env)


def fixture_read(text: str) -> dict | None:
    """The demo Jira ticket and GitHub pull request stored in this repo."""
    if not DUMMY_DIR.is_dir():
        return None
    records = _records()
    ticket = _match(records, "ticket", text)
    pull = _match(records, "pull_request", text)
    if ticket and not pull:
        pull = _by_url(records, "pull_request", str(ticket.get("pull_request") or ""))
    if pull and not ticket:
        ticket = _by_key(records, str(pull.get("key") or ""))
    if not ticket and not pull:
        return None
    parts = []
    source = {}
    if ticket:
        source["ticket"] = {
            "key": ticket["key"],
            "summary": str(ticket.get("summary") or ""),
            "url": str(ticket.get("url") or ""),
        }
        parts.extend([ticket.get("summary") or "", ticket.get("description") or "", " ".join(ticket.get("tags") or [])])
    if pull:
        source["pull_request"] = {
            "number": int(pull["number"]),
            "repo": str(pull.get("repo") or ""),
            "title": str(pull.get("title") or ""),
            "url": str(pull.get("url") or ""),
        }
        parts.extend([pull.get("title") or "", pull.get("description") or "", " ".join(pull.get("tags") or [])])
    source["text"] = "\n".join(str(part) for part in parts if part)
    return source


def _records() -> list[dict]:
    found = []
    for path in sorted(DUMMY_DIR.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text()) or {}
        if isinstance(raw, dict) and raw.get("kind"):
            found.append(raw)
    return found


def _match(records: list[dict], kind: str, text: str) -> dict | None:
    lowered = text.lower()
    for raw in records:
        if raw.get("kind") != kind:
            continue
        markers = [str(raw.get("key") or ""), str(raw.get("url") or ""), str(raw.get("pull_request") or "")]
        number = raw.get("number")
        if number:
            markers.append(f"/pull/{number}")
        if any(marker and marker.lower() in lowered for marker in markers):
            return raw
    return None


def _by_url(records: list[dict], kind: str, url: str) -> dict | None:
    if not url:
        return None
    return next((raw for raw in records if raw.get("kind") == kind and raw.get("url") == url), None)


def _by_key(records: list[dict], key: str) -> dict | None:
    if not key:
        return None
    return next((raw for raw in records if raw.get("kind") == "ticket" and raw.get("key") == key), None)
