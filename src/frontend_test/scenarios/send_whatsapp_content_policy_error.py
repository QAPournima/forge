"""WhatsApp policy-violating-content error scenario -- a genuine
carrier/backend-level rejection, not a frontend validation error. The
destination is an EXISTING, valid WhatsApp conversation; only the
message TEXT itself (target.policy_violating_content) should be rejected
-- e.g. content asking for confidential data like an IBAN/credit card
number, or containing a URL-shortener link (real evidence this condition
exists: an auto-reply seen live this session on a template built
specifically to test this).

Opens the existing conversation via search (not the keypad) -- same
reasoning as every other error-case scenario in this project: error
cases aren't among the dedicated keypad-flow scenarios. Uses
assert_marker_not_sent -- see assertions.py's docstring for why a
delayed rejection needs an active wait, not an instant check; confirmed
live via send_whatsapp_content_rejected_error.py's video-fixture case
that a WhatsApp channel-level rejection can take several seconds to
surface after the message briefly shows as sent.
"""

from playwright.sync_api import Page

from ..carrier_error_targets import CarrierErrorTarget
from .assertions import assert_marker_not_sent
from .dismissals import click_dismissing_modals, dismiss_any_modal
from .navigation import open_existing_conversation_by_search


def make_send_whatsapp_content_policy_error_scenario(target: CarrierErrorTarget):
    """Returns a Scenario (Callable[[Page], None]) asserting Storefront
    surfaces a carrier-level rejection (not-sent icon) for a WhatsApp
    message whose CONTENT (not destination) violates policy."""

    def scenario(page: Page) -> None:
        open_existing_conversation_by_search(page, target.external_number)

        dismiss_any_modal(page)
        composer = page.get_by_placeholder("Write a message...")
        composer.wait_for(state="visible", timeout=10000)
        click_dismissing_modals(page, composer)
        composer.fill(target.policy_violating_content)

        send_button = page.locator('[data-test="send-message-btn"]')
        click_dismissing_modals(page, send_button, timeout_ms=20000)

        assert_marker_not_sent(page, target.policy_violating_content)

    return scenario
