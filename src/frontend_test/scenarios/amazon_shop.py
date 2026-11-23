"""A public shop visit. Nothing is paid for and no order is placed.

The same steps run in desktop Chrome and in Chrome on the plugged-in phone.
"""

import time

HOME = "https://www.amazon.com"
SEARCH_TERM = "headphones"


def _visible(locator, timeout: float = 20000):
    deadline = time.monotonic() + timeout / 1000
    while time.monotonic() < deadline:
        try:
            target = locator.first
            if target.count() and target.is_visible():
                return target
        except Exception:
            pass
        time.sleep(0.25)
    raise AssertionError("The expected part of the page was not visible")


def _text_is_not(locator, banned: str, timeout: float = 20000) -> str:
    deadline = time.monotonic() + timeout / 1000
    seen = None
    while time.monotonic() < deadline:
        try:
            if locator.count():
                seen = locator.inner_text().strip()
                if seen != banned:
                    return seen
        except Exception:
            pass
        time.sleep(0.25)
    raise AssertionError(f"The text stayed {seen!r}")


def open_store(page) -> None:
    page.goto(HOME, wait_until="domcontentloaded")
    dismiss_interstitial(page)


def dismiss_interstitial(page) -> None:
    for name in ("Continue shopping", "Accept cookies", "Accept"):
        button = page.get_by_role("button", name=name)
        if button.count():
            button.first.click()
            return


def explore_home(page) -> None:
    _visible(page.locator("#twotabsearchtextbox"))
    _visible(page.locator("#nav-logo-sprites, #nav-logo"))


def search_product(page, term: str = SEARCH_TERM) -> None:
    page.locator("#twotabsearchtextbox").fill(term)
    page.locator("#nav-search-submit-button").click()
    _visible(page.locator("[data-component-type='s-search-result']"))


def open_first_result(page) -> None:
    link = page.locator("[data-component-type='s-search-result'] a[href*='/dp/'] >> visible=true").first
    link.click()
    _visible(page.locator("#productTitle"))


def add_current_product_to_cart(page) -> None:
    page.locator("#add-to-cart-button").evaluate("el => el.click()")
    page.wait_for_load_state("domcontentloaded")
    _text_is_not(page.locator("#nav-cart-count"), "0")


def remove_from_cart(page) -> None:
    page.goto("https://www.amazon.com/gp/cart/view.html", wait_until="domcontentloaded", timeout=45000)
    page.locator("input[value='Delete']").first.evaluate("el => el.click()")
    _visible(page.get_by_text("was removed"))


def proceed_toward_payment_then_leave(page: Page) -> None:
    """Open checkout, then leave. Do not type a card or place an order."""
    page.goto("https://www.amazon.com/gp/cart/view.html", wait_until="domcontentloaded", timeout=45000)
    with page.expect_navigation(timeout=45000, wait_until="commit"):
        page.locator("input[name='proceedToRetailCheckout']").first.evaluate("el => el.form.submit()")
    assert "checkout" in page.url or "signin" in page.url
    assert "placeYourOrder" not in page.url
    page.goto(HOME, wait_until="commit", timeout=45000)
