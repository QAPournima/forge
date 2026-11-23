from pathlib import Path

import pytest

from cdo_agent.config import Config


def make_config(root: Path, **over) -> Config:
    base = dict(
        root=root, email="me@qualityhub.io", display_name="Me", repos_root=root / "repos",
        jira_project="MES", support_issue_type="Support Ticket", cdo_issue_type="CDO",
        in_progress_status="In Progress", done_statuses=("Done", "Closed", "Won't Do"),
        cdo_usergroup_id="S016HH7GA02", slack_channels=(("qa-support", "CC23SB3SS"),), channel_use={"CC23SB3SS": "support"},
        weekdays=(1, 2, 3, 4, 5), start_hour=8, end_hour=19, every_minutes=30,
        models={"slack_intake": {"model": "haiku"}, "classify": {"model": "haiku"},
                "investigate": {"model": "opus", "effort": "high"},
                "rework": {"model": "opus", "effort": "medium"}},
        daily_cap_usd=20.0, slack_interval_hours=2.0, max_failures=3, repos=("messaging",),
        jira_base_url="https://jira.example", atlassian_email="me@qualityhub.io",
        atlassian_api_token="t", slack_bot_token="xoxb-test", review_channel_id=None,
        connectors={"atlassian": "mcp__A", "datadog": "mcp__D", "slack": "mcp__S"},
        # The older runner tests use made-up Slack timestamps from 1970: never idle there. test_idle_runner.py sets real values.
        idle_hours=1e9, ack_watch_hours=1e9,
        # The daily status post has its own tests (test_daily_status.py); elsewhere it must not fire (it searches Jira).
        daily_status_time=(23, 59),
    )
    base.update(over)
    return Config(**base)


@pytest.fixture
def cfg(tmp_path):
    return make_config(tmp_path)


@pytest.fixture
def no_real_procs(monkeypatch):
    """Phase 2 tests: a missed injection must fail, not run git, glab, pnpm or a dev server for real."""
    import subprocess

    def refuse(*a, **k):
        raise AssertionError(f"a real process was started: {a[:1]}")
    for name in ("run", "Popen", "check_output", "check_call", "call"):
        monkeypatch.setattr(subprocess, name, refuse)
