"""Real end-to-end WhatsApp send test, wired through the actual production
code path. Skipped automatically when credentials aren't available in .env.

KNOWN ISSUE (2026-09-19): currently fails intermittently in this fully
automated form, even though every individual step (template selection,
opening the variable pill, entering a real value, Apply enabling Send) has
been directly observed to work when driven step-by-step via ad-hoc scripts
with pauses between steps. Several genuine, evidence-based hypotheses were
tried and ruled out (a "Set up QualityHub Storefront" banner on fresh sessions;
a missing settle-wait in runner.py, which was a real gap and is now fixed
regardless) without resolving it. Left failing and visible here rather than
marked xfail -- an xfail would hide a real, unresolved problem behind a
green-looking suite, which is exactly the false-confidence this project
exists to avoid. Do not "fix" this by adding more blind waits/retries
without first getting a real trace/video read on the actual failing run.
"""

import os

import pytest
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from frontend_test.credentials import get_agent_account
from frontend_test.runner import ScenarioSet, launch_browser, run_scenario_set
from frontend_test.scenarios.send_whatsapp import make_send_whatsapp_scenario
from frontend_test.targets import get_target

load_dotenv()

pytestmark = pytest.mark.skipif(
    not (os.environ.get("AGENT_289335_EMAIL") and os.environ.get("AGENT_289335_PASSWORD")),
    reason="AGENT_289335_EMAIL/AGENT_289335_PASSWORD not set in .env",
)


def test_send_whatsapp_end_to_end(tmp_path):
    target = get_target("send_whatsapp")
    assert target is not None, "send_whatsapp should be a real target -- check targets.py"

    account = get_agent_account(target.agent_id, label="whatsapp_bandwidth_agent")
    scenario_set = ScenarioSet(
        account=account,
        scenarios={"send_whatsapp_keypad": make_send_whatsapp_scenario(target)},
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
