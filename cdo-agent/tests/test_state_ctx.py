import json
from datetime import datetime, timezone
from pathlib import Path

from cdo_agent import state_ctx
from cdo_agent.investigate import build_prompt
from cdo_agent.jira import comments_since

SKILL = Path("/agent/skills/investigate-ticket/SKILL.md")
NOW = datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc)
CTX = {"ticket": {"key": "MES-1"}, "problem": "Group sends fail", "missing": ["carrier logs"]}


def test_load_returns_the_dict_or_none_for_missing_and_corrupt(tmp_path):
    assert state_ctx.load(tmp_path) is None
    (tmp_path / "state_ctx.json").write_text("{not json")
    assert state_ctx.load(tmp_path) is None
    (tmp_path / "state_ctx.json").write_text("[1, 2]")
    assert state_ctx.load(tmp_path) is None
    (tmp_path / "state_ctx.json").write_text("{}")
    assert state_ctx.load(tmp_path) is None  # empty: nothing to start from
    (tmp_path / "state_ctx.json").write_text(json.dumps(CTX))
    assert state_ctx.load(tmp_path) == CTX


def test_stamp_adds_the_time_and_one_history_entry_per_stage(tmp_path):
    assert state_ctx.stamp(tmp_path, "plan", "sonnet", 0.5, NOW) is False  # nothing written by the model
    (tmp_path / "state_ctx.json").write_text(json.dumps({**CTX, "history": [{"stage": "x"}]}))
    assert state_ctx.stamp(tmp_path, "plan", "sonnet", 0.5, NOW, escalation={"needs_deeper": True, "reason": "r"})
    data = state_ctx.load(tmp_path)
    assert data["updated_at"] == NOW.isoformat() and data["escalation"] == {"needs_deeper": True, "reason": "r"}
    assert data["history"][-1] == {"stage": "plan", "model": "sonnet", "cost_usd": 0.5, "at": NOW.isoformat()}
    assert data["problem"] == "Group sends fail"


def test_updated_at_falls_back_to_the_file_time(tmp_path):
    (tmp_path / "state_ctx.json").write_text(json.dumps(CTX))
    got = state_ctx.updated_at(tmp_path, CTX)
    assert got.tzinfo is not None and abs((datetime.now(timezone.utc) - got).total_seconds()) < 60
    assert state_ctx.updated_at(tmp_path, {**CTX, "updated_at": NOW.isoformat()}) == NOW


def _issue(*comments):
    return {"fields": {"comment": {"comments": [{"author": {"displayName": a}, "created": c, "body": b}
                                                for a, c, b in comments]}}}


def test_comments_since_keeps_only_newer_ones_and_unreadable_dates():
    issue = _issue(("Ann", "2026-10-06T08:00:00.000+0000", "old one"),
                   ("Bob", "2026-10-06T09:30:00.000+0000", "new one"),
                   ("Cy", "2026-10-06T10:00", "naive time counts as UTC"),
                   ("Di", "garbage", "unreadable time is kept"))
    text = comments_since(issue, NOW)
    assert "old one" not in text
    assert "Comment by Bob" in text and "new one" in text and "naive time" in text and "unreadable time" in text
    assert comments_since(_issue(("Ann", "2026-10-06T08:00:00.000+0000", "old")), NOW) == ""


def test_prompt_with_state_has_no_brief_and_only_new_comments(tmp_path):
    p = build_prompt("MES-1", "FULL BRIEF TEXT", SKILL, tmp_path, state_ctx=state_ctx.render(CTX),
                     new_comments="Comment by Bob at 2026-10-06T09:30:\nnew one")
    assert "FULL BRIEF TEXT" not in p
    assert "Group sends fail" in p and "new one" in p and "do not redo step 1" in p.lower()
    assert "carrier logs" in p and "missing" in p


def test_prompt_without_state_is_the_full_brief(tmp_path):
    p = build_prompt("MES-1", "FULL BRIEF TEXT", SKILL, tmp_path)
    assert "FULL BRIEF TEXT" in p and "Compact state" not in p


def test_plan_prompt_asks_for_the_compact_state_file(tmp_path):
    p = build_prompt("MES-1", "brief", SKILL, tmp_path, plan_only=True)
    assert "state_ctx.json" in p and "root_cause" in p and "missing" in p
