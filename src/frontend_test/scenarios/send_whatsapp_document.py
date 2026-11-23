"""WhatsApp document send scenario -- happy path, not an error case.

Per 3.6a: frontend-logic-caused scenario, must be UI-triggered.

Opens an EXISTING conversation via search rather than the "Start a
conversation" keypad -- send_whatsapp.py already covers that keypad flow
for WhatsApp; this scenario covers a materially different code path
(attaching + sending a document from an already-open thread).

Confirmed live (2026-09-20) with a real 0.19MB PDF
(tests/fixtures/whatsapp-valid-document.pdf, well under WhatsApp's
documented 16MB document limit): attaches cleanly showing "0.19 MB / 16 MB"
in the composer, Send enables once both the attachment and a caption are
present, and the marker text renders as the message content once sent.
"""

import os
import uuid

from playwright.sync_api import Page

from ..runner import set_current_execution_id
from ..targets import CanaryTarget
from .assertions import assert_marker_sent
from .dismissals import click_dismissing_modals, dismiss_any_modal
from .navigation import open_existing_conversation_by_search, switch_whatsapp_line

WHATSAPP_VALID_DOCUMENT_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "tests", "fixtures", "whatsapp-valid-document.pdf"
)


def make_send_whatsapp_document_scenario(target: CanaryTarget):
    """Returns a Scenario (Callable[[Page], None]) sending a real document
    attachment + caption in an existing WhatsApp conversation."""

    def scenario(page: Page) -> None:
        execution_id = str(uuid.uuid4())
        set_current_execution_id(execution_id)

        open_existing_conversation_by_search(page, target.external_number)

        # See send_whatsapp.py for why this is needed -- without it, this
        # scenario sends from whatever line the conversation defaults to
        # instead of the target's configured line.
        if target.line_id is not None:
            switch_whatsapp_line(page, target.line_id)

        dismiss_any_modal(page)
        file_input = page.locator('[data-test="file-picker-input"]')
        file_input.set_input_files(os.path.normpath(WHATSAPP_VALID_DOCUMENT_PATH))

        dismiss_any_modal(page)
        composer = page.get_by_placeholder("Write a message...")
        composer.wait_for(state="visible", timeout=10000)
        click_dismissing_modals(page, composer)
        composer.fill(execution_id)

        send_button = page.locator('[data-test="send-message-btn"]')
        click_dismissing_modals(page, send_button, timeout_ms=15000)

        # WhatsApp media delivery confirmation isn't reliably fast on this
        # staging setup (same finding as MMS -- see assertions.py) -- use
        # the weaker sent-not-failed signal.
        assert_marker_sent(page, execution_id)

    return scenario
