"""SMS send scenario -- drives the real Storefront UI (compose + click send).

Per the architecture doc's 3.6a: this is a frontend-logic-caused scenario
(proves the actual send button / composer code path works), so it must be
UI-triggered, not API-injected -- an API-injected message would never
exercise this code at all.

Selectors confirmed live against real staging in this session (2026-09-19),
following the documented flow in aiqa-messaging-test's outbound-message.md /
start-conversation.md, with the concrete selectors those docs left as TODOs
now filled in and verified against the real page.

Navigates via the Messages tab specifically (not the sidebar's global
"Start a conversation" shortcut) -- see navigation.py's docstring for why
that distinction matters.

Per user feedback (2026-09-19, extended 2026-09-20): only ONE scenario
should exercise the "Start a conversation" keypad flow for SMS/MMS
coverage -- every other SMS/MMS scenario (other carriers, error cases)
should instead open an existing conversation, either via the Messages
tab's search or the Conversations tab's search (a third, distinct
navigation category -- see navigation.py). Controlled here via an
optional `navigate` callable; send_sms_native_twilio is the one kept on
the keypad flow (wired in targets/test files, not this factory, by
simply not passing `navigate`).
"""

import uuid
from typing import Callable, Optional

from playwright.sync_api import Page

from ..runner import set_current_execution_id
from ..targets import CanaryTarget
from .assertions import assert_marker_delivered, assert_marker_sent
from .dismissals import click_dismissing_modals, dismiss_any_modal, dismiss_promo_interstitial
from .navigation import start_new_conversation_from_messages_tab


def make_send_sms_scenario(target: CanaryTarget, navigate: Optional[Callable[[Page, str], None]] = None):
    """Returns a Scenario (Callable[[Page], None]) closed over this target's
    external number -- matches runner.py's ScenarioSet.scenarios shape.

    `navigate` is a (page, external_number) -> None callable choosing how
    to reach the conversation -- defaults to the "Start a conversation"
    keypad flow. Pass navigation.open_existing_conversation_by_search or
    navigation.open_existing_conversation_from_conversations_tab for the
    other two categories."""
    navigate = navigate or start_new_conversation_from_messages_tab

    def scenario(page: Page) -> None:
        execution_id = str(uuid.uuid4())
        set_current_execution_id(execution_id)

        navigate(page, target.external_number)

        dismiss_any_modal(page)
        dismiss_promo_interstitial(page)
        composer = page.get_by_placeholder("Write a message...")
        composer.wait_for(state="visible", timeout=10000)
        click_dismissing_modals(page, composer)
        composer.fill(execution_id)

        send_button = page.get_by_role("button", name="Send", exact=False)
        click_dismissing_modals(page, send_button)

        # Confirmed live (2026-09-19) that overlays -- both the smaller
        # promo banner and full modal popups -- can appear unpredictably at
        # any step, not just once. Dismiss defensively before the final
        # assertion too.
        dismiss_any_modal(page)
        dismiss_promo_interstitial(page)

        # Confirms the UI's own send path worked and rendered the bubble --
        # not just that the marker text exists somewhere on the page.
        # Text-only presence is the weakest possible signal: MES-3535 itself
        # rendered a bubble with dropped content, so a check that stops at
        # "text is present" would not have caught that bug class.
        # Bandwidth doesn't reliably confirm delivery on staging (see
        # assertions.py docstring) -- only Twilio gets the stronger check.
        if target.carrier == "bandwidth":
            assert_marker_sent(page, execution_id)
        else:
            assert_marker_delivered(page, execution_id)

    return scenario
