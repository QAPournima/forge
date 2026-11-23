"""Messages-tab filter/category UI regression scenario -- pure UI behavior,
no message sent. Per user feedback (2026-09-20): as a user, click through
each category chip, scroll the list, and confirm nothing is frozen/broken.

Confirmed live (2026-09-20):
- Category chips (Unread/SMS/WhatsApp/AI messaging/All) all share the
  SAME [data-test="tag"] wrapper -- filter by text, not a per-category
  data-test.
- Chip presence is per-account: agent 46667 (Twilio-only) never shows a
  "WhatsApp" chip at all; agent 289335 (has a WhatsApp line) shows all
  five. This scenario reads whichever chips are actually present rather
  than assuming a fixed set.
- The list uses infinite scroll: scrolling the last-loaded
  [data-test="message-conversation-card"] into view loads more. How many
  MORE it loads depends on how much real data currently exists in the
  account (this fluctuates as canary/manual testing accumulates
  conversations over time) -- this scenario checks scrolling doesn't
  freeze/error and the final last card is genuinely clickable, not a
  fixed "must reach exactly 20-30" count.
- "Sort by Newest/Oldest" is opened via [data-test="sorting-dropdown-trigger"]
  -- NOT a loose get_by_text("Sort by") match. Confirmed live (2026-09-20):
  a plain text-match click lands on a child span/text node inside the
  button rather than the button itself, and silently does nothing (no
  dropdown opens, no error raised) -- the option's own text
  ("Newest"/"Oldest") simply never appears afterward. The trigger's own
  visible label changes to include the active option (e.g. "Sort by
  Oldest"), so re-locate it by data-test each time, not by its
  (changing) text.
- Clicking the Newest/Oldest OPTION itself must use click_inside_open_modal,
  not click_dismissing_modals -- same self-sabotage bug as the WhatsApp
  template picker (see dismissals.py's click_inside_open_modal docstring).
  Confirmed live (2026-09-20): a stray promo card (an "Outbound campaign
  setup" illustration, no [data-test="modal-backdrop"] at all) intercepted
  a click mid-attempt; click_dismissing_modals' retry pressed Escape to try
  to clear it, which ALSO closed this scenario's own just-opened sort
  dropdown, so the option's text vanished and every further retry failed
  for the full 30s timeout. The trigger click itself (opening the dropdown)
  is fine on click_dismissing_modals -- it's only clicks on content INSIDE
  the already-open dropdown that must avoid it.

Per user feedback after watching a passing run's video (2026-09-20): the
first version clicked through every chip back-to-back with only a fixed
short sleep in between, without actually confirming each category's own
list had rendered before moving on -- and only scrolled/clicked the last
card once, on "All", not per category. Fixed: _wait_for_list_settled polls
(rather than a single fixed sleep) until real cards or a recognizable
empty state appear for the CURRENT chip, and the scroll + last-card-click
check now runs once per present category, not just "All", since a
regression (frozen scroll, unclickable last card) could be specific to one
category's own list rendering.
"""

import time

from playwright.sync_api import Page, expect

from .dismissals import click_dismissing_modals, click_inside_open_modal, dismiss_any_modal

CATEGORY_CHIP_LABELS = ["Unread", "SMS", "WhatsApp", "AI messaging", "All"]


def _select_sort_option(page: Page, sort_trigger, option_text: str, attempts: int = 3) -> None:
    """Opens the sort dropdown and clicks option_text, reopening and
    retrying the whole cycle on failure rather than retrying the click in
    place. Confirmed live (2026-09-20): a live conversation list can
    re-render the dropdown mid-click (a real message arriving, reordering
    the list this dropdown sits above), detaching the option element from
    the DOM -- reopening fresh is more reliable than hoping the same
    element handle becomes actionable again."""
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            click_dismissing_modals(page, sort_trigger)
            option = page.get_by_text(option_text, exact=True)
            expect(option.first).to_be_visible(timeout=5000)
            click_inside_open_modal(page, option.first, timeout_ms=8000)
            page.wait_for_timeout(800)
            expect(sort_trigger).to_contain_text(option_text, timeout=5000)
            return
        except Exception as e:  # noqa: BLE001 -- retry on any failure, re-raise the last one
            last_error = e
            page.wait_for_timeout(500)
    raise last_error


def _wait_for_list_settled(page: Page, label: str, timeout_s: float = 8.0) -> bool:
    """Polls until the current category's list has genuinely rendered --
    either real cards or a recognizable empty state -- instead of a single
    fixed sleep followed by one instantaneous check. Returns True if real
    cards are present, False if it settled on an empty state instead."""
    cards = page.locator('[data-test="message-conversation-card"]')
    empty_state = page.get_by_text("No results", exact=False)
    empty_state_alt = page.get_by_text("No conversation", exact=False)

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if cards.count() > 0:
            return True
        if empty_state.count() > 0 or empty_state_alt.count() > 0:
            return False
        page.wait_for_timeout(300)

    raise AssertionError(f'Category "{label}" rendered neither conversation cards nor a recognizable empty state')


def make_messages_tab_filters_scenario():
    """Returns a Scenario (Callable[[Page], None]) exercising every
    present category chip -- waiting for its own list to settle, then
    scrolling and clicking its own last card -- plus the sort dropdown,
    asserting the UI never freezes or breaks."""

    def scenario(page: Page) -> None:
        click_dismissing_modals(page, page.get_by_text("Messages", exact=True).first)

        present_chips = [
            label
            for label in CATEGORY_CHIP_LABELS
            if page.locator('[data-test="tag"]').filter(has_text=label).count() > 0
        ]
        assert present_chips, "No category chips found at all -- Messages tab UI may be broken"

        for label in present_chips:
            chip = page.locator('[data-test="tag"]').filter(has_text=label).first
            click_dismissing_modals(page, chip)
            dismiss_any_modal(page)
            has_cards = _wait_for_list_settled(page, label)
            if not has_cards:
                continue  # empty category for this account -- nothing to scroll/click

            cards = page.locator('[data-test="message-conversation-card"]')
            initial_count = cards.count()
            for _ in range(15):
                cards.last.scroll_into_view_if_needed()
                page.wait_for_timeout(500)
            final_count = cards.count()
            assert final_count >= initial_count, (
                f'Category "{label}": scrolling reduced the visible card count -- list may have broken'
            )

            # The last loaded card must be genuinely clickable (proves the
            # scroll/list isn't frozen or covering itself with a stale overlay).
            click_dismissing_modals(page, cards.last)
            page.wait_for_timeout(1000)
            assert "/inbox/messages/" in page.url, (
                f'Category "{label}": clicking the last loaded card did not open a conversation'
            )

            # Back to the Messages tab's own list before the next category.
            click_dismissing_modals(page, page.get_by_text("Messages", exact=True).first)
            _wait_for_list_settled(page, "Messages (post-navigation)")

        # Land back on "All" for the sort-dropdown check below.
        click_dismissing_modals(page, page.locator('[data-test="tag"]').filter(has_text="All").first)
        _wait_for_list_settled(page, "All")

        # Sort by Newest/Oldest -- both options must be selectable without error.
        sort_trigger = page.locator('[data-test="sorting-dropdown-trigger"]')
        _select_sort_option(page, sort_trigger, "Oldest")
        _select_sort_option(page, sort_trigger, "Newest")

    return scenario
