"""Credential-free live check: confirms the staging login page's selectors that
login.py depends on still exist on the real page. Does not submit the form or
attempt authentication -- navigation and selector presence only.
"""

import pytest
from playwright.sync_api import sync_playwright

from frontend_test.runner import launch_browser
from frontend_test.login import AUTH_URL


def test_login_page_has_expected_selectors():
    with sync_playwright() as p:
        browser, _browser_fallback_reason = launch_browser(p)
        if _browser_fallback_reason:
            print(f"[browser-fallback] {_browser_fallback_reason}")
        page = browser.new_page()
        try:
            page.goto(AUTH_URL, timeout=20000)
            page.wait_for_selector("input[type='email']", timeout=15000)
            assert page.locator("input[type='email']").count() > 0
            assert page.locator("input[name='password']").count() > 0
            assert page.locator("button[type='submit']").count() > 0
        except Exception as e:
            pytest.fail(f"Login page selectors from login.py no longer match the live page: {e}")
        finally:
            browser.close()
