"""MMS send scenario -- drives the real Storefront UI (attach + click send).

Per 3.6a: frontend-logic-caused scenario, must be UI-triggered.

Attachment uses set_input_files directly on the hidden file input rather than
clicking through the OS file dialog (not controllable in headless Chromium) --
same approach documented in aiqa-messaging-test's outbound-message.md.
Selector confirmed live (2026-09-19): [data-test="file-picker-input"] --
there are two file inputs on the page, this is the one the visible paperclip
button actually feeds (the other, drag-and-drop-file-input, is for a
different, non-click drop-target interaction).
"""

import os
import uuid
from typing import Callable, Optional

from playwright.sync_api import Page

from ..runner import set_current_execution_id
from ..targets import CanaryTarget
from .assertions import assert_marker_sent
from .dismissals import click_dismissing_modals, dismiss_any_modal, dismiss_promo_interstitial
from .navigation import open_existing_conversation_by_search

TEST_ATTACHMENT_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "..", "tests", "fixtures", "test-attachment.png")


def make_send_mms_scenario(target: CanaryTarget, navigate: Optional[Callable[[Page, str], None]] = None):
    """Returns a Scenario (Callable[[Page], None]) closed over this target's
    external number. Defaults to opening an existing conversation via
    Messages-tab search rather than the "Start a conversation" keypad --
    per user feedback (2026-09-19), send_sms_native_twilio already covers
    that keypad flow for SMS/MMS. Pass `navigate` to use a different
    navigation category (e.g. the Conversations tab)."""
    navigate = navigate or open_existing_conversation_by_search

    def scenario(page: Page) -> None:
        execution_id = str(uuid.uuid4())
        set_current_execution_id(execution_id)

        navigate(page, target.external_number)

        dismiss_any_modal(page)
        file_input = page.locator('[data-test="file-picker-input"]')
        file_input.set_input_files(os.path.normpath(TEST_ATTACHMENT_PATH))

        dismiss_any_modal(page)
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

        # MMS doesn't reliably confirm delivery within a generous timeout on
        # this staging setup, on EITHER carrier -- confirmed live (2026-09-19)
        # even in full isolation (ruling out cross-test rate-limiting): the
        # delivered checkmark never appeared within 30s for Twilio MMS, same
        # as Bandwidth. Consistent with real-world MMS delivery receipts
        # generally lagging SMS due to media-hosting/retrieval overhead.
        # Use the weaker sent-not-failed signal for all MMS sends regardless
        # of carrier -- see assertions.py docstring.
        assert_marker_sent(page, execution_id)

    return scenario
