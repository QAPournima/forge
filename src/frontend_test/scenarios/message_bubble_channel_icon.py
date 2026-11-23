"""Message-bubble channel icon regression scenario -- pure UI check, no
message sent. Verifies the small channel icon+label under each message
bubble (e.g. an SMS/MMS/WhatsApp icon with its channel name as text)
renders correctly for BOTH inbound and outbound bubbles in an existing
conversation.

Confirmed live (2026-09-21):
- Every message bubble ([data-test="bubble"]) has its own small icon+
  label row directly under the message content/attachment -- an <svg>
  immediately followed by a plain text label reading exactly "SMS",
  "MMS", or "WhatsApp" (no dedicated "channel" data-test attribute
  exists for it -- confirmed by reading the actual bubble HTML). SMS and
  MMS bubbles are otherwise structurally identical; only the label text
  differs, keyed by whether the message carried an attachment.
- Direction (inbound vs outbound) is NOT encoded in any "direction"
  data-test -- it must be inferred from the AVATAR that's a SIBLING of
  the bubble within the same
  [data-test="engagement-container engagement-container-message"]
  wrapper: [data-test="avatar-text"] (a colored circle with initials,
  e.g. the sending agent's) = outbound -- confirmed live: right-aligned,
  paired with a delivery/read status icon. [data-test="avatar-icon"] (a
  generic person silhouette, wrapped in a clickable button) = inbound --
  confirmed live: left-aligned, no delivery status icon. Verified
  visually via screenshot for both an SMS/MMS conversation and a
  WhatsApp conversation before relying on this, since it's an inferred
  signal, not a documented one.
"""

from playwright.sync_api import Page, expect

from .dismissals import dismiss_any_modal

_ENGAGEMENT_CONTAINER_XPATH = 'xpath=ancestor::*[@data-test="engagement-container engagement-container-message"]'


def _bubble_direction(bubble) -> str | None:
    container = bubble.locator(_ENGAGEMENT_CONTAINER_XPATH).first
    if container.locator('[data-test="avatar-text"]').count() > 0:
        return "outbound"
    if container.locator('[data-test="avatar-icon"]').count() > 0:
        return "inbound"
    return None


def make_message_bubble_channel_icon_scenario(navigate, search_term: str, expected_label: str):
    """Returns a Scenario asserting the given channel's icon+label
    ("SMS"/"MMS"/"WhatsApp") appears, with a real icon next to it, on at
    least one INBOUND and one OUTBOUND bubble in the conversation reached
    via navigate(page, search_term). Does not send anything -- relies on
    the conversation already having message history in both directions."""

    def scenario(page: Page) -> None:
        navigate(page, search_term)
        dismiss_any_modal(page)

        bubbles = page.locator('[data-test="bubble"]')
        # The conversation panel shows a loading placeholder before the
        # message list renders -- confirmed live (2026-09-21): a fixed
        # short sleep here caught it still loading. Poll instead.
        expect(bubbles.first).to_be_visible(timeout=15000)
        assert bubbles.count() > 0, f'No message bubbles found for "{search_term}" -- nothing to check'

        seen_directions = {"inbound": False, "outbound": False}
        for i in range(bubbles.count()):
            if all(seen_directions.values()):
                break
            bubble = bubbles.nth(i)
            direction = _bubble_direction(bubble)
            if direction is None or seen_directions[direction]:
                continue

            label_candidates = bubble.get_by_text(expected_label, exact=True)
            if label_candidates.count() == 0:
                continue  # e.g. an SMS-labeled bubble while scanning for the MMS label -- not this channel

            # get_by_text also matches the label's own wrapper div, since the
            # icon <svg> next to it contributes no text -- the wrapper's full
            # text is ALSO exactly the label. Picking that ambiguous match
            # (e.g. via .first) grabs the wrapper, which has no preceding
            # sibling of its own, making the icon check below always fail
            # even though the icon renders correctly one level deeper.
            # Filter to the actual leaf label element (no child elements).
            leaf_labels = label_candidates.filter(has_not=page.locator("*"))
            assert leaf_labels.count() > 0, (
                f'{direction} bubble #{i}: found "{expected_label}" text but no leaf label element for it'
            )
            label_match = leaf_labels.first

            # xpath "preceding-sibling::*[1]//svg" chained off a Locator does
            # NOT reliably find a real sibling+descendant svg here -- confirmed
            # live (2026-09-21): manual DOM traversal (previousElementSibling +
            # querySelector) finds the icon every time the xpath locator
            # reports zero matches. Use evaluate() instead, which matches what
            # a human inspecting the DOM actually sees.
            has_icon = label_match.evaluate(
                "el => !!(el.previousElementSibling && el.previousElementSibling.querySelector('svg'))"
            )
            assert has_icon, (
                f'{direction} bubble #{i} shows the "{expected_label}" label but no icon next to it'
            )
            seen_directions[direction] = True

        assert seen_directions["inbound"], (
            f'No inbound bubble with the "{expected_label}" channel icon+label found for "{search_term}"'
        )
        assert seen_directions["outbound"], (
            f'No outbound bubble with the "{expected_label}" channel icon+label found for "{search_term}"'
        )

    return scenario
