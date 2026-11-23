"""Real end-to-end UI layout-correctness test -- pure geometry check, no
message sent. Verifies the category chip row doesn't overflow its
container and message bubble content stays within its own bounds, reusing
existing conversation history for agent 289335 (SMS/MMS + WhatsApp).
Skipped automatically when credentials aren't available in .env.
"""

import os

import pytest
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from frontend_test.credentials import get_agent_account
from frontend_test.runner import ScenarioSet, launch_browser, run_scenario_set
from frontend_test.scenarios.navigation import open_existing_conversation_by_search
from frontend_test.scenarios.ui_layout_correctness import make_ui_layout_correctness_scenario

load_dotenv()

pytestmark = pytest.mark.skipif(
    not (os.environ.get("AGENT_289335_EMAIL") and os.environ.get("AGENT_289335_PASSWORD")),
    reason="AGENT_289335_EMAIL/AGENT_289335_PASSWORD not set in .env",
)


def test_ui_layout_correctness(tmp_path):
    account = get_agent_account(289335, label="ui_layout_correctness_agent")
    scenario_set = ScenarioSet(
        account=account,
        scenarios={
            "ui_layout_correctness_sms": make_ui_layout_correctness_scenario(
                open_existing_conversation_by_search, "+15550001006"
            ),
            "ui_layout_correctness_whatsapp": make_ui_layout_correctness_scenario(
                open_existing_conversation_by_search, "+15550001008"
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
