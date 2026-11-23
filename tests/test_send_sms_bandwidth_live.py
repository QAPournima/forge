"""Real end-to-end SMS send test for the Bandwidth target -- reuses the same
generic send_sms scenario as the Twilio one, just a different target/agent.
Skipped automatically when credentials aren't available in .env.
"""

import os

import pytest
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from frontend_test.credentials import get_agent_account
from frontend_test.runner import ScenarioSet, launch_browser, run_scenario_set
from frontend_test.scenarios.navigation import open_existing_conversation_by_search
from frontend_test.scenarios.send_sms import make_send_sms_scenario
from frontend_test.targets import get_target

load_dotenv()

pytestmark = pytest.mark.skipif(
    not (os.environ.get("AGENT_289335_EMAIL") and os.environ.get("AGENT_289335_PASSWORD")),
    reason="AGENT_289335_EMAIL/AGENT_289335_PASSWORD not set in .env",
)


def test_send_sms_native_bandwidth_end_to_end(tmp_path):
    target = get_target("send_sms_native_bandwidth")
    assert target is not None, "send_sms_native_bandwidth should be a real target -- check targets.py"

    account = get_agent_account(target.agent_id, label="sms_bandwidth_agent")
    scenario_set = ScenarioSet(
        account=account,
        # Opens an existing conversation rather than the "Start a
        # conversation" keypad -- send_sms_native_twilio already covers
        # that keypad flow, per user feedback (2026-09-19).
        scenarios={
            "send_sms_bandwidth_messages_tab": make_send_sms_scenario(
                target, navigate=open_existing_conversation_by_search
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
