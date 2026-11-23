"""pytest_sessionfinish wiring -- history_store.py's record_run/write_overview
are fully unit-tested in isolation (test_history_store.py), but nothing
previously proved a real pytest run actually calls them. This was the main
open gap (2026-09-23): a live suite finish only posted to Slack.
"""

import json
import os

from datetime import datetime, timezone

import conftest
import frontend_test.slack_notifier as slack_notifier_module
from frontend_test.history_store import record_run
from frontend_test.runner import ALL_RESULTS, ScenarioResult


class _FakeSkipifMarker:
    def __init__(self, condition):
        self.args = (condition,)


class _FakeItem:
    def __init__(self, nodeid, skip_condition=None):
        self.nodeid = nodeid
        self._skip_condition = skip_condition

    def get_closest_marker(self, name):
        if name == "skipif" and self._skip_condition is not None:
            return _FakeSkipifMarker(self._skip_condition)
        return None


def test_pytest_sessionfinish_writes_overview_and_report(tmp_path, monkeypatch):
    monkeypatch.setenv("CANARY_HISTORY_DIR", str(tmp_path / "history"))
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    monkeypatch.delenv("SLACK_CHANNEL", raising=False)

    saved = list(ALL_RESULTS)
    ALL_RESULTS.clear()
    ALL_RESULTS.append(ScenarioResult(set_label="sms_agent", scenario_name="send_sms_native_twilio", passed=True))
    try:
        conftest.pytest_sessionfinish(session=None, exitstatus=0)
    finally:
        ALL_RESULTS.clear()
        ALL_RESULTS.extend(saved)

    history_dir = tmp_path / "history"
    assert (history_dir / "overview.html").is_file()
    index = json.loads((history_dir / "index.json").read_text())
    assert len(index) == 1
    assert (history_dir / index[0]["run_id"] / "report.html").is_file()


def test_pytest_sessionfinish_does_nothing_for_skip_only_results(tmp_path, monkeypatch):
    """Mirrors history_store.should_persist_suite: a session where every
    *_live.py test skipped (e.g. no credentials in .env) must not write a
    history folder into the repo -- NOR post to Slack (confirmed real,
    2026-09-23: this test previously didn't clear SLACK_BOT_TOKEN/
    SLACK_CHANNEL, so on a machine with real credentials loaded from
    .env, running this exact test posted a real "0/1 scenarios passed, 1
    skipped" message; pytest_sessionfinish's guard now covers this case
    too, but the test shouldn't depend solely on that to stay side-effect-
    free)."""
    monkeypatch.setenv("CANARY_HISTORY_DIR", str(tmp_path / "history"))
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    monkeypatch.delenv("SLACK_CHANNEL", raising=False)

    saved = list(ALL_RESULTS)
    ALL_RESULTS.clear()
    ALL_RESULTS.append(ScenarioResult(set_label="skipped", scenario_name="x", passed=False, skipped=True))
    try:
        conftest.pytest_sessionfinish(session=None, exitstatus=0)
    finally:
        ALL_RESULTS.clear()
        ALL_RESULTS.extend(saved)

    assert not os.path.isdir(tmp_path / "history")


def test_pytest_sessionfinish_does_nothing_when_no_results(tmp_path, monkeypatch):
    monkeypatch.setenv("CANARY_HISTORY_DIR", str(tmp_path / "history"))

    saved = list(ALL_RESULTS)
    ALL_RESULTS.clear()
    try:
        conftest.pytest_sessionfinish(session=None, exitstatus=0)
    finally:
        ALL_RESULTS.extend(saved)

    assert not os.path.isdir(tmp_path / "history")


def test_pytest_sessionfinish_posts_one_summary_with_overview_and_report_links(tmp_path, monkeypatch):
    """Per user decision (2026-09-23): the real Slack call now goes through
    send_single_run_summary (one message, links when CANARY_OVERVIEW_BASE_URL
    is set), not send_suite_results' one-thread-per-category flow."""
    monkeypatch.setenv("CANARY_HISTORY_DIR", str(tmp_path / "history"))
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake")
    monkeypatch.setenv("SLACK_CHANNEL", "C123")
    monkeypatch.setenv("CANARY_OVERVIEW_BASE_URL", "https://ci.example.com/qa/Frontend_Test")
    monkeypatch.setenv("CANARY_NOTIFY", "1")  # opt in -- see test below for the default-off behavior

    calls = []
    monkeypatch.setattr(
        slack_notifier_module, "send_single_run_summary", lambda results, **kwargs: calls.append(kwargs)
    )

    saved = list(ALL_RESULTS)
    ALL_RESULTS.clear()
    ALL_RESULTS.append(ScenarioResult(set_label="sms_agent", scenario_name="send_sms_native_twilio", passed=True))
    try:
        conftest.pytest_sessionfinish(session=None, exitstatus=0)
    finally:
        ALL_RESULTS.clear()
        ALL_RESULTS.extend(saved)

    assert len(calls) == 1
    assert calls[0]["overview_url"] == "https://ci.example.com/qa/Frontend_Test/overview.html"
    run_id = calls[0]["report_url"].rsplit("/", 2)[1]
    assert calls[0]["report_url"] == f"https://ci.example.com/qa/Frontend_Test/{run_id}/report.html"


def test_pytest_sessionfinish_does_not_link_an_older_report_when_persisting_the_current_run_fails(
    tmp_path, monkeypatch
):
    """Confirmed real (2026-09-25, Qodo review finding): a truthy report_url
    used to be built from list_runs' latest entry regardless of whether
    persist_suite_results actually succeeded FOR THIS run. If persistence
    failed, that latest entry is some OLDER run -- pointing report_url at
    it, while send_single_run_summary's "report_url set -> skip video
    upload" rule (see test_slack_notifier.py) then suppressed the CURRENT
    run's video too, with no report anywhere containing it. report_url/
    report_path must stay None when this run's own persistence failed, so
    send_single_run_summary falls back to uploading the video directly."""
    history_dir = tmp_path / "history"
    monkeypatch.setenv("CANARY_HISTORY_DIR", str(history_dir))
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake")
    monkeypatch.setenv("SLACK_CHANNEL", "C123")
    monkeypatch.setenv("CANARY_OVERVIEW_BASE_URL", "https://ci.example.com/qa/Frontend_Test")
    monkeypatch.setenv("CANARY_NOTIFY", "1")

    # An older, already-successful run exists in history -- this is what
    # list_runs would return if we naively queried it after a failure.
    older_recorded_at = datetime(2026, 9, 20, tzinfo=timezone.utc).isoformat()
    record_run(
        [ScenarioResult(set_label="older", scenario_name="older_scenario", passed=True)],
        history_dir=str(history_dir),
        recorded_at=older_recorded_at,
    )

    def failing_persist(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(conftest, "persist_suite_results", failing_persist)

    calls = []
    monkeypatch.setattr(
        slack_notifier_module, "send_single_run_summary", lambda results, **kwargs: calls.append(kwargs)
    )

    saved = list(ALL_RESULTS)
    ALL_RESULTS.clear()
    ALL_RESULTS.append(ScenarioResult(set_label="sms_agent", scenario_name="send_sms_native_twilio", passed=True))
    try:
        conftest.pytest_sessionfinish(session=None, exitstatus=0)
    finally:
        ALL_RESULTS.clear()
        ALL_RESULTS.extend(saved)

    assert len(calls) == 1
    assert calls[0]["report_url"] is None
    assert calls[0]["report_path"] is None
    # The overview itself is a cross-run rollup, not specific to this run's
    # videos -- still safe to link even when persisting this run failed.
    assert calls[0]["overview_url"] == "https://ci.example.com/qa/Frontend_Test/overview.html"


def test_pytest_sessionfinish_stays_silent_on_slack_for_an_ordinary_local_run(tmp_path, monkeypatch):
    """Confirmed real (2026-09-23): a casual local `pytest` invocation of
    the live suite can get killed/interrupted mid-run (Ctrl+C, an editor's
    auto-rerun-on-save watcher), which showed up as several "run started"
    notices with no matching "finished" summary in the real Slack channel.
    Neither message should post at all unless this is a real CI run
    (CI=true) or an explicit local opt-in (CANARY_NOTIFY=1) -- the history/
    overview write is unaffected, only the Slack posting is gated."""
    monkeypatch.setenv("CANARY_HISTORY_DIR", str(tmp_path / "history"))
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake")
    monkeypatch.setenv("SLACK_CHANNEL", "C123")
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("CANARY_NOTIFY", raising=False)

    calls = []
    monkeypatch.setattr(
        slack_notifier_module, "send_single_run_summary", lambda results, **kwargs: calls.append(kwargs)
    )

    saved = list(ALL_RESULTS)
    ALL_RESULTS.clear()
    ALL_RESULTS.append(ScenarioResult(set_label="sms_agent", scenario_name="send_sms_native_twilio", passed=True))
    try:
        conftest.pytest_sessionfinish(session=None, exitstatus=0)
    finally:
        ALL_RESULTS.clear()
        ALL_RESULTS.extend(saved)

    assert calls == []
    # The overview/report themselves still get written -- only Slack is gated.
    assert (tmp_path / "history" / "overview.html").is_file()


def test_pytest_collection_modifyitems_posts_started_notice_when_a_live_test_will_run(monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake")
    monkeypatch.setenv("SLACK_CHANNEL", "C123")
    monkeypatch.setenv("CANARY_NOTIFY", "1")  # opt in -- see silent-by-default test below
    calls = []
    monkeypatch.setattr(slack_notifier_module, "send_run_started_notice", lambda count: calls.append(count))

    items = [
        _FakeItem("tests/test_send_sms_live.py::test_send_sms_native_twilio_end_to_end"),
        _FakeItem("tests/test_runner.py::test_something_unrelated"),
    ]
    conftest.pytest_collection_modifyitems(session=None, config=None, items=items)

    assert calls == [1]


def test_pytest_collection_modifyitems_stays_silent_for_an_ordinary_local_run(monkeypatch):
    """See test_pytest_sessionfinish_stays_silent_on_slack_for_an_ordinary_local_run --
    same gate, same real-world reason."""
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake")
    monkeypatch.setenv("SLACK_CHANNEL", "C123")
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("CANARY_NOTIFY", raising=False)
    calls = []
    monkeypatch.setattr(slack_notifier_module, "send_run_started_notice", lambda count: calls.append(count))

    items = [_FakeItem("tests/test_send_sms_live.py::test_send_sms_native_twilio_end_to_end")]
    conftest.pytest_collection_modifyitems(session=None, config=None, items=items)

    assert calls == []


def test_pytest_collection_modifyitems_stays_silent_when_every_live_test_will_be_skipped(monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake")
    monkeypatch.setenv("SLACK_CHANNEL", "C123")
    calls = []
    monkeypatch.setattr(slack_notifier_module, "send_run_started_notice", lambda count: calls.append(count))

    items = [_FakeItem("tests/test_send_sms_legos_live.py::test_x", skip_condition=True)]
    conftest.pytest_collection_modifyitems(session=None, config=None, items=items)

    assert calls == []


def test_pytest_collection_modifyitems_stays_silent_without_slack_credentials(monkeypatch):
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    monkeypatch.delenv("SLACK_CHANNEL", raising=False)
    calls = []
    monkeypatch.setattr(slack_notifier_module, "send_run_started_notice", lambda count: calls.append(count))

    items = [_FakeItem("tests/test_send_sms_live.py::test_send_sms_native_twilio_end_to_end")]
    conftest.pytest_collection_modifyitems(session=None, config=None, items=items)

    assert calls == []


def test_pytest_collection_modifyitems_stays_silent_when_no_live_tests_collected(monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake")
    monkeypatch.setenv("SLACK_CHANNEL", "C123")
    calls = []
    monkeypatch.setattr(slack_notifier_module, "send_run_started_notice", lambda count: calls.append(count))

    items = [_FakeItem("tests/test_runner.py::test_something_unrelated")]
    conftest.pytest_collection_modifyitems(session=None, config=None, items=items)

    assert calls == []


def test_skipped_live_test_result_records_its_test_file():
    report = type("R", (), {"when": "setup", "skipped": True, "nodeid": "tests/test_send_sms_live.py::test_x",
                            "longrepr": ("f", 1, "Skipped: no data")})()
    saved = list(ALL_RESULTS)
    ALL_RESULTS.clear()
    try:
        conftest.pytest_runtest_logreport(report)
        assert ALL_RESULTS[0].test_file == "tests/test_send_sms_live.py"
    finally:
        ALL_RESULTS.clear()
        ALL_RESULTS.extend(saved)
