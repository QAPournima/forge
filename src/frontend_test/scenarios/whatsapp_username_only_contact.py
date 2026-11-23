"""WhatsApp username-only-contact scenario -- a WhatsApp contact who
shared only a username (no phone number, a privacy setting on the
consumer's WhatsApp side) must be clearly surfaced as such, and outbound
send to them must stay blocked.

Confirmed live (2026-09-22) against a real pre-existing fixture
conversation (agent 289335, Main WhatsApp line, conversation id from
WHATSAPP_USERNAME_ONLY_CONVERSATION_ID):
- Conversation header shows "@username" next to the display name, with
  an info button [data-test="whatsapp-username-no-phone-info-trigger"]
  (aria-label "More information about WhatsApp username conversations").
  Its popover reads "This contact is using a WhatsApp username for
  privacy. Their phone number is not shared with QualityHub."
- The composer shows a validation warning,
  [data-test="conversation-validation-warning"]: "You can't message this
  contact because they only share a WhatsApp username. Ask them to share
  their phone number to continue."
- [data-test="send-message-btn"] is disabled.

Note: this contradicts the public support-article description of a later
"Phase 2" state (send allowed except Authentication templates) -- this
scenario asserts the CURRENTLY LIVE staging behavior (full outbound
block), confirmed live rather than assumed from documentation. If the
Phase 2 behavior ships to staging later, this scenario's assertions will
need to change to match -- it is deliberately checking today's real
state, not the eventual target state.

This is an inbound-only condition -- there is no UI flow to start a NEW
conversation with a username; it only exists on already-existing
conversations from a contact who messaged in this way. Navigates directly
to the fixture conversation's URL rather than via search, since it's a
fixed pre-existing conversation, not one this scenario creates itself.
"""

from playwright.sync_api import Page, expect

from ..login import BASE_URL


def make_whatsapp_username_only_contact_scenario(conversation_id: str):
    """Returns a Scenario (Callable[[Page], None]) asserting the
    username-only-contact UI state and outbound send block on the given
    pre-existing conversation."""

    def scenario(page: Page) -> None:
        page.goto(f"{BASE_URL}/inbox/messages/{conversation_id}?category=all")
        page.wait_for_timeout(1500)

        username_label = page.get_by_text("@username", exact=True)
        expect(username_label.first).to_be_visible(timeout=15000)

        info_trigger = page.locator('[data-test="whatsapp-username-no-phone-info-trigger"]')
        expect(info_trigger).to_be_visible(timeout=10000)
        info_trigger.click(timeout=5000)

        popover = page.get_by_role(
            "dialog", name="More information about WhatsApp username conversations"
        )
        expect(popover).to_be_visible(timeout=5000)
        expect(popover).to_contain_text("This contact is using a WhatsApp username for privacy.")

        warning = page.locator('[data-test="conversation-validation-warning"]')
        expect(warning).to_be_visible(timeout=10000)
        expect(warning).to_contain_text("they only share a WhatsApp username")

        send_button = page.locator('[data-test="send-message-btn"]')
        expect(send_button).to_be_disabled(timeout=5000)

    return scenario
