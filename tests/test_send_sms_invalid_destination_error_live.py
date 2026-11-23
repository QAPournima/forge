"""Real end-to-end error-case test: SMS to a genuinely invalid/unreachable
destination number should surface a carrier/backend-level rejection, not
a silent drop. This is a DIFFERENT failure mode than the frontend
validation errors already covered (oversized attachment, wrong file
type) -- those never touch a carrier at all; this one is meant to.

Skipped (not failed) until a real known-bad destination number is
provided via CARRIER_ERROR_SMS_BAD_DESTINATION_NUMBER in .env -- see
.env.example and carrier_error_targets.py's module docstring.
"""

import pytest
from playwright.sync_api import sync_playwright

from frontend_test.carrier_error_targets import get_carrier_error_target
from frontend_test.credentials import get_agent_account
from frontend_test.runner import ScenarioSet, launch_browser, run_scenario_set
from frontend_test.scenarios.send_sms_invalid_destination_error import (
    make_send_sms_invalid_destination_error_scenario,
)

_target = get_carrier_error_target("send_sms_invalid_destination_error")

pytestmark = pytest.mark.skipif(
    _target is None,
    reason="send_sms_invalid_destination_error has no known-bad destination number yet -- "
    "set CARRIER_ERROR_SMS_BAD_DESTINATION_NUMBER in .env to enable this test.",
)


def test_send_sms_to_invalid_destination_surfaces_carrier_error(tmp_path):
    target = get_carrier_error_target("send_sms_invalid_destination_error")
    assert target is not None

    account = get_agent_account(target.agent_id, label="sms_invalid_destination_error_agent")
    scenario_set = ScenarioSet(
        account=account,
        scenarios={
            "send_sms_invalid_destination_error": make_send_sms_invalid_destination_error_scenario(target)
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
