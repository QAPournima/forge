"""Real end-to-end Messages-tab filter/category UI regression test --
pure UI behavior (chip clicks, scroll, sort), no message sent. Per user
feedback (2026-09-20): as a user, click through each category chip and
scroll the list, verifying nothing is frozen/broken.

Skipped automatically when credentials aren't available in .env, same
convention as every other live test in this suite.
"""

import os

import pytest
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from frontend_test.credentials import get_agent_account
from frontend_test.runner import ScenarioSet, launch_browser, run_scenario_set
from frontend_test.scenarios.messages_tab_filters_ui import make_messages_tab_filters_scenario

load_dotenv()

pytestmark = pytest.mark.skipif(
    not (os.environ.get("AGENT_289335_EMAIL") and os.environ.get("AGENT_289335_PASSWORD")),
    reason="AGENT_289335_EMAIL/AGENT_289335_PASSWORD not set in .env",
)


def test_messages_tab_filters_ui(tmp_path):
    account = get_agent_account(289335, label="messages_tab_filters_agent")
    scenario_set = ScenarioSet(
        account=account,
        scenarios={"messages_tab_filters_ui": make_messages_tab_filters_scenario()},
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

    assert len(results) == 1
    result = results[0]
    assert result.passed, f"Scenario failed: {result.error} (screenshot: {result.screenshot_path})"
