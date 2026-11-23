"""Real end-to-end MES-5235 regression test -- group creation in a
narrow (below-992px) viewport must open the new group's thread
immediately, without a resize. Covers both the straightforward
already-narrow case and the wide-to-narrow-mid-flight breakpoint-staleness
edge case flagged by QualityHub-Greptile on hydra MR !6451. Skipped
automatically when credentials aren't available in .env.
"""

import os

import pytest
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from frontend_test.credentials import get_agent_account
from frontend_test.runner import ScenarioSet, launch_browser, run_scenario_set
from frontend_test.scenarios.group_creation_reduced_view import (
    make_group_creation_breakpoint_staleness_scenario,
    make_group_creation_reduced_view_scenario,
)
from frontend_test.targets import get_target

load_dotenv()

pytestmark = pytest.mark.skipif(
    not (os.environ.get("AGENT_46667_EMAIL") and os.environ.get("AGENT_46667_PASSWORD")),
    reason="AGENT_46667_EMAIL/AGENT_46667_PASSWORD not set in .env",
)


def test_group_creation_reduced_view(tmp_path):
    account = get_agent_account(46667, label="group_creation_reduced_view_agent")
    target = get_target("send_group_message_native_twilio")
    scenario_set = ScenarioSet(
        account=account,
        scenarios={
            "group_creation_reduced_view": make_group_creation_reduced_view_scenario(target),
            "group_creation_breakpoint_staleness": make_group_creation_breakpoint_staleness_scenario(target),
        },
        session_state_dir=str(tmp_path / "session-state"),
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    with sync_playwright() as p:
        browser, _browser_fallback_reason = launch_browser(p)
        if _browser_fallback_reason:
            print(f"[browser-fallback] {_browser_fallback_reason}")
        try:
            results = run_scenario_set(browser, scenario_set)
        finally:
            browser.close()

    assert len(results) == 2
    for result in results:
        assert result.passed, f"{result.scenario_name} failed: {result.error} (screenshot: {result.screenshot_path})"
