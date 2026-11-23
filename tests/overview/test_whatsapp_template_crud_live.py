"""Real end-to-end WhatsApp template CRUD test -- creates, verifies, and
deletes a real template via the QualityHub Overview UI (not Storefront) on the
staging WhatsApp line (agent 289335). Skipped automatically when
credentials aren't available in .env.
"""

import os

import pytest
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from frontend_test.credentials import get_agent_account
from frontend_test.runner import ScenarioSet, launch_browser, run_scenario_set
from frontend_test.scenarios.overview.whatsapp_template_crud import (
    make_whatsapp_template_crud_scenario,
)
from frontend_test.targets import get_target

load_dotenv()

pytestmark = pytest.mark.skipif(
    not (os.environ.get("AGENT_289335_EMAIL") and os.environ.get("AGENT_289335_PASSWORD")),
    reason="AGENT_289335_EMAIL/AGENT_289335_PASSWORD not set in .env",
)


def test_whatsapp_template_crud(tmp_path):
    account = get_agent_account(289335, label="whatsapp_template_crud_agent")
    target = get_target("send_whatsapp")
    scenario_set = ScenarioSet(
        account=account,
        scenarios={
            "whatsapp_template_crud": make_whatsapp_template_crud_scenario(target),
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
