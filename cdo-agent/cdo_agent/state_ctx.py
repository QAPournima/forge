"""Compact state of one ticket (state/<KEY>/state_ctx.json): what the plan stage learned, in a few KB.

The model writes the file; the runner only reads it, stamps the time and one history entry per stage, and
hands it to the next stage instead of the whole ticket. A missing or unreadable file means "start from the
full brief", so tickets from before this file existed keep working.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

FILE = "state_ctx.json"
MAX_CHARS = 20000

# What the model is asked to write (docs/cost-analysis-2026-10-07.md, 7.4).
SPEC = """state_ctx.json is ONE JSON object, short: takeaways, never raw logs. Fields: ticket {key, summary, type, ids
{company, line, message[]}, time_window_utc[from, to]}, problem (2-3 sentences), classification {type, reason, risk},
inputs_read [{source, ref, takeaway}], missing [inputs still not seen], plan [checks], root_cause {statement,
status: verified|inferred|unknown}, changed_files [{repo, path, line, why}], tests_run, test_results, evidence
[{claim, kind: datadog|code|screenshot, link, verified}], remaining_risks, open_questions, confidence
(high|medium|low), escalation {needs_deeper, reason}. Update it at the end of every stage."""


def load(state_dir: Path) -> dict | None:
    """The compact state, or None when the file is missing, not JSON, not an object or empty."""
    try:
        data = json.loads((Path(state_dir) / FILE).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data else None


def render(data: dict) -> str:
    return json.dumps(data, indent=1, ensure_ascii=False)[:MAX_CHARS]


def _parse(raw) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def updated_at(state_dir: Path, data: dict) -> datetime:
    """When the state was last written: the stamped time, else the file's modified time."""
    stamped = _parse(data.get("updated_at"))
    if stamped:
        return stamped
    return datetime.fromtimestamp((Path(state_dir) / FILE).stat().st_mtime, timezone.utc)


def stamp(state_dir: Path, stage: str, model: str, cost_usd: float, now: datetime, escalation: dict | None = None) -> bool:
    """Record that `stage` ran: updated_at, one history entry, and the escalation when there is one.
    False when there is no readable state to stamp."""
    data = load(state_dir)
    if data is None:
        return False
    history = data.get("history") if isinstance(data.get("history"), list) else []
    history.append({"stage": stage, "model": model, "cost_usd": round(cost_usd, 4), "at": now.isoformat()})
    data["history"], data["updated_at"] = history, now.isoformat()
    if escalation is not None:
        data["escalation"] = escalation
    path = Path(state_dir) / FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    tmp.replace(path)
    return True
