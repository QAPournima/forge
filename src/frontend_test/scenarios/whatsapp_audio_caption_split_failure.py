"""MES-3535 regression: if the WhatsApp audio half of an audio+caption send
fails, the caption text must never be sent at all -- not sent, and not
rejected by WhatsApp/backend, silently withheld. See useSendMessage.tsx's
`if (audioSucceeded)` guard in hydra/aw-web.

Deliberate exception to this project's no-mocking philosophy (see
README.md's "Design note" and every other scenario module's docstring):
there is no reliable way to make WhatsApp's real backend genuinely reject
an audio send on demand, so the only way to exercise this specific
frontend-defensive branch end-to-end is to intercept the audio mutation's
own network response and force it to fail. Everything else stays real:
real staging login, real conversation, real audio file upload (only the
FINAL sendMessage response is faked). Confirmed live (2026-09-23) against
both this worktree's local dev server and real staging -- 1 mutation call
observed (the audio-only one, intercepted), 0 follow-up text sends, on
both. See MES-3535's Jira comment and the #eng-mes-aiqa-test thread linked
there for that evidence.
"""

import json
import os
import uuid

from playwright.sync_api import Page

from ..targets import CanaryTarget
from .dismissals import click_dismissing_modals, dismiss_any_modal
from .navigation import open_existing_conversation_by_search

WHATSAPP_VALID_AUDIO_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "tests", "fixtures", "whatsapp-valid-audio.mp3"
)


def make_whatsapp_audio_caption_split_failure_scenario(target: CanaryTarget):
    """Returns a Scenario (Callable[[Page], None]) that forces the audio
    half of a WhatsApp audio+caption send to fail, then asserts the
    caption text was never dispatched as a follow-up."""

    def scenario(page: Page) -> None:
        caption = f"MES-3535-audio-fail-repro-{uuid.uuid4()}"
        captured_sends: list[dict] = []

        def handle_route(route):
            # Everything below is wrapped in try/except and always falls
            # through to route.continue_() -- confirmed live (2026-09-23)
            # that an UNHANDLED exception in a route handler makes
            # Playwright hang that request forever instead of erroring
            # cleanly, which can stall unrelated app state (e.g. Send
            # never re-enabling) far away from whatever actually broke.
            # The original version matched on a raw substring of the POST
            # body ("sendMessage" in post_data), which crashed with an
            # uncaught AttributeError on the one shape it didn't
            # anticipate (a batched request, where the parsed body is a
            # JSON array, not a dict) -- exact operationName match plus
            # this try/except closes that off structurally, not just for
            # the one shape already found.
            try:
                request = route.request
                post_data = request.post_data or ""
                body = json.loads(post_data) if post_data else None
                if isinstance(body, dict) and body.get("operationName") == "sendMessage_Mutation":
                    input_ = (body.get("variables") or {}).get("input") or {}
                    media_keys = input_.get("mediaKeys") or []
                    text = input_.get("text", "")
                    captured_sends.append({"text": text, "mediaKeys": media_keys})
                    if media_keys and text == "":
                        # This is the audio-only half of the split send --
                        # force it to fail, exactly as if WhatsApp/the
                        # backend rejected it, without needing a real
                        # rejection to exist on demand.
                        route.fulfill(
                            status=200,
                            content_type="application/json",
                            body=json.dumps(
                                {
                                    "data": {
                                        "sendMessageV2": {
                                            "__typename": "GenericException",
                                            "message": "MES-3535 canary: forced audio-send failure",
                                        }
                                    }
                                }
                            ),
                        )
                        return
            except Exception:  # noqa: BLE001 -- must never hang a real request over a bug in this handler
                pass
            route.continue_()

        page.route("**/graphql*", handle_route)
        try:
            open_existing_conversation_by_search(page, target.external_number)
            dismiss_any_modal(page)

            file_input = page.locator('[data-test="file-picker-input"]')
            file_input.set_input_files(os.path.normpath(WHATSAPP_VALID_AUDIO_PATH))

            dismiss_any_modal(page)
            composer = page.get_by_placeholder("Write a message...")
            composer.wait_for(state="visible", timeout=10000)
            click_dismissing_modals(page, composer)
            composer.fill(caption)

            send_button = page.locator('[data-test="send-message-btn"]')
            # click_dismissing_modals' own retry loop (up to 15s) covers waiting
            # for the attachment upload to finish enabling Send -- same as
            # send_whatsapp_document.py, no separate upload-wait needed.
            click_dismissing_modals(page, send_button, timeout_ms=15000)

            page.wait_for_timeout(5000)  # let any (incorrect) follow-up text send fire before asserting it never did
        finally:
            # If navigation, upload, or send raises before we get here, the
            # interception must still come down -- confirmed live (2026-09-23)
            # that leaving it registered on a shared page/context lets it
            # keep capturing or forcibly rejecting later scenarios' sends in
            # the same set, poisoning results unrelated to this scenario.
            page.unroute("**/graphql*", handle_route)

        assert len(captured_sends) == 1, (
            f"expected exactly 1 sendMessage call (the intercepted audio-only one), got {len(captured_sends)}: "
            f"{captured_sends}"
        )
        audio_call = captured_sends[0]
        assert audio_call["mediaKeys"] and audio_call["text"] == "", (
            f"expected the one captured call to be the audio-only send, got {audio_call}"
        )

    return scenario
