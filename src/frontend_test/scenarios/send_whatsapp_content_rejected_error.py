"""WhatsApp channel-level content-rejection error scenario -- a DIFFERENT
failure mode than the oversized/wrong-type frontend validation errors:
this one passes frontend validation (correct extension, correct size) and
appears to send successfully, then gets rejected by the channel itself
*after* the fact.

Found by accident (2026-09-20), not by design: a video fixture originally
built as a "valid video happy path" fixture (tests/fixtures/
whatsapp-content-rejected-video.mp4, renamed from whatsapp-valid-video.mp4
once the real behavior was discovered) actually gets rejected by WhatsApp
with "The channel did not accept the message content" -- almost certainly
a codec/encoding incompatibility (WhatsApp requires specific H.264/audio
profiles; a technically-valid MP4 container doesn't guarantee a
WhatsApp-compatible encode).

This is exactly the failure class this canary exists to catch: the
message renders and briefly shows [data-test="message-icon-sent"] before
flipping to [data-test="message-icon-not-sent"] ~6s later (confirmed
live, tracked one every 2s). A canary that only checks "did the bubble
render" -- or even the ORIGINAL, buggy assert_marker_sent (see
assertions.py's docstring for the full story of how that bug was found
via this exact fixture) -- would report this as a pass.

Opens an EXISTING conversation via search -- error cases aren't among the
dedicated keypad-flow scenarios (see navigation.py).
"""

import os
import uuid

from playwright.sync_api import Page, expect

from ..runner import set_current_execution_id
from ..targets import CanaryTarget
from .dismissals import click_dismissing_modals, dismiss_any_modal
from .navigation import open_existing_conversation_by_search

CONTENT_REJECTED_VIDEO_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "tests", "fixtures", "whatsapp-content-rejected-video.mp4"
)

# Real observed delay from send to the not-sent icon appearing was 6s;
# this leaves real margin on top of that.
NOT_SENT_WAIT_MS = 20000


def make_send_whatsapp_content_rejected_error_scenario(target: CanaryTarget):
    """Returns a Scenario asserting Storefront correctly surfaces a
    channel-level rejection (not-sent icon) for a video WhatsApp accepts
    at the frontend but rejects downstream."""

    def scenario(page: Page) -> None:
        execution_id = str(uuid.uuid4())
        set_current_execution_id(execution_id)

        open_existing_conversation_by_search(page, target.external_number)

        dismiss_any_modal(page)
        file_input = page.locator('[data-test="file-picker-input"]')
        file_input.set_input_files(os.path.normpath(CONTENT_REJECTED_VIDEO_PATH))

        dismiss_any_modal(page)
        composer = page.get_by_placeholder("Write a message...")
        composer.wait_for(state="visible", timeout=15000)
        click_dismissing_modals(page, composer)
        composer.fill(execution_id)

        send_button = page.locator('[data-test="send-message-btn"]')
        click_dismissing_modals(page, send_button, timeout_ms=20000)

        message_content = page.locator('[data-test="message-content"]').filter(has_text=execution_id)
        expect(message_content.first).to_be_visible(timeout=15000)

        message_row = message_content.first.locator("xpath=../..")
        not_sent_icon = message_row.locator('[data-test="message-icon-not-sent"]')
        expect(not_sent_icon).to_be_visible(timeout=NOT_SENT_WAIT_MS)

    return scenario
