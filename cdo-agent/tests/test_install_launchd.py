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


def test_zero_or_negative_interval_is_rejected():
    import pytest
    for bad in (0, -5):
        with pytest.raises(ValueError):
            calendar_intervals([1], 8, 19, bad)


def test_a_dry_run_schedule_passes_dry_run_to_the_runner():
    data = plistlib.loads(build_plist(label="l", python=Path("/p/.venv/bin/python"), root=Path("/p"),
                                      claude_dir=Path("/n/bin"), log_path=Path("/l.log"), intervals=[],
                                      dry_run=True))
    assert data["ProgramArguments"] == ["/p/.venv/bin/python", "-m", "cdo_agent.runner", "--dry-run"]
