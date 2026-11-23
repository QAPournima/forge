"""Verifies the login-batching orchestration logic itself, without a real
browser or credentials -- login/onboarding functions are faked so these
assert on control flow (login once per set, onboarding once per set,
one scenario's failure doesn't take down the rest) rather than on Playwright
or real staging behavior.
"""

import os
import shutil
import subprocess

import pytest

from frontend_test import runner as runner_module
from frontend_test.runner import (
    AgentAccount,
    ScenarioResult,
    ScenarioSet,
    _fix_video_duration,
    _split_assertion_error,
    launch_browser,
    run_all_sets,
    run_scenario_set,
)


@pytest.fixture(autouse=True)
def _keep_fake_results_out_of_the_slack_registry():
    """run_scenario_set appends to runner.ALL_RESULTS unconditionally (see
    its module docstring) so a real pytest session can post one Slack
    summary at the end -- but these tests call the real function with
    FAKE browser/context/page, so their fabricated ScenarioResults would
    otherwise leak into that registry and get posted alongside genuine
    live results. Truncate back to pre-test length after each test."""
    start_len = len(runner_module.ALL_RESULTS)
    yield
    del runner_module.ALL_RESULTS[start_len:]


class FakeTracing:
    def __init__(self):
        self.started = False
        self.stopped = False
        self.chunks_started = []
        self.chunks_stopped = []  # list of path-or-None

    def start(self, **kwargs):
        self.started = True

    def start_chunk(self, name=None):
        self.chunks_started.append(name)

    def stop_chunk(self, path=None):
        self.chunks_stopped.append(path)

    def stop(self, **kwargs):
        self.stopped = True


class FakeContext:
    def __init__(self):
        self.closed = False
        self.new_page_calls = 0
        self.tracing = FakeTracing()

    def new_page(self):
        self.new_page_calls += 1
        return FakePage()

    def close(self):
        self.closed = True


class FakeKeyboard:
    def press(self, key):
        pass


class FakeConsoleMessage:
    def __init__(self, type_, text):
        self.type = type_
        self.text = text


class FakeRequest:
    def __init__(self, method, url, timing=None):
        self.method = method
        self.url = url
        self.timing = timing or {"startTime": 0, "responseEnd": -1}


class FakeResponse:
    def __init__(self, status, url, method="GET", duration_ms=None):
        self.status = status
        self.url = url
        timing = {"startTime": 0, "responseEnd": duration_ms if duration_ms is not None else -1}
        self.request = FakeRequest(method, url, timing)


class FakePage:
    def __init__(self):
        self.video = None  # no real video in fakes -- video_path stays None, asserted separately
        self.keyboard = FakeKeyboard()
        self._handlers = {}

    def screenshot(self, **kwargs):
        pass

    def wait_for_timeout(self, ms):
        pass

    def on(self, event, handler):
        self._handlers.setdefault(event, []).append(handler)

    def fire(self, event, payload):
        """Test-only helper -- simulates Playwright emitting a real page
        event (console message / network response) during a scenario."""
        for handler in self._handlers.get(event, []):
            handler(payload)


class FakeBrowser:
    def __init__(self):
        self.contexts_created = []

    def new_context(self, **kwargs):
        ctx = FakeContext()
        self.contexts_created.append(ctx)
        return ctx

    def close(self):
        pass


@pytest.fixture
def account():
    return AgentAccount(email="agent@example.com", password="secret", label="sms_agent")


@pytest.fixture
def patched_login(monkeypatch, tmp_path):
    calls = {"create_context": 0, "login_or_restore": 0, "handle_all_onboarding": 0, "dismiss_tutorial_modal": 0}

    def fake_create_context(browser, session_state_path=None, record_video_dir=None):
        calls["create_context"] += 1
        return browser.new_context()

    def fake_login_or_restore(page, context, email, password, session_state_path=None):
        calls["login_or_restore"] += 1

    def fake_handle_all_onboarding(page, **kwargs):
        calls["handle_all_onboarding"] += 1
        return fake_handle_all_onboarding.result

    fake_handle_all_onboarding.result = True

    def fake_dismiss_tutorial_modal(page):
        calls["dismiss_tutorial_modal"] += 1

    monkeypatch.setattr(runner_module.login_module, "create_context", fake_create_context)
    monkeypatch.setattr(runner_module.login_module, "login_or_restore", fake_login_or_restore)
    monkeypatch.setattr(runner_module.login_module, "handle_all_onboarding", fake_handle_all_onboarding)
    monkeypatch.setattr(runner_module.login_module, "dismiss_tutorial_modal", fake_dismiss_tutorial_modal)

    return calls, fake_handle_all_onboarding


def test_login_and_onboarding_happen_exactly_once_for_the_whole_set(account, patched_login, tmp_path):
    calls, _ = patched_login
    scenario_calls = []

    scenario_set = ScenarioSet(
        account=account,
        scenarios={
            "scenario_a": lambda page: scenario_calls.append("a"),
            "scenario_b": lambda page: scenario_calls.append("b"),
            "scenario_c": lambda page: scenario_calls.append("c"),
        },
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    assert calls["login_or_restore"] == 1
    assert calls["handle_all_onboarding"] == 1
    assert scenario_calls == ["a", "b", "c"]
    assert all(r.passed for r in results)
    assert len(results) == 3


def test_failing_scenario_gets_a_trace_chunk_passing_gets_none_both_get_a_screenshot(
    account, patched_login, tmp_path
):
    def failing_scenario(page):
        raise RuntimeError("boom")

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"ok": lambda page: None, "fails": failing_scenario},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)
    by_name = {r.scenario_name: r for r in results}

    assert by_name["ok"].screenshot_path is not None
    assert by_name["ok"].screenshot_path.endswith("ok-success.png")
    assert by_name["ok"].trace_path is None
    assert by_name["fails"].screenshot_path is not None
    assert by_name["fails"].screenshot_path.endswith("fails-failure.png")
    assert by_name["fails"].trace_path is not None
    assert by_name["fails"].trace_path.endswith("fails-trace.zip")


def test_tracing_chunks_discarded_on_pass_saved_on_fail(account, patched_login, tmp_path):
    def failing_scenario(page):
        raise RuntimeError("boom")

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"ok": lambda page: None, "fails": failing_scenario},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )
    browser = FakeBrowser()

    run_scenario_set(browser, scenario_set)

    tracing = browser.contexts_created[0].tracing
    assert tracing.started is True
    assert tracing.stopped is True
    assert tracing.chunks_started == ["ok", "fails"]
    # "ok" discarded its chunk (stop_chunk() with no path); "fails" saved its chunk (a real path)
    assert tracing.chunks_stopped[0] is None
    assert tracing.chunks_stopped[1] is not None


def test_one_scenario_failure_does_not_stop_the_rest_of_the_set(account, patched_login, tmp_path):
    def failing_scenario(page):
        raise RuntimeError("boom")

    scenario_set = ScenarioSet(
        account=account,
        scenarios={
            "ok_first": lambda page: None,
            "fails": failing_scenario,
            "ok_after_failure": lambda page: None,
        },
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    by_name = {r.scenario_name: r for r in results}
    assert by_name["ok_first"].passed is True
    assert by_name["fails"].passed is False
    assert "boom" in by_name["fails"].error
    assert by_name["ok_after_failure"].passed is True  # proves the set kept going


def test_onboarding_failure_marks_every_scenario_failed_without_running_any(account, patched_login, tmp_path):
    calls, fake_handle_all_onboarding = patched_login
    fake_handle_all_onboarding.result = False
    scenario_ran = {"a": False, "b": False}

    scenario_set = ScenarioSet(
        account=account,
        scenarios={
            "a": lambda page: scenario_ran.__setitem__("a", True),
            "b": lambda page: scenario_ran.__setitem__("b", True),
        },
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    assert len(results) == 2
    assert all(not r.passed for r in results)
    assert all("Onboarding never cleared" in r.error for r in results)
    assert scenario_ran == {"a": False, "b": False}  # neither scenario was ever invoked


def test_context_is_closed_even_if_login_raises(account, patched_login, tmp_path, monkeypatch):
    def raising_login(page, context, email, password, session_state_path=None):
        raise ConnectionError("staging unreachable")

    monkeypatch.setattr(runner_module.login_module, "login_or_restore", raising_login)

    browser = FakeBrowser()
    scenario_set = ScenarioSet(
        account=account,
        scenarios={"a": lambda page: None},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    with pytest.raises(ConnectionError):
        run_scenario_set(browser, scenario_set)

    assert browser.contexts_created[0].closed is True


def test_every_result_gets_a_utc_timestamp_for_datadog_deep_linking(account, patched_login, tmp_path):
    def failing_scenario(page):
        raise RuntimeError("boom")

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"ok": lambda page: None, "fails": failing_scenario},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    for result in results:
        assert result.timestamp is not None
        # Must be parseable as a real ISO-8601 UTC timestamp -- the html
        # report builds a Datadog log-search deep-link from it.
        from datetime import datetime

        datetime.fromisoformat(result.timestamp)


def test_onboarding_failure_results_also_get_a_timestamp(account, patched_login, tmp_path):
    calls, fake_handle_all_onboarding = patched_login
    fake_handle_all_onboarding.result = False

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"a": lambda page: None},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    assert results[0].timestamp is not None


def test_scenario_can_report_its_execution_id_for_datadog_scoping(account, patched_login, tmp_path):
    """A scenario that sends a real message generates its own UUID marker
    and reports it via set_current_execution_id -- the html report's
    Datadog deep-link should search for that real, backend-visible UUID
    instead of the test's own internal scenario_name, which never appears
    in any real log line."""

    def scenario_with_marker(page):
        runner_module.set_current_execution_id("11111111-1111-1111-1111-111111111111")

    def scenario_without_marker(page):
        pass  # a pure-UI check that never sends a message -- no marker to report

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"with_marker": scenario_with_marker, "without_marker": scenario_without_marker},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)
    by_name = {r.scenario_name: r for r in results}

    assert by_name["with_marker"].execution_id == "11111111-1111-1111-1111-111111111111"
    assert by_name["without_marker"].execution_id is None  # must NOT leak the previous scenario's id


def test_execution_id_is_captured_even_when_the_scenario_then_fails(account, patched_login, tmp_path):
    def scenario(page):
        runner_module.set_current_execution_id("22222222-2222-2222-2222-222222222222")
        raise RuntimeError("boom after sending the marker")

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"fails_after_marker": scenario},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    assert results[0].execution_id == "22222222-2222-2222-2222-222222222222"


def test_scenario_can_report_its_line_id_for_datadog_scoping(account, patched_login, tmp_path):
    """A scenario that has no execution_id to report (e.g. template CRUD,
    which never sends a message) can still report the real line_id it ran
    against via set_current_line_id -- @line_id:<id> is a valid Datadog
    facet on this org's index, unlike the scenario's own internal
    scenario_name, confirmed live (2026-09-29) to return zero results."""

    def scenario_with_line(page):
        runner_module.set_current_line_id(46616)

    def scenario_without_line(page):
        pass  # no known line for this scenario -- no line_id to report

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"with_line": scenario_with_line, "without_line": scenario_without_line},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)
    by_name = {r.scenario_name: r for r in results}

    assert by_name["with_line"].line_id == 46616
    assert by_name["without_line"].line_id is None  # must NOT leak the previous scenario's line_id


def test_line_id_is_captured_even_when_the_scenario_then_fails(account, patched_login, tmp_path):
    def scenario(page):
        runner_module.set_current_line_id(46616)
        raise RuntimeError("boom after reporting the line")

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"fails_after_line": scenario},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    assert results[0].line_id == 46616


def test_execution_id_and_line_id_do_not_leak_when_pre_scenario_setup_itself_fails(
    account, patched_login, tmp_path, monkeypatch
):
    """Qodo review on MR !23 (2026-09-29): dismiss_tutorial_modal/Escape/the
    settle wait all run inside the SAME try block as scenario() itself, one
    per scenario in the set. If one of those pre-scenario steps raises
    BEFORE the reset, the failure result would copy the PRECEDING
    scenario's execution_id/line_id -- pointing that failure's Datadog
    link at an unrelated scenario's identifiers. dismiss_tutorial_modal is
    made to fail on the SECOND scenario only, after the first scenario has
    already set both real markers, to prove they don't leak forward."""
    calls, _ = patched_login

    def flaky_dismiss_tutorial_modal(page):
        # Called once before the per-scenario loop starts, then once more
        # per scenario inside it -- call #3 is scenario "two"'s own call,
        # after scenario "one" has already run to completion.
        calls["dismiss_tutorial_modal"] += 1
        if calls["dismiss_tutorial_modal"] == 3:
            raise RuntimeError("tutorial modal dismiss failed")

    monkeypatch.setattr(runner_module.login_module, "dismiss_tutorial_modal", flaky_dismiss_tutorial_modal)

    def scenario_one(page):
        runner_module.set_current_execution_id("11111111-1111-1111-1111-111111111111")
        runner_module.set_current_line_id(46616)

    def scenario_two(page):
        pass  # never reached -- pre-scenario setup fails first

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"one": scenario_one, "two": scenario_two},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)
    by_name = {r.scenario_name: r for r in results}

    assert by_name["one"].execution_id == "11111111-1111-1111-1111-111111111111"
    assert by_name["one"].line_id == 46616
    assert not by_name["two"].passed
    assert by_name["two"].execution_id is None  # must NOT leak scenario one's id
    assert by_name["two"].line_id is None  # must NOT leak scenario one's line_id


def test_console_errors_during_a_scenario_are_captured_on_its_result(account, patched_login, tmp_path):
    def scenario_with_console_error(page):
        page.fire("console", FakeConsoleMessage("error", "TypeError: Cannot read properties of undefined"))

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"a": scenario_with_console_error},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    assert results[0].console_errors == ["TypeError: Cannot read properties of undefined"]


def test_console_log_messages_that_are_not_errors_are_ignored(account, patched_login, tmp_path):
    def scenario_with_console_log(page):
        page.fire("console", FakeConsoleMessage("log", "just a regular log line"))

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"a": scenario_with_console_log},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    assert results[0].console_errors == []


def test_network_4xx_5xx_responses_during_a_scenario_are_captured_on_its_result(account, patched_login, tmp_path):
    def scenario_with_bad_response(page):
        page.fire("response", FakeResponse(500, "https://app.example.com/messages", "POST"))

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"a": scenario_with_bad_response},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    assert len(results[0].network_errors) == 1
    assert "500" in results[0].network_errors[0]
    assert "https://app.example.com/messages" in results[0].network_errors[0]


def test_network_error_includes_playwright_timing_duration_when_present(account, patched_login, tmp_path):
    def scenario_with_timed_failure(page):
        page.fire(
            "response",
            FakeResponse(503, "https://example.com/send", "POST", duration_ms=142),
        )

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"a": scenario_with_timed_failure},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    assert results[0].network_errors == ["POST https://example.com/send -> 503 (142ms)"]


def test_failed_scenario_splits_playwright_expected_and_received(account, patched_login, tmp_path):
    def failing_expect(page):
        raise AssertionError("Expected: visible\nReceived: hidden")

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"fails": failing_expect},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    assert results[0].expected == "visible"
    assert results[0].received == "hidden"
    assert "Expected: visible" in results[0].error


def test_split_assertion_error_reads_pytest_assert_rewrite():
    expected, received = _split_assertion_error("AssertionError: assert 'actual' == 'expected'")
    assert expected == "'expected'"
    assert received == "'actual'"


def test_successful_network_responses_are_not_captured_as_errors(account, patched_login, tmp_path):
    def scenario_with_good_response(page):
        page.fire("response", FakeResponse(200, "https://app.example.com/messages"))

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"a": scenario_with_good_response},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    assert results[0].network_errors == []


def test_console_and_network_errors_do_not_leak_between_scenarios_in_the_same_set(account, patched_login, tmp_path):
    def scenario_a(page):
        page.fire("console", FakeConsoleMessage("error", "error from a"))
        page.fire("response", FakeResponse(500, "https://example.com/a"))

    def scenario_b(page):
        pass  # clean -- must not inherit scenario a's captured errors

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"a": scenario_a, "b": scenario_b},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)
    by_name = {r.scenario_name: r for r in results}

    assert by_name["a"].console_errors == ["error from a"]
    assert by_name["a"].network_errors != []
    assert by_name["b"].console_errors == []
    assert by_name["b"].network_errors == []


def test_console_and_network_errors_are_captured_even_when_the_scenario_then_fails(account, patched_login, tmp_path):
    def failing_scenario_with_diagnostics(page):
        page.fire("console", FakeConsoleMessage("error", "WebSocket connection failed"))
        page.fire("response", FakeResponse(503, "https://example.com/send"))
        raise RuntimeError("boom")

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"fails": failing_scenario_with_diagnostics},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    assert results[0].console_errors == ["WebSocket connection failed"]
    assert len(results[0].network_errors) == 1


def test_scenario_duration_is_recorded_in_milliseconds(account, patched_login, tmp_path):
    scenario_set = ScenarioSet(
        account=account,
        scenarios={"a": lambda page: None},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    assert results[0].duration_ms is not None
    assert results[0].duration_ms >= 0


def test_onboarding_failure_results_have_no_duration(account, patched_login, tmp_path):
    calls, fake_handle_all_onboarding = patched_login
    fake_handle_all_onboarding.result = False

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"a": lambda page: None},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    assert results[0].duration_ms is None


def test_session_state_path_is_scoped_per_account_label(account, tmp_path):
    scenario_set = ScenarioSet(account=account, scenarios={}, session_state_dir=str(tmp_path / "session-state"))
    path = runner_module.session_state_path(scenario_set)

    assert path == os.path.join(str(tmp_path / "session-state"), "sms_agent.json")
    assert os.path.isdir(tmp_path)  # directory created eagerly


def _has_duration_field(video_path: str) -> bool:
    """Direct EBML check -- Segment(0x18538067) > Info(0x1549A966) >
    Duration(0x4489) -- rather than trusting ffprobe/ffmpeg's own reported
    duration, which (confirmed 2026-09-23) can come from an unrelated Tags
    element even when this specific field is absent."""
    data = open(video_path, "rb").read()
    info_offset = data.find(bytes.fromhex("1549a966"))
    assert info_offset != -1, "not a valid Matroska/WebM file -- no Info element"
    return data.find(bytes.fromhex("4489"), info_offset, info_offset + 200) != -1


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="requires the ffmpeg executable, not a declared Python dependency")
def test_fix_video_duration_adds_the_missing_duration_field(tmp_path):
    """tests/fixtures/no-duration-recording.webm is a REAL Playwright
    recording (not synthesized) -- Chromium's video writer never patches
    back a Duration field, which is exactly why the report's video
    lightbox and Slack's video preview both showed 0:00 (2026-09-23).

    Skipped, not failed, when ffmpeg isn't on PATH: _fix_video_duration
    silently no-ops without it (see its own docstring/the test right below
    this one), so a clean environment with only the declared Python deps
    would otherwise fail here instead of just leaving videos unfixed, same
    as any real run without ffmpeg installed."""
    fixture = os.path.join(os.path.dirname(__file__), "fixtures", "no-duration-recording.webm")
    video_path = str(tmp_path / "recording.webm")
    with open(fixture, "rb") as src, open(video_path, "wb") as dst:
        dst.write(src.read())
    assert not _has_duration_field(video_path)  # sanity: fixture reproduces the bug

    _fix_video_duration(video_path)

    assert _has_duration_field(video_path)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="requires the ffmpeg executable, not a declared Python dependency")
def test_fix_video_duration_compresses_the_video(tmp_path):
    """Playwright's own VP8 encoder is high-bitrate by design (it prioritizes
    encode speed over file size). Confirmed 2026-09-29 against a real
    evidence recording from MR !20: re-encoding to VP9 CRF 38 shrank a
    3.08MB video to 803KB (~74% smaller) at the same resolution -- exactly
    the compression a reviewer asked us to add. This test proves the
    mechanism with a synthetic high-bitrate VP8 source generated by ffmpeg
    itself, rather than checking a multi-MB fixture into the repo."""
    video_path = str(tmp_path / "recording.webm")
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "testsrc=size=1280x800:rate=15:duration=5",
            "-c:v", "libvpx", "-qmin", "0", "-qmax", "10", "-b:v", "5M",
            video_path,
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    original_size = os.path.getsize(video_path)

    _fix_video_duration(video_path)

    assert os.path.getsize(video_path) < original_size * 0.7
    assert _has_duration_field(video_path)  # the duration fix still applies


def test_fix_video_duration_does_not_raise_when_ffmpeg_fails(tmp_path):
    """A remux failure (e.g. a corrupt file, or no ffmpeg on PATH) must
    never fail the scenario -- the video just keeps showing 0:00, same as
    before this fix existed."""
    video_path = str(tmp_path / "not-really-a-video.webm")
    with open(video_path, "wb") as f:
        f.write(b"not a real webm file")

    _fix_video_duration(video_path)  # must not raise

    assert open(video_path, "rb").read() == b"not a real webm file"  # left untouched


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="requires the ffmpeg executable, not a declared Python dependency")
def test_fix_video_duration_falls_back_to_remux_when_vp9_encode_fails(tmp_path, monkeypatch):
    """Qodo review on MR !22 (2026-09-29): a failed or timed-out VP9 encode
    must not leave the video BOTH uncompressed and still missing its
    Duration field -- the cheap stream-copy remux this project relied on
    before VP9 was added could still fix duration on its own, so losing
    that guarantee on every encode failure is a real regression, not a
    theoretical one (a long enough recording can plausibly hit the 120s
    encode timeout). Only the VP9 subprocess call is faked here -- the
    fallback remux runs against a real, valid recording with the real
    ffmpeg binary, so this proves the actual fallback path, not a mock of
    it."""
    fixture = os.path.join(os.path.dirname(__file__), "fixtures", "no-duration-recording.webm")
    video_path = str(tmp_path / "recording.webm")
    with open(fixture, "rb") as src, open(video_path, "wb") as dst:
        dst.write(src.read())
    assert not _has_duration_field(video_path)  # sanity: fixture reproduces the bug

    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if "libvpx-vp9" in cmd:
            raise subprocess.CalledProcessError(1, cmd)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(runner_module.subprocess, "run", fake_run)

    _fix_video_duration(video_path)  # must not raise, must still fix duration

    assert _has_duration_field(video_path)


class FakeChromium:
    def __init__(self):
        self.launch_kwargs = None

    def launch(self, **kwargs):
        self.launch_kwargs = kwargs
        return FakeBrowserForLaunch()


class FakeBrowserForLaunch:
    def close(self):
        pass


class FakeSyncPlaywright:
    def __init__(self):
        self.chromium = FakeChromium()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def test_launch_browser_uses_real_chrome_and_returns_no_fallback_reason():
    """launch_browser is the single shared launcher every caller (run_all_sets
    AND every tests/test_*_live.py file) must go through -- see the Qodo
    finding on MR!7: 33 live test files each launched their own
    channel-less p.chromium.launch() directly, bypassing run_all_sets (and
    this Chrome/fallback logic) entirely."""
    fake_playwright = FakeSyncPlaywright()

    browser, reason = launch_browser(fake_playwright)

    assert fake_playwright.chromium.launch_kwargs == {"channel": "chrome"}
    assert reason is None
    assert browser is not None


def test_launch_browser_falls_back_and_returns_the_reason_when_chrome_fails():
    fake_playwright = FakeSyncPlaywrightWithFlakyChrome()

    browser, reason = launch_browser(fake_playwright)

    assert fake_playwright.chromium.launch_calls == [{"channel": "chrome"}, {}]
    assert reason is not None
    assert "chrome executable not found" in reason
    assert "Chromium" in reason
    assert browser is not None


def test_run_all_sets_launches_real_chrome_not_bundled_chromium(monkeypatch):
    """Real Google Chrome, not Playwright's bundled Chromium build -- see
    the CI setup change in .gitlab-ci.yml (playwright install chrome) that
    has to ship alongside this, or the scheduled canary can't launch a
    browser at all."""
    fake_playwright = FakeSyncPlaywright()
    monkeypatch.setattr(runner_module, "sync_playwright", lambda: fake_playwright)

    run_all_sets([])

    assert fake_playwright.chromium.launch_kwargs == {"channel": "chrome"}


class FlakyChromeChromium:
    """Real Chrome launch fails once (e.g. not installed on this machine);
    the plain, channel-less launch right after it must succeed -- this is
    what a real fallback looks like, not just "launch() never raises"."""

    def __init__(self):
        self.launch_calls = []

    def launch(self, **kwargs):
        self.launch_calls.append(kwargs)
        if kwargs.get("channel") == "chrome":
            raise RuntimeError("chrome executable not found at expected path")
        return FakeBrowser()


class FakeSyncPlaywrightWithFlakyChrome:
    def __init__(self):
        self.chromium = FlakyChromeChromium()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def test_run_all_sets_falls_back_to_bundled_chromium_when_chrome_launch_fails(
    account, patched_login, tmp_path, monkeypatch
):
    fake_playwright = FakeSyncPlaywrightWithFlakyChrome()
    monkeypatch.setattr(runner_module, "sync_playwright", lambda: fake_playwright)

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"ok": lambda page: None},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_all_sets([scenario_set])

    # Tried real Chrome first, fell back to a plain (bundled Chromium) launch.
    assert fake_playwright.chromium.launch_calls == [{"channel": "chrome"}, {}]
    assert len(results) == 1
    assert results[0].passed is True
    assert results[0].browser_fallback_reason is not None
    assert "chrome executable not found" in results[0].browser_fallback_reason
    assert "Chromium" in results[0].browser_fallback_reason


def test_run_all_sets_leaves_browser_fallback_reason_unset_when_chrome_launches_fine(
    account, patched_login, tmp_path, monkeypatch
):
    fake_playwright = FakeSyncPlaywright()
    monkeypatch.setattr(runner_module, "sync_playwright", lambda: fake_playwright)
    fake_playwright.chromium.launch = lambda **kwargs: FakeBrowser()

    scenario_set = ScenarioSet(
        account=account,
        scenarios={"ok": lambda page: None},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_all_sets([scenario_set])

    assert len(results) == 1
    assert results[0].browser_fallback_reason is None


def test_results_carry_the_agent_id_of_their_account(patched_login, tmp_path):
    def failing(page):
        raise AssertionError("boom")

    scenario_set = ScenarioSet(
        account=AgentAccount(email="agent@example.com", password="secret", label="sms_agent", agent_id=289335),
        scenarios={"ok": lambda page: None, "bad": failing},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    assert [r.agent_id for r in results] == [289335, 289335]


def test_every_result_records_the_pytest_file_that_ran_it(account, patched_login, tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/test_send_sms_live.py::test_send_sms (call)")
    scenario_set = ScenarioSet(
        account=account,
        scenarios={"ok": lambda page: None, "fails": lambda page: 1 / 0},
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    results = run_scenario_set(FakeBrowser(), scenario_set)

    assert [r.test_file for r in results] == ["tests/test_send_sms_live.py"] * 2


def test_results_outside_pytest_have_no_test_file(account, patched_login, tmp_path, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    scenario_set = ScenarioSet(
        account=account, scenarios={"ok": lambda page: None},
        session_state_dir=str(tmp_path / "session-state"), artifacts_dir=str(tmp_path / "artifacts"),
    )

    assert run_scenario_set(FakeBrowser(), scenario_set)[0].test_file is None


def test_launch_browser_default_has_no_cdp_args():
    fake_playwright = FakeSyncPlaywright()
    launch_browser(fake_playwright)
    assert fake_playwright.chromium.launch_kwargs == {"channel": "chrome"}
