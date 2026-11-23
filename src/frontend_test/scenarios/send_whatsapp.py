"""WhatsApp send scenario -- drives the real Storefront UI.

Per 3.6a: frontend-logic-caused scenario, must be UI-triggered.

WhatsApp differs from plain SMS in one structural way: if the service window
is closed (no inbound from the contact in the last 24h -- see
whatsapp-template.md), free-text compose is locked and a template must be
selected first. There's an existing template built for exactly this purpose,
"staging_qualityhub_canary_check" -- found live in this session (2026-09-19),
believed (not independently confirmed via an ID lookup -- the UI only
exposes name/content search, not raw template IDs) to be what the
TEMPLATE_ID configured in .env refers to. Its body has a genuine editable
variable (a UUID-shaped example value) -- confirmed live that Send stays
disabled until that variable is explicitly opened and re-filled, even though
it arrives pre-filled with an example (matches whatsapp-template.md's
documented rule for templates with variable placeholders).

A known nuisance overlay ("X is now available" promo interstitials, and
separately a stray modal-backdrop) can appear unpredictably at several of
these steps -- confirmed live, not hypothetical -- dismissed defensively
before each risky click rather than once up front.
"""

import uuid
from typing import Callable, Optional

from playwright.sync_api import Page, expect

from ..runner import set_current_execution_id
from ..targets import CanaryTarget
from .dismissals import click_dismissing_modals, click_inside_open_modal
from .navigation import start_new_conversation_from_messages_tab, switch_whatsapp_line

TEMPLATE_NAME = "staging_qualityhub_canary_check"
TEMPLATE_VARIABLE_EXAMPLE_VALUE = "f1e2d3c4-b5a6-4978-8c0d-123456789abc"


def make_send_whatsapp_scenario(target: CanaryTarget, navigate: Optional[Callable[[Page, str], None]] = None):
    """Returns a Scenario (Callable[[Page], None]). Defaults to the "Start a
    conversation" keypad flow; pass `navigate` (e.g.
    navigation.open_existing_conversation_by_search or
    ...from_conversations_tab) to open an existing conversation instead."""
    navigate = navigate or start_new_conversation_from_messages_tab

    def scenario(page: Page) -> None:
        execution_id = str(uuid.uuid4())
        set_current_execution_id(execution_id)

        navigate(page, target.external_number)

        # Confirmed real bug (2026-09-20 per switch_whatsapp_line's own
        # docstring), never actually wired in until now: without this, the
        # scenario sends from whatever line the conversation defaults to
        # (usually "Main WhatsApp line") instead of target.line_id ("Nebula
        # dev number", 48366) -- the service-window branch below already
        # handles either window state, so switching first is safe.
        if target.line_id is not None:
            switch_whatsapp_line(page, target.line_id)

        select_template_button = page.get_by_text("Select a template", exact=False)

        # Service window may already be open from a prior run -- in that case
        # free-text is available directly and no template is needed at all.
        if select_template_button.count() > 0:
            select_template_button.first.wait_for(state="visible", timeout=8000)
            # Safe to use the modal-dismissing click here: no modal is open
            # yet, only possible nuisance promos, at this exact point.
            click_dismissing_modals(page, select_template_button.first)

            # From here through Apply, everything happens INSIDE the
            # template picker (and the variable-editing popover it opens),
            # which uses the SAME [data-test="modal-backdrop"] wrapper as
            # every nuisance promo modal -- confirmed live (2026-09-20).
            # dismiss_any_modal/click_dismissing_modals would destructively
            # close THIS legitimate modal instead of an unwanted one, since
            # it can't structurally tell them apart. Use
            # click_inside_open_modal (plain retry, no dismissal) for every
            # click in this section -- see its docstring for the full story
            # of how this was found.
            search_input = page.get_by_placeholder("Search by name or content...")
            search_input.wait_for(state="visible", timeout=10000)
            search_input.fill(TEMPLATE_NAME)

            template_card = page.get_by_text(TEMPLATE_NAME, exact=False)
            template_card.first.wait_for(state="visible", timeout=8000)
            click_inside_open_modal(page, template_card.first)

            # The modal takes a beat to close and the compose area to re-render
            # with the template body -- wait for the variable pill itself,
            # not just a fixed sleep, before trying to interact with it.
            variable_pill = page.get_by_text(TEMPLATE_VARIABLE_EXAMPLE_VALUE, exact=False)
            variable_pill.first.wait_for(state="visible", timeout=10000)

            # The template's variable arrives pre-filled with an example value,
            # but Send stays disabled until it's explicitly re-entered -- open
            # the pill, replace the example with a real per-run execution id
            # (same marker convention as the SMS scenario), and apply it.
            click_inside_open_modal(page, variable_pill.first)

            value_input = page.get_by_placeholder("Enter a value")
            value_input.wait_for(state="visible", timeout=8000)
            value_input.fill(execution_id)

            apply_button = page.get_by_role("button", name="Apply", exact=False)
            click_inside_open_modal(page, apply_button)
        else:
            # REAL BUG FOUND (2026-09-20), not flakiness: when the service
            # window is already open (skipping the template branch above --
            # the common case on this account, since its auto-reply loop
            # keeps the window open most of the time), this scenario never
            # filled the composer with anything before trying to click
            # Send. Of course Send stayed disabled -- there was no message
            # content and no attachment. Every run that hit this branch was
            # doomed to "fail" regardless of any modal or timing issue; the
            # extensive earlier flakiness investigation never caught this
            # because ad-hoc manual exploration scripts always typed text
            # by hand at this point, never hitting the gap.
            composer = page.get_by_placeholder("Write a message...")
            composer.wait_for(state="visible", timeout=10000)
            click_dismissing_modals(page, composer)
            composer.fill(execution_id)

        # This exact step is where a promo modal was confirmed live
        # (2026-09-20) to block Send from ever appearing enabled -- a bare
        # expect(...).to_be_enabled() here ran with NO modal dismissal at
        # all and simply timed out with the modal sitting on top the whole
        # time. click_dismissing_modals' own retry loop both waits for
        # enablement (via Playwright's click() actionability checks) AND
        # dismisses modals between attempts, so no separate expect() is
        # needed -- see its docstring.
        send_button = page.locator('[data-test="send-message-btn"]')
        click_dismissing_modals(page, send_button, timeout_ms=20000)

        bubble = page.get_by_text(execution_id, exact=False)
        expect(bubble.first).to_be_visible(timeout=10000)

    return scenario
