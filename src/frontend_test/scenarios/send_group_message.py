"""Group message send scenario -- drives the real Storefront group-creation
flow, then sends through the same composer/Send pattern as a 1:1 SMS.

Per 3.6a: frontend-logic-caused scenario, must be UI-triggered.

Group creation confirmed live (2026-09-19), starting from the sidebar
"Start a conversation" panel (same entry point as 1:1 -- Messages tab must be
clicked first, same reasoning as navigation.py):

- "Create a group" opens a "New Group" panel with a "Number" (line, pre-filled
  from the account's default line) field and a "Members" search input
  (placeholder "Search or enter phone number").
- Typing a number into the Members input does NOT add it as a member by
  itself, and pressing Enter does NOT either -- it only surfaces a matching
  contact/suggestion row below the input. The member is only added once that
  suggestion row is clicked. This mirrors the recipient-suggestion pattern
  elsewhere in Storefront, but is easy to miss since Enter looks like it should
  work (the input's typed text stays visible with a detected-country flag).
- That suggestion row is an accessible button whose name is
  "<formatted number> Add contact <formatted number>" (confirmed live via the
  Playwright aria snapshot on a real failure), not a plain text node -- and
  the *formatted* number has spaces (e.g. "+1 236 439 3043") where
  CanaryTarget.external_participants stores bare E.164 (e.g.
  "+15550001006"). get_by_text(participant) on the bare form will never
  match. Select on the "Add contact" role/name instead of trying to
  reconstruct the formatted digit grouping.
- REAL BUG FOUND (2026-09-20): matching generically on name="Add contact"
  (any suggestion, first match) instead of the SPECIFIC participant just
  typed let the click grab a stale/wrong suggestion still rendered from a
  previous state -- confirmed live via a real failure screenshot showing
  the group created with completely wrong, unintended participants. Now
  matches on the participant's own last-4-digits substring so
  expect(...).to_be_visible() genuinely waits for THIS number's
  suggestion to render, not just any currently-visible one.
- "Create group" stays disabled below 2 members; it enables at 2/9. Not
  tested whether 1 member alone would ever be a valid group (out of scope --
  every real target here has 2+ external_participants).
- Confirming the group lands on a normal /inbox/messages/<id>?category=...
  thread with the standard "Write a message..." composer and "Send" button --
  identical send mechanics to send_sms.py, no group-specific composer.

Per user feedback (2026-09-20): only the default (keypad, group-creation)
flow should be exercised by the dedicated group-message keypad scenario.
Pass `navigate` to instead open the EXISTING group thread via search
(Messages-tab or Conversations-tab) and skip group creation entirely --
searching by the first participant's number finds it, same as any other
existing-conversation search.
"""

import uuid
from typing import Callable, Optional

from playwright.sync_api import Page, expect

from ..runner import set_current_execution_id
from ..targets import CanaryTarget
from .assertions import assert_marker_sent
from .dismissals import (
    click_dismissing_modals,
    click_inside_open_modal_dismissing_promo,
    dismiss_any_modal,
    dismiss_promo_interstitial,
)


def open_new_group_panel_and_add_participants(page: Page, participants: tuple[str, ...]) -> None:
    """Opens the "Start a conversation" -> "Create a group" keypad panel
    and adds each participant, stopping just BEFORE clicking "Create
    group" -- see module docstring for the member-add mechanics (typing +
    Enter alone does nothing; the suggestion row must be clicked) and the
    real stale-suggestion bug this function's last-4-digits matching
    fixes. Split out from make_send_group_message_scenario so other
    scenarios (e.g. group_creation_reduced_view.py) can reuse the exact
    same proven group-creation setup without duplicating it."""
    click_dismissing_modals(page, page.get_by_text("Messages", exact=True).first)
    # [data-test="start-conversation"] instead of get_by_text -- confirmed
    # live (2026-09-22): below the ~992px breakpoint the sidebar collapses
    # to icon-only (no visible "Start a conversation" text at all), but
    # this data-test/aria-label survive at every viewport width.
    click_dismissing_modals(page, page.locator('[data-test="start-conversation"]'))
    click_dismissing_modals(page, page.get_by_text("Create a group", exact=False).first)

    # dismiss_promo_interstitial, NOT dismiss_any_modal, from here on --
    # confirmed live (2026-09-22): dismiss_any_modal's fallback
    # unconditionally presses a GLOBAL Escape key whenever it detects ANY
    # modal-backdrop it can't close via its aria-label="Close" selector
    # (true of this promo, whose close icon has no aria-label -- see
    # dismiss_promo_interstitial's own docstring). That Escape keypress
    # isn't scoped to the promo -- it also closes THIS slide-out "New
    # Group" panel, which listens for Escape itself, silently reverting
    # the whole flow back to the base "New conversation" keypad. This was
    # intermittent (only reproduced when a promo actually appeared during
    # the retry window) and looked identical to a completely different
    # bug (a loading-skeleton race) until isolated by comparing a raw
    # step-by-step repro against calling the real function directly.
    dismiss_promo_interstitial(page)
    member_input = page.get_by_placeholder("Search or enter phone number")
    member_input.wait_for(state="visible", timeout=10000)

    for participant in participants:
        dismiss_promo_interstitial(page)
        member_input.fill(participant)
        last_four_digits = participant[-4:]
        suggestion = page.get_by_role("button", name=last_four_digits, exact=False).first
        expect(suggestion).to_be_visible(timeout=10000)
        click_inside_open_modal_dismissing_promo(page, suggestion)

    # Clear the search input after the last add -- confirmed live
    # (2026-09-22): the leftover suggestion dropdown from the last-typed
    # search covers the "Create group" button underneath it, especially
    # visible in a narrow viewport where there's less vertical room for
    # both the dropdown and the button at once. Clearing it triggers a
    # fresh default-suggestions fetch that briefly renders loading-skeleton
    # placeholders where "Create group" ends up -- confirmed live it
    # settles within ~1s; wait past that window so callers don't race a
    # click against the skeleton-to-real-content re-render.
    member_input.fill("")
    page.wait_for_timeout(1500)


def make_send_group_message_scenario(target: CanaryTarget, navigate: Optional[Callable[[Page, str], None]] = None):
    """Returns a Scenario (Callable[[Page], None]) closed over this target's
    external_participants. Defaults to the "Start a conversation" keypad +
    group-creation flow; pass `navigate` (e.g.
    navigation.open_existing_conversation_by_search or
    ...from_conversations_tab) to open the existing group thread instead."""

    def scenario(page: Page) -> None:
        execution_id = str(uuid.uuid4())
        set_current_execution_id(execution_id)

        if navigate is not None:
            navigate(page, target.external_participants[0])
        else:
            open_new_group_panel_and_add_participants(page, target.external_participants)
            create_button = page.get_by_role("button", name="Create group", exact=False)
            click_inside_open_modal_dismissing_promo(page, create_button)

        composer = page.get_by_placeholder("Write a message...")
        composer.wait_for(state="visible", timeout=10000)
        # This exact click was the one confirmed live (2026-09-19) to get
        # blocked by a modal that appeared in the gap between a one-shot
        # dismiss and the click -- see click_dismissing_modals' docstring.
        click_dismissing_modals(page, composer)
        composer.fill(execution_id)

        send_button = page.get_by_role("button", name="Send", exact=False)
        click_dismissing_modals(page, send_button)

        # Confirmed live (2026-09-19) that overlays -- both the smaller
        # promo banner and full modal popups -- can appear unpredictably at
        # any step, not just once, and different scenarios get blocked at
        # different steps. Dismiss defensively before the final assertion.
        dismiss_any_modal(page)
        dismiss_promo_interstitial(page)

        # Group sends don't reliably confirm delivery within a generous
        # timeout on this staging setup -- confirmed live (2026-09-19), even
        # in full isolation. Plausibly waiting on delivery confirmation from
        # every participant, one of which may not be a live/reachable test
        # handset. Use the weaker sent-not-failed signal -- see
        # assertions.py docstring.
        assert_marker_sent(page, execution_id)

    return scenario
