"""Real end-to-end test: a WhatsApp contact who shared only a username
(no phone number) must be surfaced correctly in the conversation header
and outbound send to them must stay blocked.

Skipped (not failed) until a real fixture conversation ID is provided via
WHATSAPP_USERNAME_ONLY_CONVERSATION_ID in .env -- see .env.example and
whatsapp_username_only_contact.py's module docstring.
"""

import os

import pytest
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from frontend_test.credentials import get_agent_account
from frontend_test.runner import ScenarioSet, launch_browser, run_scenario_set
from frontend_test.scenarios.whatsapp_username_only_contact import (
    make_whatsapp_username_only_contact_scenario,
)

load_dotenv()

_conversation_id = os.environ.get("WHATSAPP_USERNAME_ONLY_CONVERSATION_ID")

pytestmark = pytest.mark.skipif(
    not _conversation_id,
    reason="WHATSAPP_USERNAME_ONLY_CONVERSATION_ID not set in .env -- "
    "provide a real username-only-contact conversation ID to enable this test.",
)


def test_whatsapp_username_only_contact_blocks_outbound_send(tmp_path):
    account = get_agent_account(289335, label="whatsapp_username_only_contact_agent")
    scenario_set = ScenarioSet(
        account=account,
        scenarios={
            "whatsapp_username_only_contact": make_whatsapp_username_only_contact_scenario(
                _conversation_id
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
