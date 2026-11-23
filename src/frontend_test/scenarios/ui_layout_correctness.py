"""General UI layout-correctness scenario -- pure geometry check, no
message sent, no interaction beyond navigation. Covers task #3's own
listed concerns: category chip row not overflowing its container, and
message bubble content/media not overflowing the bubble's own bounds.

Confirmed live (2026-09-22):
- The category chip row ([data-test="tag"], same wrapper used by
  messages_tab_filters_ui.py) has NO intentional horizontal scroll at any
  ancestor level in its current healthy state -- every level from the
  chip's own parent up through 4 ancestors has overflow-x: visible with
  scrollWidth == clientWidth. So a self-overflow check two levels up from
  the chip is a real regression signal, not a false positive against
  by-design scrolling (unlike, say, the infinite-scroll conversation list,
  which SHOULD scroll and is out of scope here).
- Bubble content containment is checked against [data-test="message-content"]
  specifically (the text/attachment area), not the whole bubble -- the
  bubble itself can legitimately be taller than its content (padding,
  the channel icon+label row below it); what must never happen is content
  visually escaping past the bubble's own left/right/top/bottom edges.
"""

from playwright.sync_api import Page, expect

from .dismissals import dismiss_any_modal
from .layout_checks import assert_contained_within, assert_no_self_overflow

# Cap on bubbles checked per run -- a long conversation history shouldn't
# make this scenario slow; the first N are representative of layout health.
_MAX_BUBBLES_CHECKED = 10


def make_ui_layout_correctness_scenario(navigate, search_term: str):
    """Returns a Scenario asserting the category chip row does not overflow
    its container, and that no message bubble's content escapes its own
    bounds, in the conversation reached via navigate(page, search_term)."""

    def scenario(page: Page) -> None:
        navigate(page, search_term)
        dismiss_any_modal(page)

        chips = page.locator('[data-test="tag"]')
        # Confirmed live (2026-09-22, see module docstring): the row has NO
        # by-design empty state -- at least the "All" chip is always present
        # in a healthy conversation view. Waiting for one and failing clearly
        # if none ever appears (instead of silently skipping the overflow
        # check) turns "the whole row disappeared" into the same kind of
        # regression signal as an overflowing row, not a quiet pass.
        expect(chips.first).to_be_visible(timeout=10000)
        chip_row_container = chips.first.locator("xpath=../..")
        assert_no_self_overflow(chip_row_container, "Category chip row container")

        bubbles = page.locator('[data-test="bubble"]')
        expect(bubbles.first).to_be_visible(timeout=15000)
        assert bubbles.count() > 0, f'No message bubbles found for "{search_term}" -- nothing to check'

        checked = min(bubbles.count(), _MAX_BUBBLES_CHECKED)
        for i in range(checked):
            bubble = bubbles.nth(i)
            content = bubble.locator('[data-test="message-content"]')
            if content.count() > 0:
                assert_contained_within(content.first, bubble, f"bubble #{i} message-content")

    return scenario
