"""Real end-to-end SMS/MMS template CRUD test -- creates, edits, and
deletes a template via the composer's template picker on a real staging
conversation (agent 46667, +15550001006). Skipped automatically when
credentials aren't available in .env.
"""

import os

import pytest
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from frontend_test.credentials import get_agent_account
from frontend_test.runner import ScenarioSet, launch_browser, run_scenario_set
from frontend_test.scenarios.sms_template_crud import make_sms_template_crud_scenario
from frontend_test.targets import get_target

load_dotenv()

pytestmark = pytest.mark.skipif(
    not (os.environ.get("AGENT_46667_EMAIL") and os.environ.get("AGENT_46667_PASSWORD")),
    reason="AGENT_46667_EMAIL/AGENT_46667_PASSWORD not set in .env",
)


def test_sms_template_crud(tmp_path):
    account = get_agent_account(46667, label="sms_template_crud_agent")
    target = get_target("send_sms_native_twilio")
    scenario_set = ScenarioSet(
        account=account,
        scenarios={
            "sms_template_crud": make_sms_template_crud_scenario(target),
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
    for result in results:
        assert result.passed, f"{result.scenario_name} failed: {result.error} (screenshot: {result.screenshot_path})"
