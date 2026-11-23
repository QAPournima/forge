"""Sketch a validate plan from the saved tests and the old scenario catalog.

The catalog says which automated files already cover part of the ticket or MR.
Anything left is an AI-written scenario. Matched files are what Playwright runs.
"""

import re
from pathlib import Path

import yaml

from ondemand.demo_sources import read as read_demo
from ondemand.saved_tests import load_scenarios

_WORD = re.compile(r"[a-z0-9]{3,}")
_KEY = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")
_MR = re.compile(r"merge_requests/(\d+)")
_PR = re.compile(r"github\.com/[\w.-]+/[\w.-]+/pull/(\d+)")
_STOP = {
    "the", "and", "for", "with", "this", "that", "from", "ticket", "validate",
    "https", "http", "com", "data", "test", "tests", "staging", "application",
}
_MAX_AI = 7
CATALOG_PATH = Path(__file__).resolve().parents[3] / "catalog" / "scenarios.yaml"


def sketch(text: str, team: str, application: str, saved_dir, catalog_path: Path | None = None) -> dict:
    path = Path(catalog_path) if catalog_path else CATALOG_PATH
    catalog = _load(path)
    sources = None if catalog_path else read_demo(text)
    detail = f"{text}\n{sources['text']}" if sources else text
    app = application if application and application != "auto" else _best_app(catalog, detail)
    saved = load_scenarios(saved_dir, app) if saved_dir else []
    words = {word for word in _WORD.findall(detail.lower()) if word not in _STOP}
    has_data = bool(re.search(r"\bdata\s*:", text, re.I))
    repo = path.parent.parent if path.is_file() else None
    automated = []
    skipped = []
    for scenario in catalog:
        if not _in_app(scenario, app):
            continue
        hay = set(_WORD.findall(f"{scenario.get('title', '')} {' '.join(scenario.get('tags') or [])}".lower()))
        if not words or not (hay & words):
            continue
        if scenario.get("needs") and not has_data:
            skipped.append({
                "id": str(scenario.get("id") or ""),
                "title": str(scenario.get("title") or "Untitled scenario"),
                "limit": {"kind": "data", "reason": "this scenario needs records the message did not include"},
            })
            continue
        test = str(scenario.get("test") or "")
        if test and repo is not None and (repo / test).is_file():
            automated.append({
                "id": str(scenario.get("id") or ""),
                "title": str(scenario.get("title") or "Untitled scenario"),
                "test": test,
                "priority": "P2",
            })
    ai = []
    for item in saved:
        if len(ai) >= _MAX_AI:
            break
        ai.append({
            "id": str(item.get("id") or f"S-{len(ai) + 1:02d}"),
            "title": str(item.get("title") or "Saved scenario"),
            "priority": str(item.get("priority") or "P2"),
            "action": "generate",
        })
    ticket = (sources or {}).get("ticket", {}).get("key") or _ticket(text)
    titles = {row["title"] for row in ai}
    if f"Check {ticket}" not in titles and len(ai) < _MAX_AI:
        ai.append({"id": f"S-{len(ai) + 1:02d}", "title": f"Check {ticket}", "priority": "P1", "action": "generate"})
    covered = set()
    for row in automated + ai:
        covered |= set(_WORD.findall(row["title"].lower()))
    for word in sorted(words - covered):
        if len(ai) >= _MAX_AI:
            break
        ai.append({
            "id": f"S-{len(ai) + 1:02d}",
            "title": f"Check {word} on {app}",
            "priority": "P2",
            "action": "generate",
        })
    return {
        "ticket": ticket,
        "tests": [row["test"] for row in automated],
        "plan": {"scenarios": automated + ai + skipped, "triage": {"app": app}, "team": team},
        "sources": {key: value for key, value in (sources or {}).items() if key != "text"},
    }


def _in_app(scenario: dict, app: str) -> bool:
    if scenario.get("app") == app:
        return True
    return app == "amazon" and "amazon" in [str(tag).lower() for tag in (scenario.get("tags") or [])]


def _ticket(text: str) -> str:
    keys = _KEY.findall(text)
    if keys:
        return keys[0]
    mrs = _MR.findall(text)
    if mrs:
        return f"MR-{mrs[0]}"
    pulls = _PR.findall(text)
    if pulls:
        return f"PR-{pulls[0]}"
    return "QH-000"


def _best_app(catalog: list[dict], text: str) -> str:
    words = {word for word in _WORD.findall(text.lower()) if word not in _STOP}
    scores: dict[str, int] = {}
    for scenario in catalog:
        app = str(scenario.get("app") or "")
        if not app:
            continue
        hay = set(_WORD.findall(f"{scenario.get('title', '')} {' '.join(scenario.get('tags') or [])}".lower()))
        scores[app] = scores.get(app, 0) + len(hay & words)
    if not scores:
        return "storefront"
    return max(scores, key=scores.get)


def _load(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    raw = yaml.safe_load(path.read_text()) or {}
    return [row for row in raw.get("scenarios") or [] if isinstance(row, dict)]
