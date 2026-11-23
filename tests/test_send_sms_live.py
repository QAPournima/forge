"""Real end-to-end SMS send test, wired through the actual production code
path (credentials -> targets -> ScenarioSet -> runner), not an ad-hoc script.
Skipped automatically when credentials aren't available in .env.
"""

import os

import pytest
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from frontend_test.credentials import get_agent_account
from frontend_test.runner import ScenarioSet, launch_browser, run_scenario_set
from frontend_test.scenarios.send_sms import make_send_sms_scenario
from frontend_test.targets import get_target

load_dotenv()

pytestmark = pytest.mark.skipif(
    not (os.environ.get("AGENT_46667_EMAIL") and os.environ.get("AGENT_46667_PASSWORD")),
    reason="AGENT_46667_EMAIL/AGENT_46667_PASSWORD not set in .env",
)


def test_send_sms_native_twilio_end_to_end(tmp_path):
    target = get_target("send_sms_native_twilio")
    assert target is not None, "send_sms_native_twilio should be a real target -- check targets.py"

    account = get_agent_account(target.agent_id, label="sms_twilio_agent")
    scenario_set = ScenarioSet(
        account=account,
        # Name reflects the navigation category under test (keypad /
        # "Start a conversation"), not just channel+carrier -- per user
        # feedback (2026-09-20): this is a UI test of the entry point
        # itself, not an API test, so the name should say which UI flow.
        scenarios={"send_sms_twilio_keypad": make_send_sms_scenario(target)},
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
