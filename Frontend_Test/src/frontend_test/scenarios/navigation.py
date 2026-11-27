"""Shared navigation helper for send scenarios.

Storefront's resulting thread URL depends on which tab you were on when you
started the conversation, not which button you clicked to start it --
confirmed live, 2026-09-19. Starting a conversation while on the
Conversations tab lands under /inbox/conversations/... (mixes in call
details); starting while on the Messages tab lands under /inbox/messages/...
(messaging-only). Every send scenario needs the latter.

The Messages tab's own "+ New conversation" button would be the obvious
choice, but it's inconsistent -- confirmed missing for one real test agent
(46667) while present for another (289335), for reasons not yet understood.
The sidebar's "Start a conversation" button is always present, and produces
the correct /inbox/messages/... URL as long as the Messages tab was clicked
first -- so that's the robust path: navigate to Messages, then use the
sidebar shortcut, not the tab-local one.

Per user feedback (2026-09-19): this "Start a conversation" keypad flow
should only be exercised by a small, dedicated set of scenarios (one each
for SMS/MMS, group message, and WhatsApp) that specifically verify the
new-conversation entry point itself. Every other send scenario should
instead open an EXISTING conversation via the Messages tab's search --
see open_existing_conversation_by_search below -- since that's how an
agent actually reaches a conversation day-to-day, and it's a materially
different code path (existing-thread composer vs. new-conversation
composer) worth covering independently.
"""

import contextlib
import re
import time

from playwright.sync_api import Locator, Page

from .dismissals import click_dismissing_modals, wait_visible_dismissing_modals


def _digits_only(text: str) -> str:
    return re.sub(r"\D", "", text or "")


def _wait_for_result_card_matching(page: Page, result_card: Locator, search_term: str, timeout_ms: int = 10000) -> None:
    """Waits for the first result row's OWN text to actually reflect
    search_term, not just for a [data-test="...-card"] element to be visible.

    Confirmed live (2026-09-23): pressing Enter doesn't clear the pre-search
    list first -- the same locator that will eventually show the filtered
    result can be satisfied instantly by whatever card was already first in
    the unfiltered list (see this module's docstring: "the list only
    actually filters after pressing Enter"), so a plain visibility wait can
    hand a later click to the wrong conversation entirely. Compares digits
    only since the row's visible text is the *formatted* number
    (e.g. "+1 236 439 3043") while search_term is typically bare E.164.
    """
    target_digits = _digits_only(search_term)
    deadline = time.monotonic() + timeout_ms / 1000
    last_seen: str | None = None
    while time.monotonic() < deadline:
        if result_card.count() > 0 and result_card.is_visible():
            with contextlib.suppress(Exception):
                last_seen = result_card.inner_text(timeout=1000)
            if last_seen is not None and target_digits and target_digits in _digits_only(last_seen):
                return
        page.wait_for_timeout(250)
    raise AssertionError(
        f"No result card matching {search_term!r} appeared within {timeout_ms}ms "
        f"(last row seen: {last_seen!r})"
    )


def start_new_conversation_from_messages_tab(page: Page, external_number: str) -> None:
    click_dismissing_modals(page, page.get_by_text("Messages", exact=True).first)

    # Sidebar shortcut, not the Messages tab's own "+ New conversation" button --
    # see module docstring for why.
    click_dismissing_modals(page, page.get_by_text("Start a conversation", exact=False).first)

    recipient_input = page.locator('input[placeholder="Teammate, contact or number"]')
    wait_visible_dismissing_modals(page, recipient_input, timeout_ms=10000)
    recipient_input.fill(external_number)

    message_button = page.get_by_role("button", name="Message", exact=False)
    # click_dismissing_modals' own retry loop already waits for the button
    # to become enabled (Playwright's click() performs that actionability
    # check internally) while ALSO dismissing modals between attempts -- a
    # separate bare expect(...).to_be_enabled() before it would run with no
    # modal dismissal at all and defeats the point. See its docstring.
    click_dismissing_modals(page, message_button)


def open_existing_conversation_by_search(page: Page, search_term: str) -> None:
    """Opens an already-existing conversation via the Messages tab's search,
    instead of starting a new one. Confirmed live (2026-09-19):

    - The search toggle is [data-test="search-conversation-toggle-button"]
      in the Messages panel header (not a plain text/placeholder match --
      there's no visible input until this is clicked).
    - The resulting input (placeholder "Search by number or contact") does
      NOT filter live as you type -- typing alone leaves the unfiltered
      list showing underneath with a "Press Enter to search" hint; the
      list only actually filters after pressing Enter.
    - Each result row is [data-test="message-conversation-card"] -- click
      on this data-test, not the row's visible text. The visible text is
      the *formatted* number (e.g. "+1 236 439 3043", with spaces), same
      formatting mismatch already hit in send_group_message.py's "Add
      contact" button -- search_term (typically the bare E.164 target
      number) won't match that formatted text via get_by_text.
    - Lands on the same /inbox/messages/<id> thread with the same
      composer/Send mechanics as a freshly-started conversation -- no
      different send code path once the thread is open.
    - The category filter chips (Unread/SMS/WhatsApp/AI messaging/All)
      PERSIST across sessions per account -- confirmed live (2026-09-19)
      that agent 289335's account had "SMS" left active from earlier
      testing, which silently excluded a real WhatsApp conversation from
      search results ("No results matching -- try removing a filter"),
      not because the conversation didn't exist. Click "All" defensively
      before searching so a leftover filter from a prior run/session never
      causes a false "conversation not found".

    See open_existing_conversation_from_conversations_tab for the
    Conversations-tab (sidebar) equivalent -- per user feedback
    (2026-09-20), a third navigation category alongside the keypad and
    this Messages-tab search.
    """
    click_dismissing_modals(page, page.get_by_text("Messages", exact=True).first)

    click_dismissing_modals(page, page.get_by_text("All", exact=True).first)

    # search-conversation-toggle-button is a TOGGLE, not idempotent -- confirmed
    # live (2026-09-21): when a prior scenario in the same session already left
    # the search input open, clicking it again CLOSES the input instead of
    # opening it, so only click if the input isn't already visible.
    search_toggle = page.locator('[data-test="search-conversation-toggle-button"]')
    search_input = page.get_by_placeholder("Search by number or contact")
    if not search_input.is_visible():
        click_dismissing_modals(page, search_toggle)

    wait_visible_dismissing_modals(page, search_input, timeout_ms=10000)
    search_input.fill(search_term)
    search_input.press("Enter")

    result_card = page.locator('[data-test="message-conversation-card"]').first
    _wait_for_result_card_matching(page, result_card, search_term, timeout_ms=10000)
    click_dismissing_modals(page, result_card)


def open_existing_conversation_from_conversations_tab(page: Page, search_term: str) -> None:
    """Same idea as open_existing_conversation_by_search, but from the
    sidebar's "Conversations" tab instead of "Messages" -- per user
    feedback (2026-09-20), a third distinct navigation category worth
    covering (Conversations mixes in call details, a different code path
    than the messaging-only Messages tab -- see module docstring).

    Confirmed live (2026-09-20): the search toggle/input mechanics are
    identical, but the result row's data-test is DIFFERENT --
    [data-test="conversation-card"], not "message-conversation-card".
    Lands on /inbox/conversations/<id> (not /inbox/messages/<id>) with the
    same composer/Send mechanics once the thread is open.
    """
    click_dismissing_modals(page, page.get_by_text("Conversations", exact=True).first)

    click_dismissing_modals(page, page.get_by_text("All", exact=True).first)

    # search-conversation-toggle-button is a TOGGLE, not idempotent -- confirmed
    # live (2026-09-21): when a prior scenario in the same session already left
    # the search input open, clicking it again CLOSES the input instead of
    # opening it, so only click if the input isn't already visible.
    search_toggle = page.locator('[data-test="search-conversation-toggle-button"]')
    search_input = page.get_by_placeholder("Search by number or contact")
    if not search_input.is_visible():
        click_dismissing_modals(page, search_toggle)

    wait_visible_dismissing_modals(page, search_input, timeout_ms=10000)
    search_input.fill(search_term)
    search_input.press("Enter")

    result_card = page.locator('[data-test="conversation-card"]').first
    _wait_for_result_card_matching(page, result_card, search_term, timeout_ms=10000)
    click_dismissing_modals(page, result_card)


def switch_whatsapp_line(page: Page, line_id: int) -> None:
    """Switches the currently-open conversation's sending line to the one
    matching line_id (CanaryTarget.line_id) via the composer's line-picker
    dropdown.

    Real fix, not a longer-wait workaround (2026-09-20): this was
    previously found "flaky" and deliberately deferred, so every WhatsApp
    scenario has been sending from whatever line happened to be default
    (usually "Main WhatsApp line") instead of the target's actual intended
    line ("Nebula dev number", line_id 48366). The real cause wasn't
    timing -- it was locator ambiguity: get_by_text("Nebula dev number")
    matches BOTH the dropdown's own item AND an unrelated conversation-list
    row showing the same text underneath the dropdown, so the click could
    land on the wrong one. Each dropdown item's real, unambiguous selector
    is [data-test="line-picker-item-<line_id>"].

    Note: after switching, the composer's own line selector updates
    correctly, but the separate "Currently using <line>" status text
    beneath the composer does NOT update to match -- confirmed live, a
    real (if minor) Storefront UI staleness, not a bug in this function.
    Don't assert against that status text as proof of which line is
    active; the composer's own selector is the reliable source of truth.

    Switching to the correct line can change the conversation's actual
    service-window state (confirmed live: "Nebula dev number" was locked,
    requiring the template flow, while "Main WhatsApp line" was not) --
    scenarios calling this should be prepared to go through template
    selection, not assume free-text compose.
    """
    chevron = page.locator('[data-test="line-picker-chevron"]').first
    click_dismissing_modals(page, chevron)

    line_item = page.locator(f'[data-test="line-picker-item-{line_id}"]')
    click_dismissing_modals(page, line_item)
    page.wait_for_timeout(1500)
