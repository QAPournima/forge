"""Real end-to-end error-case test: attaching an unsupported file type to an
MMS composer must be rejected by Storefront's own frontend validation, not
silently sent. Skipped automatically when credentials aren't available in
.env.
"""

import os

import pytest
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from frontend_test.credentials import get_agent_account
from frontend_test.runner import ScenarioSet, launch_browser, run_scenario_set
from frontend_test.scenarios.send_mms_invalid_attachment import (
    make_mms_invalid_attachment_error_scenario,
)
from frontend_test.targets import get_target

load_dotenv()

pytestmark = pytest.mark.skipif(
    not (os.environ.get("AGENT_46667_EMAIL") and os.environ.get("AGENT_46667_PASSWORD")),
    reason="AGENT_46667_EMAIL/AGENT_46667_PASSWORD not set in .env",
)


def test_mms_invalid_attachment_is_rejected(tmp_path):
    target = get_target("send_mms_native_twilio")
    assert target is not None, "send_mms_native_twilio should be a real target -- check targets.py"

    account = get_agent_account(target.agent_id, label="mms_invalid_attachment_agent")
    scenario_set = ScenarioSet(
        account=account,
        scenarios={"mms_invalid_attachment_error": make_mms_invalid_attachment_error_scenario(target)},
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
