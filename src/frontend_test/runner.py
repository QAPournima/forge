"""Groups scenarios into login-batched sets to avoid paying Storefront's
per-login onboarding cost (language, microphone, location, tutorial modal)
once per scenario.

Storefront shows the full onboarding flow after every fresh login. Logging in
once per scenario (N scenarios = N logins = N onboarding sequences) wastes
real time on every local iteration and every scheduled run. Instead, group
scenarios that share one agent account into a ScenarioSet: one login, one
onboarding pass (or none at all, if a valid saved session is restored), then
every scenario in that set runs sequentially in the same browser context.

Typical shape: one set per channel/account combination -- e.g. an SMS set
under an SMS-provisioned agent, a WhatsApp set under a WhatsApp-provisioned
agent -- since different channels generally need different line/account
setups anyway, so this grouping falls out naturally rather than being an
arbitrary split.

Artifacts (this is a UI-focused test suite, so these matter a lot): one
video per SET (Playwright records video at the context level, and a set
shares one context by design -- there is no clean per-scenario video without
giving up the login-batching this module exists for), plus a scenario-scoped
trace (via trace *chunks*, which Playwright does support per-action within a
single context) and a screenshot.

A screenshot is captured for every scenario, pass or fail -- added
2026-09-19 so a passing run has visual proof to attach to a Slack
notification, not just a failing one. The trace chunk stays failure-only
(it's a heavier debugging artifact, not something worth attaching to a
"this passed" notification): passing scenarios' chunks are discarded so
the artifact directory doesn't fill up with noise on green runs.

ALL_RESULTS is a process-wide registry every run_scenario_set() call
appends its results to, added 2026-09-20 so tests/conftest.py's
pytest_sessionfinish hook can collect everything from a whole pytest
invocation and post ONE grouped Slack summary at the end -- without this,
each of the ~15 test files' own `from .runner import run_scenario_set`
import binds the function by value at import time, so monkeypatching
runner.run_scenario_set afterward would silently never intercept those
already-bound calls. Appending inside run_scenario_set itself sidesteps
that entirely: the mutation happens in this module's own function body,
regardless of how any caller imported it.
"""

import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from playwright.sync_api import Page, sync_playwright

from . import login as login_module

ALL_RESULTS: list["ScenarioResult"] = []

DEFAULT_ARTIFACTS_DIR = "tmp-artifacts"

# A scenario that sends a real message generates its own UUID marker and has
# no return value to hand it back through (Scenario is Callable[[Page],
# None], matching every existing scenario file's shape) -- so it reports
# that marker via set_current_execution_id() instead, mirroring this
# module's own ALL_RESULTS registry pattern. run_scenario_set reads and
# resets this around each scenario call so one scenario's id never leaks
# into the next. This is the REAL, backend-visible identifier (the exact
# text sent as the message) -- far more useful for a Datadog log search
# than the test's own internal scenario_name, which never appears in any
# real log line. None for pure-UI scenarios that never send a message.
_current_execution_id: str | None = None


def set_current_execution_id(execution_id: str) -> None:
    global _current_execution_id
    _current_execution_id = execution_id


# Mirrors _current_execution_id above, for scenarios that have no message
# marker to report at all (e.g. template CRUD, which never sends a
# message) but do know which real line they ran against. @line_id:<id> is
# a valid Datadog facet on this org's index -- confirmed live (2026-09-29)
# that it returns real, scoped logs where the scenario's own internal
# scenario_name (the previous fallback) returned zero results.
_current_line_id: int | None = None


def set_current_line_id(line_id: int) -> None:
    global _current_line_id
    _current_line_id = line_id


# Diagnostics captured passively via Playwright's own page.on() listeners
# (console/network), not something a scenario has to opt into -- reset
# around each scenario call the same way _current_execution_id is, so one
# scenario's noise never leaks into the next. Per user reference
# (2026-09-22): surfaced under a failure's diagnostics block, same idea as
# a real test-management tool's network waterfall + browser console panel.
_current_console_errors: list[str] = []
_current_network_errors: list[str] = []

_EXPECTED_RE = re.compile(r"(?im)^Expected:\s*(.+)$")
_RECEIVED_RE = re.compile(r"(?im)^(?:Received|Actual value):\s*(.+)$")
_ASSERT_EQ_RE = re.compile(r"assert\s+(.+?)\s+==\s+(.+?)(?:\n|$)")


def _request_duration_ms(response) -> int | None:
    """Playwright Request.timing.responseEnd is ms from startTime, or -1 if unknown."""
    try:
        timing = getattr(getattr(response, "request", None), "timing", None) or {}
        end = timing.get("responseEnd")
        if end is None or end < 0:
            return None
        return round(end)
    except Exception:  # noqa: BLE001 -- a missing timing field must not drop the 4xx/5xx line
        return None


def _format_network_error(response) -> str:
    line = f"{response.request.method} {response.url} -> {response.status}"
    duration_ms = _request_duration_ms(response)
    if duration_ms is not None:
        line = f"{line} ({duration_ms}ms)"
    return line


def _split_assertion_error(error: BaseException | str) -> tuple[str | None, str | None]:
    """Pull Expected/Received out of Playwright expect() or pytest assert rewrite text."""
    text = str(error)
    expected = _EXPECTED_RE.search(text)
    received = _RECEIVED_RE.search(text)
    if expected or received:
        return (
            expected.group(1).strip() if expected else None,
            received.group(1).strip() if received else None,
        )
    eq = _ASSERT_EQ_RE.search(text)
    if eq:
        return eq.group(2).strip(), eq.group(1).strip()
    return None, None


def _fix_video_duration(video_path: str) -> None:
    """Playwright records video as an open-ended stream and never writes
    back a Segment>Info>Duration field -- confirmed 2026-09-23 by direct
    EBML inspection: the 0x4489 Duration sub-element is absent from a raw
    recording. Every consumer of this file (the report's lightbox player,
    Slack's video upload) reads Duration the same way a browser <video>
    element does, so they all show 0:00 / won't seek. Re-encoding to VP9
    both fixes that (ffmpeg recomputes Duration on any encode) and shrinks
    the file -- Playwright's own VP8 encoder is high-bitrate by design, and
    a reviewer on MR !20 flagged the resulting media size; re-encoding a
    real evidence recording at CRF 38 confirmed 2026-09-29 shrank it from
    3.08MB to 803KB (~74% smaller) at the same resolution, no scaling.
    -cpu-used 4 trades a little compression efficiency for encode speed,
    since this runs synchronously per recording during a test run. Runs
    once here, at the point the file is finalized, so every downstream
    consumer gets the fixed file rather than each needing its own fix.
    Failure here (e.g. ffmpeg not installed) must not fail the scenario --
    the video just keeps showing 0:00 at full size, same as today. If the
    VP9 encode itself fails or times out (confirmed possible on a long
    enough recording -- Qodo review, MR !22), fall back to the original
    stream-copy remux: uncompressed but with Duration still fixed is
    strictly better than losing the duration fix entirely."""
    fixed_path = f"{video_path}.fixed.webm"
    try:
        subprocess.run(
            [
                "ffmpeg", "-y", "-i", video_path,
                "-c:v", "libvpx-vp9", "-crf", "38", "-b:v", "0",
                "-deadline", "good", "-cpu-used", "4",
                fixed_path,
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
        os.replace(fixed_path, video_path)
        return
    except Exception:  # noqa: BLE001 -- see docstring: must not fail the scenario
        if os.path.isfile(fixed_path):
            os.remove(fixed_path)
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-i", video_path, "-c", "copy", fixed_path],
            check=True,
            capture_output=True,
            timeout=30,
        )
        os.replace(fixed_path, video_path)
    except Exception:  # noqa: BLE001 -- see docstring: must not fail the scenario
        if os.path.isfile(fixed_path):
            os.remove(fixed_path)


def _record_console_error(msg) -> None:
    if msg.type == "error":
        _current_console_errors.append(msg.text)


def _record_network_error(response) -> None:
    if response.status >= 400:
        _current_network_errors.append(_format_network_error(response))


@dataclass(frozen=True)
class AgentAccount:
    email: str
    password: str
    label: str  # used for logs and the per-account session-state filename, e.g. "sms_agent"
    agent_id: int | None = None


Scenario = Callable[[Page], None]


@dataclass
class ScenarioResult:
    set_label: str
    scenario_name: str
    passed: bool
    error: str | None = None
    screenshot_path: str | None = None
    trace_path: str | None = None
    video_path: str | None = None  # shared across every scenario in the set -- see module docstring
    skipped: bool = False  # e.g. pytest.mark.skipif for missing test data -- see conftest.py
    timestamp: str | None = None  # UTC ISO-8601, set when the scenario ran -- used for Datadog deep-linking
    execution_id: str | None = None  # real message-marker UUID, when the scenario sent one -- see set_current_execution_id
    line_id: int | None = None  # real QualityHub line id, when the scenario knows one -- see set_current_line_id
    agent_id: int | None = None  # QualityHub agent id of the account the set logged in as
    duration_ms: float | None = None  # wall-clock time of the scenario() call itself; None for onboarding-failure results
    console_errors: list[str] = field(default_factory=list)  # browser console "error"-type messages during this scenario
    network_errors: list[str] = field(default_factory=list)  # "METHOD URL -> STATUS (Nms)" for any 4xx/5xx during this scenario
    expected: str | None = None  # parsed from Playwright/pytest assertion text when present
    received: str | None = None
    browser_fallback_reason: str | None = None  # set when real Chrome failed to launch and this run fell back to bundled Chromium -- see run_all_sets
    test_file: str | None = None  # pytest file that ran the scenario, e.g. tests/test_send_sms_live.py; links a result to its catalog entry


@dataclass
class ScenarioSet:
    account: AgentAccount
    scenarios: dict[str, Scenario]
    session_state_dir: str = ".session-state"
    artifacts_dir: str = DEFAULT_ARTIFACTS_DIR


def session_state_path(scenario_set: ScenarioSet) -> str:
    os.makedirs(scenario_set.session_state_dir, exist_ok=True)
    return os.path.join(scenario_set.session_state_dir, f"{scenario_set.account.label}.json")


def run_scenario_set(browser, scenario_set: ScenarioSet) -> list[ScenarioResult]:
    """Log in / restore session ONCE, resolve onboarding ONCE (or skip it
    entirely when a valid saved session is restored), then run every
    scenario in this set in the same context. One scenario failing does not
    stop the rest of the set.

    Artifacts: a video covers the whole set (one context = one video, see
    module docstring); each scenario gets its own trace chunk (kept only on
    failure) and its own screenshot (kept either way, pass or fail).
    """
    state_path = session_state_path(scenario_set)
    set_artifacts_dir = os.path.join(scenario_set.artifacts_dir, scenario_set.account.label)
    os.makedirs(set_artifacts_dir, exist_ok=True)

    context = login_module.create_context(
        browser, session_state_path=state_path, record_video_dir=set_artifacts_dir
    )
    page = None
    results: list[ScenarioResult] = []

    try:
        page = context.new_page()
        page.on("console", _record_console_error)
        page.on("response", _record_network_error)
        context.tracing.start(screenshots=True, snapshots=True)

        login_module.login_or_restore(
            page,
            context,
            email=scenario_set.account.email,
            password=scenario_set.account.password,
            session_state_path=state_path,
        )

        if not login_module.handle_all_onboarding(page):
            onboarding_screenshot_path = os.path.join(set_artifacts_dir, "onboarding-failure.png")
            try:
                page.screenshot(path=onboarding_screenshot_path, full_page=True)
            except Exception:  # noqa: BLE001 -- a screenshot failure shouldn't hide the real onboarding failure
                onboarding_screenshot_path = None
            results = [
                ScenarioResult(
                    scenario_set.account.label,
                    name,
                    False,
                    "Onboarding never cleared for this set",
                    screenshot_path=onboarding_screenshot_path,
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    agent_id=scenario_set.account.agent_id,
                )
                for name in scenario_set.scenarios
            ]
        else:
            login_module.dismiss_tutorial_modal(page)
            # Settle wait: found live (2026-09-19) that scenarios starting
            # immediately after onboarding/tutorial-dismiss can misfire their
            # first interaction on a page that hasn't finished rendering yet.
            # Every ad-hoc exploration script that worked reliably had this
            # same pause before doing anything else; this runner didn't.
            page.wait_for_timeout(1000)

            for name, scenario in scenario_set.scenarios.items():
                context.tracing.start_chunk(name=name)
                # Assigned before any pre-scenario setup (tutorial dismissal,
                # Escape, the settle wait below) can run -- confirmed live
                # (2026-09-23) that if one of those raises before scenario()
                # is even called, the except block's own
                # `time.monotonic() - scenario_start` would otherwise hit an
                # UnboundLocalError, masking the real error and aborting the
                # whole set instead of recording one failed scenario and
                # continuing.
                scenario_start = time.monotonic()
                try:
                    # Reset BEFORE any pre-scenario setup below (tutorial
                    # dismissal, Escape, the settle wait) -- confirmed live
                    # (2026-09-29, Qodo review) that dismiss_tutorial_modal/
                    # Escape/wait_for_timeout all run inside this SAME try
                    # block, and if any of them raises before reaching this
                    # point, the except branch's failure result would copy
                    # the PRECEDING scenario's execution_id/line_id instead
                    # of correctly reporting neither -- pointing a failure's
                    # Datadog link at an unrelated scenario's identifiers.
                    global _current_execution_id, _current_line_id
                    _current_execution_id = None  # reset -- must not inherit the previous scenario's id
                    _current_line_id = None  # reset -- must not inherit the previous scenario's line_id
                    _current_console_errors.clear()
                    _current_network_errors.clear()

                    login_module.dismiss_tutorial_modal(page)  # can reappear between scenarios
                    # Found live (2026-09-19) running a mixed set (SMS, MMS,
                    # group message, error-case together): a leftover
                    # data-test="modal-backdrop" from the PREVIOUS scenario
                    # (e.g. the group-creation panel) can still be open and
                    # intercepts the next scenario's first click. Escape is a
                    # generic way to close arbitrary open panels/modals
                    # without each scenario needing to know about every other
                    # scenario's leftover state.
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(500)
                    scenario(page)
                    duration_ms = (time.monotonic() - scenario_start) * 1000
                    execution_id = _current_execution_id
                    line_id = _current_line_id
                    console_errors = list(_current_console_errors)
                    network_errors = list(_current_network_errors)
                    context.tracing.stop_chunk()  # no path -- discard, this scenario passed

                    # Per user feedback (2026-09-20): let the UI settle for
                    # a few seconds after a successful send before capturing
                    # the success screenshot, so it shows the finished
                    # result (delivered checkmark, rendered bubble) rather
                    # than a mid-transition state caught right at the
                    # instant the scenario's own assertion passed.
                    page.wait_for_timeout(3000)

                    success_screenshot_path = os.path.join(set_artifacts_dir, f"{name}-success.png")
                    try:
                        page.screenshot(path=success_screenshot_path, full_page=True)
                    except Exception:  # noqa: BLE001 -- a screenshot failure shouldn't fail a passing scenario
                        success_screenshot_path = None

                    results.append(
                        ScenarioResult(
                            scenario_set.account.label,
                            name,
                            True,
                            screenshot_path=success_screenshot_path,
                            timestamp=datetime.now(timezone.utc).isoformat(),
                            agent_id=scenario_set.account.agent_id,
                            execution_id=execution_id,
                            line_id=line_id,
                            duration_ms=duration_ms,
                            console_errors=console_errors,
                            network_errors=network_errors,
                        )
                    )
                except Exception as e:  # noqa: BLE001 -- one scenario's failure must not take down the set
                    duration_ms = (time.monotonic() - scenario_start) * 1000
                    expected, received = _split_assertion_error(e)
                    screenshot_path = os.path.join(set_artifacts_dir, f"{name}-failure.png")
                    trace_path = os.path.join(set_artifacts_dir, f"{name}-trace.zip")
                    with_screenshot = True
                    try:
                        page.screenshot(path=screenshot_path, full_page=True)
                    except Exception:  # noqa: BLE001 -- page may be broken; don't lose the trace over it
                        with_screenshot = False
                    context.tracing.stop_chunk(path=trace_path)
                    results.append(
                        ScenarioResult(
                            scenario_set.account.label,
                            name,
                            False,
                            str(e),
                            screenshot_path=screenshot_path if with_screenshot else None,
                            trace_path=trace_path,
                            timestamp=datetime.now(timezone.utc).isoformat(),
                            agent_id=scenario_set.account.agent_id,
                            execution_id=_current_execution_id,
                            line_id=_current_line_id,
                            duration_ms=duration_ms,
                            console_errors=list(_current_console_errors),
                            network_errors=list(_current_network_errors),
                            expected=expected,
                            received=received,
                        )
                    )
    finally:
        # page can still be None here if context.new_page() itself (or page.on/
        # tracing.start right after it) raised -- confirmed live (2026-09-23)
        # that path/on/tracing.start ran BEFORE the try previously existed,
        # so a failure there skipped this whole block and left the context
        # (and its recording resources) open. Guard every step so cleanup
        # always reaches context.close(), whatever failed and however early.
        if page is not None:
            try:
                context.tracing.stop()
            except Exception:  # noqa: BLE001 -- tracing may never have started; must not skip context.close()
                pass
        video = page.video if page is not None else None
        context.close()  # the video file only finalizes on disk after the context closes
        if video is not None:
            video_path = video.path()
            _fix_video_duration(video_path)
            for result in results:
                result.video_path = video_path

    test_file = os.environ.get("PYTEST_CURRENT_TEST", "").split("::")[0] or None
    for result in results:
        result.test_file = test_file
    ALL_RESULTS.extend(results)
    return results


def launch_browser(p, cdp_port: int | None = None):
    """Launch real Google Chrome; fall back to Playwright's bundled
    Chromium if Chrome fails to launch (not installed, broken install,
    etc.) rather than aborting the run. Returns (browser, fallback_reason)
    -- fallback_reason is None on the normal path.

    This is the ONE shared launcher every caller must go through --
    run_all_sets below, AND every tests/test_*_live.py file (each of which
    used to call p.chromium.launch() directly, completely bypassing this
    logic -- confirmed via a real Qodo review finding on MR!7: CI installs
    only Chrome, so every one of those 33 files would fail to start a
    browser at all in CI, and locally they never got the fallback or its
    reason either)."""
    extra = {}
    if cdp_port is not None:
        extra["args"] = [f"--remote-debugging-port={cdp_port}", "--remote-debugging-address=127.0.0.1"]
    try:
        return p.chromium.launch(channel="chrome", **extra), None
    except Exception as e:  # noqa: BLE001 -- real Chrome missing/broken must not abort the run
        reason = f"Real Chrome failed to launch ({e}); fell back to bundled Chromium"
        return p.chromium.launch(**extra), reason


def run_all_sets(scenario_sets: list[ScenarioSet]) -> list[ScenarioResult]:
    all_results: list[ScenarioResult] = []
    with sync_playwright() as p:
        browser, fallback_reason = launch_browser(p)
        try:
            for scenario_set in scenario_sets:
                results = run_scenario_set(browser, scenario_set)
                if fallback_reason is not None:
                    for result in results:
                        result.browser_fallback_reason = fallback_reason
                all_results.extend(results)
        finally:
            browser.close()
    return all_results
