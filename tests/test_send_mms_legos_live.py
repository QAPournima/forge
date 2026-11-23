"""Real end-to-end MMS send test for the Legos carrier target -- reuses the
same generic send_mms scenario as Twilio/Bandwidth.

Skipped (not failed) until real Legos target data is provisioned in
targets.py -- see test_send_sms_legos_live.py for the full rationale.
"""

import os

import pytest
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from frontend_test.credentials import get_agent_account
from frontend_test.runner import ScenarioSet, launch_browser, run_scenario_set
from frontend_test.scenarios.send_mms import make_send_mms_scenario
from frontend_test.targets import get_target

load_dotenv()

_target = get_target("send_mms_legos")

pytestmark = pytest.mark.skipif(
    _target is None,
    reason="send_mms_legos has no target data in targets.py yet -- Legos not provisioned. "
    "Add real company/line/agent data to targets.py to enable this test.",
)


def test_send_mms_legos_messages_tab(tmp_path):
    target = get_target("send_mms_legos")
    assert target is not None  # pytestmark already skips this case; guards a stale re-run

    account = get_agent_account(target.agent_id, label="mms_legos_agent")
    scenario_set = ScenarioSet(
        account=account,
        scenarios={"send_mms_legos_messages_tab": make_send_mms_scenario(target)},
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
