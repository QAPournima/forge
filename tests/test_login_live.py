"""Real end-to-end login test against staging. Skipped automatically when
credentials aren't available in .env, so this repo's test suite still runs
green for anyone without access to real staging creds.
"""

import os

import pytest
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from frontend_test.runner import launch_browser
from frontend_test import login as login_module

load_dotenv()

pytestmark = pytest.mark.skipif(
    not (os.environ.get("AGENT_46667_EMAIL") and os.environ.get("AGENT_46667_PASSWORD")),
    reason="AGENT_46667_EMAIL/AGENT_46667_PASSWORD not set in .env",
)


def test_real_login_and_onboarding_reaches_the_inbox():
    email = os.environ["AGENT_46667_EMAIL"]
    password = os.environ["AGENT_46667_PASSWORD"]

    with sync_playwright() as p:
        browser, _browser_fallback_reason = launch_browser(p)
        if _browser_fallback_reason:
            print(f"[browser-fallback] {_browser_fallback_reason}")
        context = login_module.create_context(browser)
        page = context.new_page()
        try:
            login_module.login(page, email, password)
            onboarding_ok = login_module.handle_all_onboarding(page)
            assert onboarding_ok, "Onboarding never cleared -- dumping page content for diagnosis"
            login_module.dismiss_tutorial_modal(page)
            assert page.locator('[data-test="tag"]').count() > 0, "Did not land on the inbox after login+onboarding"
        finally:
            context.close()
            browser.close()
