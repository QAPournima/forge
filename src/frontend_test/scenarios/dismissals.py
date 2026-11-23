"""Dismissal helpers for nuisance overlays that appear unpredictably across
Storefront, independent of which flow you're in.

dismiss_any_modal: the generic, structural defense. Text-matching specific
promos (the old approach here) is fragile -- QualityHub ships new announcement
modals regularly (on both staging AND prod), and each one needs its own
exact-text pattern to catch. Confirmed live (2026-09-19) via a real failure
video: a promo modal we'd never text-matched before ("Outbound Campaigns is
now available", a full-screen centered card, not the smaller banner style
dismiss_promo_interstitial was built for) blocked a real scenario's click --
proving text-matching known promos isn't enough, since the next unknown one
breaks it again the same way.

Instead, dismiss_any_modal detects ANY open modal structurally, via the
same [data-test="modal-backdrop"] wrapper every QualityHub modal uses
(confirmed shared across the tutorial modal, the promo interstitial, AND
this new campaigns modal -- it's the app's one generic modal container, not
per-feature markup), and closes it via, in order: (1) the modal's own
aria-label="Close" button (same proven selector as login.py's
dismiss_tutorial_modal), (2) the Escape key as a generic fallback for any
modal that doesn't expose that exact button. Neither step depends on
knowing what the modal says.

Update (2026-10-15): the campaigns promo no longer closes this way -- its
close button is [data-test="modal-close-icon"] with no aria-label, and
Escape leaves it open. retry_dismissing_modals therefore also calls
dismiss_promo_interstitial, which targets that button by the promo's
"is now available" title.

Call this before every risky click across every scenario, not just at
scenario boundaries -- confirmed live that different scenarios can be
blocked by different modals at different steps, not just once at start.
"""

import contextlib
import time
from typing import Callable

from playwright.sync_api import Locator, Page, expect

_MODAL_BACKDROP = '[data-test="modal-backdrop"]'


def dismiss_any_modal(page: Page) -> None:
    backdrop = page.locator(_MODAL_BACKDROP)
    if backdrop.count() == 0 or not backdrop.first.is_visible():
        return

    with contextlib.suppress(Exception):
        page.locator(f'{_MODAL_BACKDROP} button[aria-label="Close"]').first.click(timeout=2000)
        page.wait_for_selector(_MODAL_BACKDROP, state="hidden", timeout=3000)
        return

    with contextlib.suppress(Exception):
        page.keyboard.press("Escape")
        page.wait_for_selector(_MODAL_BACKDROP, state="hidden", timeout=3000)


def retry_dismissing_modals(page: Page, attempt: Callable[[], None], timeout_ms: int = 30000) -> None:
    """Repeatedly calls `attempt` (expected to raise on failure -- e.g. a
    `locator.click(timeout=...)` or `expect(...).to_be_X(timeout=...)` with
    a short per-attempt timeout), dismissing any modal between attempts,
    until `attempt` succeeds or the overall timeout elapses.

    A single dismiss-then-attempt isn't enough on its own -- confirmed live
    (2026-09-19) that a modal appeared in the gap between a one-shot
    dismiss_any_modal() call and a click, then persisted through the
    ENTIRE 30s of Playwright's own click-retry loop. Confirmed again
    (2026-09-20) on a DIFFERENT kind of wait: a bare
    `expect(send_button).to_be_enabled(...)` with no modal-dismissal at
    all timed out while a promo modal sat on top of the composer the whole
    time -- this is genuinely expected Storefront behavior (popups can
    appear during any wait, not just before/during a click), not a bug in
    whatever the scenario is testing, so every blocking wait needs this
    same treatment, not just clicks.
    """
    deadline = time.monotonic() + timeout_ms / 1000
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        # The "... is now available" promo's close button has no aria-label and
        # Escape doesn't close it, so dismiss_any_modal alone misses it --
        # confirmed live (2026-10-15) blocking the WhatsApp template Send click.
        dismiss_promo_interstitial(page)
        dismiss_any_modal(page)
        try:
            attempt()
            return
        except Exception as e:  # noqa: BLE001 -- retry on any failure, re-raise the last one if we time out
            last_error = e
    if last_error is not None:
        raise last_error
    raise TimeoutError(f"retry_dismissing_modals: exceeded {timeout_ms}ms")


def click_dismissing_modals(page: Page, locator: Locator, timeout_ms: int = 30000) -> None:
    """Clicks a locator, retrying while dismissing any modal that appears
    mid-attempt -- see retry_dismissing_modals."""
    retry_dismissing_modals(page, lambda: locator.click(timeout=2000), timeout_ms)


def wait_enabled_dismissing_modals(page: Page, locator: Locator, timeout_ms: int = 30000) -> None:
    """Waits for a locator to become enabled, retrying while dismissing any
    modal that appears mid-wait -- see retry_dismissing_modals. Use this
    instead of a bare `expect(locator).to_be_enabled(...)` for any Send/
    submit button whose enablement depends on async state (template
    variables, attachments uploading, etc.) since that wait can span long
    enough for a promo modal to appear and never get dismissed."""
    retry_dismissing_modals(page, lambda: expect(locator).to_be_enabled(timeout=2000), timeout_ms)


def wait_visible_dismissing_modals(page: Page, locator: Locator, timeout_ms: int = 30000) -> None:
    """Waits for a locator to become visible, retrying while dismissing any
    modal that appears mid-wait -- see retry_dismissing_modals. Use this
    instead of a bare `locator.wait_for(state="visible", ...)` or
    `expect(locator).to_be_visible(...)` for anything that can be blocked by
    a modal appearing mid-wait (search inputs, result cards, etc.) -- same
    class of bug as wait_enabled_dismissing_modals, just for visibility
    instead of enablement. Confirmed live (2026-09-21): a promo modal
    resurfacing between two back-to-back scenarios in the same session
    blocked open_existing_conversation_by_search's search input from ever
    reporting visible within a bare 10s wait."""
    retry_dismissing_modals(page, lambda: expect(locator).to_be_visible(timeout=2000), timeout_ms)


def click_inside_open_modal(page: Page, locator: Locator, timeout_ms: int = 10000) -> None:
    """Clicks a locator that lives INSIDE a modal the current scenario step
    deliberately opened itself -- e.g. WhatsApp's template picker.

    Do NOT use click_dismissing_modals/dismiss_any_modal here. Confirmed
    live (2026-09-20): WhatsApp's "Select a template" picker uses the
    exact same [data-test="modal-backdrop"] wrapper as every nuisance
    promo modal -- dismiss_any_modal cannot structurally tell the
    difference. Calling it while the picker is open closed the picker
    itself (via its own legitimate aria-label="Close" button) right
    before the intended click, which then failed because its target had
    just been removed from the DOM. This bug was latent in the committed
    template-selection code for a long time without being caught, because
    the branch that opens the picker is only reached when the WhatsApp
    service window is closed -- which is rare on this account (its
    auto-reply loop keeps the window open most of the time) -- so the
    interaction had almost never actually been exercised by a real test
    run. A plain retry with a generous per-attempt timeout (no dismissal
    at all) is the correct, safe behavior for anything targeting content
    inside a modal the scenario itself is using."""
    locator.click(timeout=timeout_ms)


def dismiss_promo_interstitial(page: Page) -> None:
    """Closes the "<Something> is now available" promo (e.g. "Outbound
    Campaigns is now available").

    Confirmed live (2026-09-22) via a direct DOM dump: this promo is NOT
    inside [data-test="modal-backdrop"] at all (an earlier version of this
    function assumed it was, based on a misread of one ambiguous manual
    test -- checking `bd.contains(titleNode)` against every real backdrop
    on the page came back -1, no match, for both). It has its own
    structure instead: [data-test="modal-title"] (matched by its "is now
    available" text) sits inside a [data-test="modal-header"] ancestor,
    which contains exactly one button, [data-test="modal-close-icon"] --
    a stable, unambiguous selector, unlike the earlier "click whichever
    button has empty inner_text" heuristic, which (when it incorrectly
    scoped to an unrelated ancestor) could click the WRONG icon-only
    button (e.g. a search box's own clear-"X") and leave the real promo
    open while corrupting other UI state -- confirmed live: this exact
    mistake silently cleared a template-picker search box mid-scenario.
    """
    title = page.locator('[data-test="modal-title"]').filter(has_text="is now available")
    if title.count() == 0:
        return
    header = title.first.locator('xpath=ancestor::*[@data-test="modal-header"][1]')
    if header.count() == 0:
        return
    close_icon = header.locator('[data-test="modal-close-icon"]')
    if close_icon.count() == 0:
        return
    with contextlib.suppress(Exception):
        close_icon.first.click(timeout=2000)
        page.wait_for_timeout(500)


def hover_then_click_inside_open_modal_dismissing_promo(
    page: Page, hover_locator: Locator, click_locator: Locator, timeout_ms: int = 20000
) -> None:
    """Like click_inside_open_modal_dismissing_promo, but re-does the HOVER
    on every retry attempt too, not just the click -- confirmed live
    (2026-09-22): a hover-revealed action button (e.g. a template card's
    edit/delete icon, only rendered via CSS :hover) can have its hover
    state broken by the promo appearing mid-attempt and covering the
    hovered card, since the browser's real mouse position ends up over
    the promo's overlay instead. Retrying only the click (not the hover)
    left the action button permanently hidden for the rest of the attempt
    window, timing out every single retry even after the promo was
    dismissed. Each attempt here re-hovers fresh immediately before
    clicking, so a promo that appeared and was dismissed between attempts
    doesn't leave a stale, now-invisible target behind."""
    deadline = time.monotonic() + timeout_ms / 1000
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        dismiss_promo_interstitial(page)
        try:
            hover_locator.hover(timeout=2000)
            click_locator.click(timeout=2000)
            return
        except Exception as e:  # noqa: BLE001 -- retry on any failure, re-raise the last one
            last_error = e
    if last_error is not None:
        raise last_error
    raise TimeoutError(f"hover_then_click_inside_open_modal_dismissing_promo: exceeded {timeout_ms}ms")


def wait_visible_dismissing_promo(
    page: Page, locator: Locator, timeout_ms: int = 20000
) -> None:
    """Waits for a locator to become visible, defensively closing the "is
    now available" promo interstitial if it stacks on TOP of the
    scenario's own modal mid-wait -- see click_inside_open_modal_dismissing_promo.
    Confirmed live (2026-09-29, sms_template_crud): the promo appearing in
    the gap between clicking a card's delete icon and the confirmation
    dialog's confirm button becoming visible left a bare
    `locator.wait_for(state="visible")` timing out, since that wait had no
    modal-dismissal retry at all -- every OTHER blocking wait in that
    scenario already goes through some dismissing_modals/dismissing_promo
    helper. Deliberately does NOT call dismiss_any_modal (that would close
    the scenario's own confirmation dialog too, since it shares the same
    [data-test="modal-backdrop"] wrapper as the promo -- see
    click_inside_open_modal's docstring)."""
    deadline = time.monotonic() + timeout_ms / 1000
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        dismiss_promo_interstitial(page)
        try:
            expect(locator).to_be_visible(timeout=2000)
            return
        except Exception as e:  # noqa: BLE001 -- retry on any failure, re-raise the last one
            last_error = e
    if last_error is not None:
        raise last_error
    raise TimeoutError(f"wait_visible_dismissing_promo: exceeded {timeout_ms}ms")


def click_inside_open_modal_dismissing_promo(
    page: Page, locator: Locator, timeout_ms: int = 15000
) -> None:
    """click_inside_open_modal, but also defensively closes the "is now
    available" promo interstitial if it stacks on TOP of the scenario's own
    modal mid-attempt -- confirmed live (2026-09-22) this promo can appear
    nested even above a scenario's own confirmation dialog, several layers
    deep, intercepting the intended click. Deliberately does NOT call
    dismiss_any_modal (that closes the scenario's own modal too -- see
    click_inside_open_modal's docstring); dismiss_promo_interstitial only
    ever acts on backdrops whose own content is this specific promo."""
    deadline = time.monotonic() + timeout_ms / 1000
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        dismiss_promo_interstitial(page)
        try:
            locator.click(timeout=2000)
            return
        except Exception as e:  # noqa: BLE001 -- retry on any failure, re-raise the last one
            last_error = e
    if last_error is not None:
        raise last_error
    raise TimeoutError(f"click_inside_open_modal_dismissing_promo: exceeded {timeout_ms}ms")


def fill_inside_open_modal_dismissing_promo(
    page: Page, locator: Locator, value: str, timeout_ms: int = 15000
) -> None:
    """fill(), but retries the WHOLE fill on any failure while defensively
    closing the "is now available" promo interstitial between attempts --
    confirmed live (2026-09-22) in a full-suite run (not reproduced in
    isolated runs, only under the extra timing pressure of the suite): the
    promo reappearing right after opening the SMS template edit form
    detached the textarea from the DOM mid-fill, and Playwright's own
    internal fill-retry kept hitting the same re-detaching element for the
    full 30s timeout without ever settling. A single dismiss_promo_interstitial
    call up front isn't enough for the same reason retry_dismissing_modals
    exists at all -- the promo can reappear in the gap between the dismiss
    and the fill, not just before it. Deliberately does NOT call
    dismiss_any_modal -- see click_inside_open_modal's docstring."""
    deadline = time.monotonic() + timeout_ms / 1000
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        dismiss_promo_interstitial(page)
        try:
            locator.fill(value, timeout=3000)
            return
        except Exception as e:  # noqa: BLE001 -- retry on any failure, re-raise the last one
            last_error = e
    if last_error is not None:
        raise last_error
    raise TimeoutError(f"fill_inside_open_modal_dismissing_promo: exceeded {timeout_ms}ms")


def dismiss_setup_storefront_banner(page: Page) -> None:
    """"Set up QualityHub Storefront" walkthrough banner -- observed live
    (2026-09-19) on a fully fresh session/first Messages-tab visit, not seen
    on a session that had already been through onboarding once before. Only
    reproduced with a brand-new session_state (e.g. a fresh pytest tmp_path),
    which is exactly the gap between ad-hoc exploration (reusing a warm
    session) and the real automated test (fresh each run) that made this
    easy to miss initially.
    """
    banner = page.get_by_text("Set up QualityHub Storefront", exact=False)
    if banner.count() == 0:
        return
    with contextlib.suppress(Exception):
        banner.first.locator("xpath=../..").locator("button").first.click(timeout=3000)
    page.wait_for_timeout(500)
