"""Real end-to-end group message send test via the Conversations tab
(sidebar) -- opens the EXISTING group thread via search rather than
creating a new group. Skipped automatically when credentials aren't
available in .env.
"""

import os

import pytest
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from frontend_test.credentials import get_agent_account
from frontend_test.runner import ScenarioSet, launch_browser, run_scenario_set
from frontend_test.scenarios.navigation import open_existing_conversation_from_conversations_tab
from frontend_test.scenarios.send_group_message import make_send_group_message_scenario
from frontend_test.targets import get_target

load_dotenv()

pytestmark = pytest.mark.skipif(
    not (os.environ.get("AGENT_46667_EMAIL") and os.environ.get("AGENT_46667_PASSWORD")),
    reason="AGENT_46667_EMAIL/AGENT_46667_PASSWORD not set in .env",
)


def test_send_group_message_from_conversations_tab(tmp_path):
    target = get_target("send_group_message_native_twilio")
    assert target is not None

    account = get_agent_account(target.agent_id, label="group_message_conversations_tab_agent")
    scenario_set = ScenarioSet(
        account=account,
        scenarios={
            "send_group_message_twilio_conversations_tab": make_send_group_message_scenario(
                target, navigate=open_existing_conversation_from_conversations_tab
            )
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

    assert len(results) == 1
    result = results[0]
    assert result.passed, f"Scenario failed: {result.error} (screenshot: {result.screenshot_path})"
