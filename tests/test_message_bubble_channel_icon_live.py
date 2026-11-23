"""Real end-to-end message-bubble channel icon test -- pure UI check, no
message sent. Verifies the SMS/MMS/WhatsApp icon+label under each message
bubble renders correctly on both inbound and outbound bubbles, reusing
existing conversation history for agent 289335 (has both a Bandwidth
SMS/MMS line and a WhatsApp line already exercised by other scenarios).
Skipped automatically when credentials aren't available in .env.
"""

import os

import pytest
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from frontend_test.credentials import get_agent_account
from frontend_test.runner import ScenarioSet, launch_browser, run_scenario_set
from frontend_test.scenarios.message_bubble_channel_icon import make_message_bubble_channel_icon_scenario
from frontend_test.scenarios.navigation import open_existing_conversation_by_search

load_dotenv()

pytestmark = pytest.mark.skipif(
    not (os.environ.get("AGENT_289335_EMAIL") and os.environ.get("AGENT_289335_PASSWORD")),
    reason="AGENT_289335_EMAIL/AGENT_289335_PASSWORD not set in .env",
)


def test_message_bubble_channel_icons(tmp_path):
    account = get_agent_account(289335, label="message_bubble_channel_icon_agent")
    scenario_set = ScenarioSet(
        account=account,
        scenarios={
            "message_bubble_channel_icon_sms": make_message_bubble_channel_icon_scenario(
                open_existing_conversation_by_search, "+15550001006", "SMS"
            ),
            "message_bubble_channel_icon_mms": make_message_bubble_channel_icon_scenario(
                open_existing_conversation_by_search, "+15550001005", "MMS"
            ),
            "message_bubble_channel_icon_whatsapp": make_message_bubble_channel_icon_scenario(
                open_existing_conversation_by_search, "+15550001008", "WhatsApp"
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

    assert len(results) == 3
    for result in results:
        assert result.passed, f"{result.scenario_name} failed: {result.error} (screenshot: {result.screenshot_path})"
