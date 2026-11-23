"""MMS invalid-attachment-type error scenario -- a frontend validation error
case, not a happy-path send.

Per 3.6a: pure [UI] trigger, no backend/carrier involvement. Confirmed live
(2026-09-19): attaching a file whose extension isn't jpeg/jpg/png/gif/pdf
to an MMS composer surfaces a real, catchable error toast ("Only jpeg, jpg,
png, gif or pdf files are allowed for MMS.") and leaves Send disabled -- the
message is correctly blocked from ever being sent, not silently dropped or
malformed. This is the same class of "frontend logic can silently do the
wrong thing" bug this canary exists to catch (see MES-3535), just verifying
the *correct* rejection path this time instead of a successful send.

Uses tests/fixtures/invalid-attachment.txt (plain text, harmless content) --
the validation is extension-based, so any non-allowed extension reproduces
the same error; .txt was chosen over the .exe used during live exploration
so the committed fixture doesn't read as an actual executable.

Opens an EXISTING conversation via search rather than the "Start a
conversation" keypad -- per user feedback (2026-09-19), only a small,
dedicated set of scenarios should exercise that keypad flow; error cases
aren't among them.
"""

import os

from playwright.sync_api import Page, expect

from ..targets import CanaryTarget
from .dismissals import dismiss_any_modal
from .navigation import open_existing_conversation_by_search

INVALID_ATTACHMENT_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "tests", "fixtures", "invalid-attachment.txt"
)

EXPECTED_ERROR_TEXT = "Only jpeg, jpg, png, gif or pdf files are allowed for MMS."


def make_mms_invalid_attachment_error_scenario(target: CanaryTarget):
    """Returns a Scenario (Callable[[Page], None]) asserting Storefront
    correctly rejects an unsupported attachment type on this target's
    conversation, rather than sending anything."""

    def scenario(page: Page) -> None:
        open_existing_conversation_by_search(page, target.external_number)

        dismiss_any_modal(page)
        file_input = page.locator('[data-test="file-picker-input"]')
        file_input.set_input_files(os.path.normpath(INVALID_ATTACHMENT_PATH))

        error_toast = page.get_by_text(EXPECTED_ERROR_TEXT, exact=False)
        expect(error_toast.first).to_be_visible(timeout=10000)

        send_button = page.get_by_role("button", name="Send", exact=False)
        expect(send_button).to_be_disabled(timeout=5000)

    return scenario
