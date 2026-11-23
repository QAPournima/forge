"""Real end-to-end Settings > Inbox settings category-visibility test --
pure UI check, no message sent. Verifies unchecking a category in Settings
hides its chip from the Messages tab filter row, and re-checking it
restores the chip, reusing agent 289335 (has both SMS/MMS and WhatsApp
categories to exercise). Skipped automatically when credentials aren't
available in .env.
"""

import os

import pytest
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from frontend_test.credentials import get_agent_account
from frontend_test.runner import ScenarioSet, launch_browser, run_scenario_set
from frontend_test.scenarios.inbox_settings_category_visibility import (
    make_inbox_settings_category_visibility_scenario,
)

load_dotenv()

pytestmark = pytest.mark.skipif(
    not (os.environ.get("AGENT_289335_EMAIL") and os.environ.get("AGENT_289335_PASSWORD")),
    reason="AGENT_289335_EMAIL/AGENT_289335_PASSWORD not set in .env",
)


def test_inbox_settings_category_visibility(tmp_path):
    account = get_agent_account(289335, label="inbox_settings_category_visibility_agent")
    scenario_set = ScenarioSet(
        account=account,
        scenarios={
            "inbox_settings_category_visibility_sms": make_inbox_settings_category_visibility_scenario(
                "SmsMms", "SMS"
            ),
            "inbox_settings_category_visibility_whatsapp": make_inbox_settings_category_visibility_scenario(
                "Whatsapp", "WhatsApp"
            ),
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
