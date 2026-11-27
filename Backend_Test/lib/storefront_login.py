"""One-off Playwright login step -- the only place in this project that uses
a browser. Backend_Test is otherwise API-only by design (see the
design spec's Non-goals); this is a deliberate, contained exception because
QualityHub Storefront's staging login (auth.example.com) is a full
hosted OAuth login page with no scriptable non-browser path -- confirmed by
reading Frontend_Test's own login.py, which drives the same page
via a real browser for exactly this reason.

Selectors and flow are ported from that file. Everything AFTER login is
plain HTTP (see graphql_client.py) -- this function's only job is to log in
once and hand back the resulting Cognito id-token, which the Storefront app
itself stores as the "ac-auth.id-token" cookie after a successful login.
"""

AUTH_URL = "https://auth.example.com/login"
BASE_URL = "https://app.example.com"

ID_TOKEN_COOKIE_NAME = "ac-auth.id-token"


def launch_browser(p, headless=True):
    """Launch real Google Chrome; fall back to Playwright's bundled
    Chromium if Chrome fails to launch (not installed, broken install,
    etc.) rather than aborting the run. Returns (browser, fallback_reason)
    -- fallback_reason is None on the normal path. Ported from
    Frontend_Test/src/frontend_test/runner.py's own
    launch_browser() -- same Chrome-first policy, same fallback shape."""
    try:
        return p.chromium.launch(channel="chrome", headless=headless), None
    except Exception as e:  # noqa: BLE001 -- real Chrome missing/broken must not abort the run
        reason = f"Real Chrome failed to launch ({e}); fell back to bundled Chromium"
        return p.chromium.launch(headless=headless), reason


def get_id_token(email, password):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser, _fallback_reason = launch_browser(p)
        context = browser.new_context()
        page = context.new_page()

        page.goto(AUTH_URL)
        page.wait_for_selector("input[type='email']", timeout=15000)
        page.fill("input[type='email']", email)
        page.fill("input[name='password']", password)
        page.click("button[type='submit']")
        page.wait_for_url("**/login/success**", timeout=20000)
        page.locator("button").filter(has_text="Open Storefront webapp").first.click()
        page.wait_for_url(f"{BASE_URL}/**", timeout=20000)

        storage = context.storage_state()
        browser.close()

    id_token = next(
        (c["value"] for c in storage["cookies"] if c["name"] == ID_TOKEN_COOKIE_NAME),
        None,
    )
    if not id_token:
        raise RuntimeError(
            f"Login succeeded but no {ID_TOKEN_COOKIE_NAME!r} cookie was found."
        )
    return id_token
