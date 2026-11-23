"""MMS-to-bad-destination-number error scenario -- a genuine carrier/
backend-level rejection, not a frontend validation error. The destination
number and the attachment are both valid (correct format/type/size); only
the destination itself should be rejected downstream by the carrier.

Starts a NEW conversation via the keypad (not an existing thread search)
since a genuinely bad number shouldn't already have a conversation
history. Uses assert_marker_not_sent -- see assertions.py's docstring for
why a delayed rejection needs an active wait, not an instant check.
"""

import os
import uuid

from playwright.sync_api import Page

from ..carrier_error_targets import CarrierErrorTarget
from ..runner import set_current_execution_id
from .assertions import assert_marker_not_sent
from .dismissals import click_dismissing_modals, dismiss_any_modal
from .navigation import start_new_conversation_from_messages_tab

TEST_ATTACHMENT_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "..", "tests", "fixtures", "test-attachment.png")


def make_send_mms_invalid_destination_error_scenario(target: CarrierErrorTarget):
    """Returns a Scenario (Callable[[Page], None]) asserting Storefront
    surfaces a carrier-level rejection (not-sent icon) for an MMS sent to
    target.bad_destination_number, rather than silently dropping it or
    reporting it as sent."""

    def scenario(page: Page) -> None:
        execution_id = str(uuid.uuid4())
        set_current_execution_id(execution_id)

        start_new_conversation_from_messages_tab(page, target.bad_destination_number)

        dismiss_any_modal(page)
        file_input = page.locator('[data-test="file-picker-input"]')
        file_input.set_input_files(os.path.normpath(TEST_ATTACHMENT_PATH))

        dismiss_any_modal(page)
        composer = page.get_by_placeholder("Write a message...")
        composer.wait_for(state="visible", timeout=10000)
        click_dismissing_modals(page, composer)
        composer.fill(execution_id)

        send_button = page.locator('[data-test="send-message-btn"]')
        click_dismissing_modals(page, send_button, timeout_ms=20000)

        assert_marker_not_sent(page, execution_id)

    return scenario
