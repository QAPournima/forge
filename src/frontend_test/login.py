"""QualityHub Storefront staging login + first-run onboarding handling.

Ported verbatim (selectors and control flow unchanged) from
aiqa-messaging-test's plugins/messaging-qa-skills/skills/test-ticket-messaging/SKILL.md,
Step 4 ("If the app is Storefront"). That doc's own note applies here too: each
selector/step below encodes a previously-diagnosed bug. Do not "simplify" this
without re-diagnosing why the removed step existed.

Copied and owned here rather than imported — see README.md's "Design note."

One intentional adaptation from the source: login() takes email/password as
parameters instead of reading os.environ["STAGING_EMAIL"] directly, for
testability. Every selector, wait, and control-flow branch is otherwise
unchanged.
"""

import contextlib
import os
import time

AUTH_URL = "https://auth.example.com/login"
BASE_URL = "https://app.example.com"

_DESTINATION_SELECTOR = '[data-test="tag"]'
_DISMISS_LABELS = ["Next", "Continue", "Confirm", "Skip", "Later", "Got it", "Done", "Close"]


def create_context(browser, session_state_path: str | None = None, record_video_dir: str | None = None):
    """Grant microphone permission at context creation -- the app's mic-access prompt is
    native browser chrome, not page DOM, so it can't be clicked via page.locator(...)."""
    kwargs = {"permissions": ["microphone"]}
    if session_state_path and os.path.isfile(session_state_path):
        kwargs["storage_state"] = session_state_path
    if record_video_dir:
        kwargs["record_video_dir"] = record_video_dir
        kwargs["record_video_size"] = {"width": 1280, "height": 800}
    return browser.new_context(**kwargs)


def login(page, email: str, password: str) -> None:
    page.goto(AUTH_URL)
    page.wait_for_selector("input[type='email']", timeout=15000)
    page.fill("input[type='email']", email)
    page.fill("input[name='password']", password)
    page.click("button[type='submit']")
    page.wait_for_url("**/login/success**", timeout=20000)
    page.locator("button").filter(has_text="Open Storefront webapp").first.click()
    page.wait_for_url(f"{BASE_URL}/**", timeout=20000)
    time.sleep(2)


def _looks_logged_in(page) -> bool:
    """Used only for session-state restoration -- a restored session can have expired,
    so never trust the file blindly."""
    with contextlib.suppress(Exception):
        page.goto(BASE_URL, timeout=15000)
        page.wait_for_selector(_DESTINATION_SELECTOR, timeout=8000)
        return "auth.example.com" not in page.url
    return False


def login_or_restore(page, context, email: str, password: str, session_state_path: str | None = None) -> None:
    """Call instead of login() directly whenever a session_state_path is set (e.g. reusing
    a session across several scenarios in one run to keep total runtime down). Falls
    straight through to a normal login() when no valid saved session exists."""
    if session_state_path and os.path.isfile(session_state_path) and _looks_logged_in(page):
        return
    login(page, email, password)
    if session_state_path:
        context.storage_state(path=session_state_path)


def handle_all_onboarding(page, max_steps: int = 15, settle_seconds: float = 2.5) -> bool:
    for _ in range(max_steps):
        with contextlib.suppress(Exception):
            page.wait_for_selector(_DESTINATION_SELECTOR, timeout=1500)
            # Empirically found 2026-09-19 against a brand-new account: wait_for_selector
            # can resolve on a transient/racy match (e.g. mid-hydration) right after login,
            # before the app has actually settled -- it can then genuinely redirect to
            # onboarding a moment later. Re-check after a short settle instead of trusting
            # the first resolution alone, so a fresh account with the full onboarding
            # sequence isn't falsely reported as already done.
            time.sleep(0.5)
            if page.locator(_DESTINATION_SELECTOR).count() > 0:
                return True
        body = page.locator("body").inner_text()
        url = page.url
        if "Select your language" in body or ("Select categories" in body and "step=languages" in url):
            next_btn = page.locator("button").filter(has_text="Next")
            if next_btn.count() > 0 and not next_btn.first.is_disabled():
                next_btn.first.click()
                time.sleep(settle_seconds)
                continue
            intro = page.locator('[data-test="introduction-continue-button"]')
            if intro.count() > 0:
                if intro.first.is_disabled():
                    with contextlib.suppress(Exception):
                        page.locator("button").filter(has_text="English").first.click()
                        time.sleep(0.5)
                intro.first.click()
                time.sleep(settle_seconds)
                continue
        if "microphone" in body.lower():
            with contextlib.suppress(Exception):
                page.locator("button").filter(has_text="Continue").first.click()
            time.sleep(settle_seconds)
            continue
        if "emergency" in body.lower() or "located in the us" in body.lower():
            with contextlib.suppress(Exception):
                page.get_by_text("No, I am located elsewhere").click()
                page.locator("button").filter(has_text="Confirm").first.click()
            time.sleep(settle_seconds)
            continue
        clicked = False
        for label in _DISMISS_LABELS:
            btn = page.locator("button").filter(has_text=label)
            if btn.count() > 0:
                with contextlib.suppress(Exception):
                    btn.first.click()
                    clicked = True
                    time.sleep(settle_seconds)
                    break
        if not clicked:
            time.sleep(settle_seconds)
    return False


def dismiss_tutorial_modal(page) -> None:
    if not page.locator('[data-test="modal-backdrop"]').is_visible():
        return
    with contextlib.suppress(Exception):
        page.get_by_text("Go to QualityHub Storefront", exact=True).click()
        page.wait_for_selector('[data-test="modal-backdrop"]', state="hidden", timeout=5000)
        return
    with contextlib.suppress(Exception):
        page.locator('[data-test="modal-backdrop"] button[aria-label="Close"]').first.click()
        page.wait_for_selector('[data-test="modal-backdrop"]', state="hidden", timeout=5000)
