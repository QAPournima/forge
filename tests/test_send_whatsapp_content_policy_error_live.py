"""Real end-to-end error-case test: WhatsApp content that violates policy
(e.g. requesting confidential data like IBAN/credit card, or containing a
URL shortener) should be rejected.

Real evidence this condition exists, found live this session (not
guessed): an automatic reply seen in a real conversation read "this
template should be rejected as I'm asking confidential data like IBAN,
and Credit card... there is a shortener link like this" -- a QA note left
on a real template specifically testing this rejection path.

Skipped (not failed) until real known-bad content is provided via
CARRIER_ERROR_WHATSAPP_POLICY_VIOLATING_CONTENT in .env -- see
.env.example and carrier_error_targets.py's module docstring.
"""

import pytest
from playwright.sync_api import sync_playwright

from frontend_test.carrier_error_targets import get_carrier_error_target
from frontend_test.credentials import get_agent_account
from frontend_test.runner import ScenarioSet, launch_browser, run_scenario_set
from frontend_test.scenarios.send_whatsapp_content_policy_error import (
    make_send_whatsapp_content_policy_error_scenario,
)

_target = get_carrier_error_target("send_whatsapp_content_policy_error")

pytestmark = pytest.mark.skipif(
    _target is None,
    reason="send_whatsapp_content_policy_error has no known-bad content yet -- "
    "set CARRIER_ERROR_WHATSAPP_POLICY_VIOLATING_CONTENT in .env to enable this test.",
)


def test_send_whatsapp_policy_violating_content_is_rejected(tmp_path):
    target = get_carrier_error_target("send_whatsapp_content_policy_error")
    assert target is not None

    account = get_agent_account(target.agent_id, label="whatsapp_content_policy_error_agent")
    scenario_set = ScenarioSet(
        account=account,
        scenarios={
            "send_whatsapp_content_policy_error": make_send_whatsapp_content_policy_error_scenario(target)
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
