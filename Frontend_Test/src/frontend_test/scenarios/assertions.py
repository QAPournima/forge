"""Shared send-outcome assertion, factored out after finding (2026-09-19)
that every scenario so far only asserted the marker text rendered in the
DOM -- never that it was actually delivered. That's the weakest possible
success signal: MES-3535 itself produced a rendered bubble with dropped
content, so a canary that only checks "text is present somewhere on the
page" would not have caught the bug class it exists to catch.

[data-test="message-content"] and [data-test="message-icon-delivered"]
are siblings two levels up in the message row (confirmed live via DOM
inspection) -- scoping the delivered-icon lookup to that specific row,
not the whole page, so it can't accidentally match a delivered icon on a
different message.

Delivery-confirmation timing is NOT uniform across scenario types on this
staging setup -- confirmed live (2026-09-19) via three separate findings,
each verified in full isolation (ruling out cross-test rate-limiting):

1. Carrier asymmetry: 1:1 Twilio SMS reaches [data-test="message-icon-delivered"]
   within a few seconds. 1:1 Bandwidth SMS/MMS does not -- tracked one every
   3s for a full 60s and it stayed on [data-test="message-spinner"] the
   entire time, never resolving to delivered OR failed.
2. MMS asymmetry: even on Twilio, MMS never reached delivered within a 30s
   timeout, unlike 1:1 SMS. Consistent with real-world MMS delivery receipts
   generally lagging SMS due to media-hosting/retrieval overhead.
3. Group-message asymmetry: even on Twilio, group sends never reached
   delivered within 30s. Plausibly waiting on delivery confirmation from
   every participant, one of which may not be a live/reachable test handset.

Team decision: assert the strong delivered-checkmark signal only for 1:1
SMS, the one case proven fast and reliable across both carriers. Every
other scenario type (MMS, group message, and Bandwidth 1:1 SMS) uses the
weaker sent-not-failed signal instead -- real but weaker, used because
staging apparently doesn't confirm delivery for these within any
reasonable test timeout, not because the stronger check isn't wanted.

CRITICAL BUG FOUND AND FIXED (2026-09-20): assert_marker_sent originally
checked [data-test="message-icon-failed"] with expect(...).to_have_count(0)
and NO wait beforehand. Two compounding bugs made this assertion
worthless from the day it was written:
1. The real failed-icon attribute is [data-test="message-icon-not-sent"],
   not "message-icon-failed" -- that selector never matched ANYTHING,
   ever, on this app.
2. Even with the right selector, to_have_count(0) polls to catch the
   count *becoming* 0 -- it does nothing to wait for a count that starts
   at 0 to become nonzero later. A channel-level rejection is DELAYED:
   confirmed live sending a real WhatsApp video QualityHub's own backend
   later rejected -- the message showed [data-test="message-icon-sent"]
   at 2s, then flipped to [data-test="message-icon-not-sent"] at 6s, with
   a "The channel did not accept the message content" reason on hover.
   The old assertion would have returned instantly at t=0, long before
   the real rejection ever appeared, and reported the scenario as PASSED.
   This was caught by accident (a real content-rejected fixture), not by
   the test suite -- exactly the failure mode this canary exists to catch,
   undetected in its own harness. assert_marker_sent now actively waits
   out a window before checking, so a delayed rejection has time to
   surface.
"""

from playwright.sync_api import Page, expect

# Real observed delay from send to a channel-level rejection surfacing
# was 6s; this leaves real margin on top of that.
NOT_SENT_DELAY_WAIT_MS = 20000


def assert_marker_delivered(page: Page, execution_id: str, timeout: int = 30000) -> None:
    message_content = page.locator('[data-test="message-content"]').filter(has_text=execution_id)
    expect(message_content.first).to_be_visible(timeout=timeout)

    message_row = message_content.first.locator("xpath=../..")
    delivered_icon = message_row.locator('[data-test="message-icon-delivered"]')
    expect(delivered_icon).to_be_visible(timeout=timeout)


def assert_marker_sent(page: Page, execution_id: str, timeout: int = 15000) -> None:
    """Weaker signal than assert_marker_delivered -- use only for carriers
    where staging doesn't reliably confirm delivery (see module docstring).
    Confirms the message rendered and did NOT land on the not-sent/rejected
    icon within a real waiting window; does NOT confirm the carrier
    actually delivered it."""
    message_content = page.locator('[data-test="message-content"]').filter(has_text=execution_id)
    expect(message_content.first).to_be_visible(timeout=timeout)

    message_row = message_content.first.locator("xpath=../..")
    not_sent_icon = message_row.locator('[data-test="message-icon-not-sent"]')

    # Actively wait out the window a delayed channel-level rejection could
    # appear in -- see module docstring. A bare count-check here would
    # trivially pass before the rejection has had time to appear.
    page.wait_for_timeout(NOT_SENT_DELAY_WAIT_MS)
    expect(not_sent_icon).to_have_count(0)


def assert_marker_not_sent(page: Page, execution_id: str, timeout: int = NOT_SENT_DELAY_WAIT_MS) -> None:
    """Inverse of assert_marker_sent -- for genuine carrier/backend-level
    error cases (bad destination number, policy-violating content) where
    the correct, expected outcome IS rejection. Confirmed live via
    send_whatsapp_content_rejected_error.py's video fixture: the message
    can render and briefly show [data-test="message-icon-sent"] before
    flipping to [data-test="message-icon-not-sent"] several seconds later
    -- so this actively waits for the not-sent icon to appear, rather than
    checking immediately, same reasoning as assert_marker_sent's own delay."""
    message_content = page.locator('[data-test="message-content"]').filter(has_text=execution_id)
    expect(message_content.first).to_be_visible(timeout=15000)

    message_row = message_content.first.locator("xpath=../..")
    not_sent_icon = message_row.locator('[data-test="message-icon-not-sent"]')
    expect(not_sent_icon).to_be_visible(timeout=timeout)
