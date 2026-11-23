"""MES-5235 regression: group creation in a reduced (narrow) viewport.

Before the fix, creating a group while the viewport was already narrower
than the 992px lg breakpoint left the agent stuck on "No conversation
selected" -- the new group's thread never opened, requiring a resize (e.g.
maximizing the window) to reveal it. The fix lives in the new
NewConversationPanel (gated behind the enable_aw_new_keypad feature flag,
already on for real accounts per live confirmation 2026-09-22 -- this
scenario still explicitly ensures it via feature_flags.set_feature_flag
defensively), not the legacy CallStartV2 modal.

Two scenarios:
- make_group_creation_reduced_view_scenario: viewport is ALREADY narrow
  before group creation starts -- the straightforward case the bug
  report described.
- make_group_creation_breakpoint_staleness_scenario: covers the specific
  edge case QualityHub-Greptile flagged on MR !6451 -- the viewport is
  resized from wide to narrow WHILE group creation is in flight (right
  after clicking "Create group", before the new thread has opened). The
  original bug read the viewport breakpoint from a stale closure captured
  when the flow started; the fix reads it live via a ref. Resizing
  mid-flight is the only way to actually exercise that distinction --
  resizing before OR after the flow can't tell a stale read from a live
  one, since both would see the same viewport value at every check.

Reference: hydra MR !6451, branch fix/MES-5235/group-creation-reduced-view.
Unit-level coverage (mocked matchMedia) already exists in
apps/aw-web/components/shared/call/new-conversation-panel/__tests__/NewConversationPanel.test.tsx
-- this is the same behavior exercised against the real running app, per
the three-layer test coverage convention.
"""

import uuid

from playwright.sync_api import Page, expect

from ..feature_flags import close_settings, disable_feature_flag_override_panel, enable_feature_flag_panel, set_feature_flag
from ..targets import CanaryTarget
from .dismissals import click_inside_open_modal_dismissing_promo, dismiss_any_modal
from .send_group_message import open_new_group_panel_and_add_participants

_NARROW_VIEWPORT = {"width": 700, "height": 800}
_WIDE_VIEWPORT = {"width": 1280, "height": 800}


def _assert_group_thread_opened_in_place(page: Page) -> None:
    """Asserts the new group's thread opened WITHOUT needing a resize --
    the composer must be visible and "No conversation selected" must NOT
    be showing, all while the viewport stays exactly as the caller left
    it (no set_viewport_size call here)."""
    composer = page.get_by_placeholder("Write a message...")
    expect(composer).to_be_visible(timeout=15000)
    expect(page.get_by_text("No conversation selected", exact=False)).to_have_count(0)


def make_group_creation_reduced_view_scenario(target: CanaryTarget):
    """Returns a Scenario (Callable[[Page], None]). Viewport is already
    narrow before group creation starts."""

    def scenario(page: Page) -> None:
        enable_feature_flag_panel(page)
        set_feature_flag(page, "enable_aw_new_keypad", True)
        disable_feature_flag_override_panel(page)
        close_settings(page)
        dismiss_any_modal(page)

        page.set_viewport_size(_NARROW_VIEWPORT)

        open_new_group_panel_and_add_participants(page, target.external_participants)
        create_button = page.get_by_role("button", name="Create group", exact=False)
        # Confirmed live (2026-09-22): at a narrow viewport with the default
        # suggestions list rendered below the members chips, "Create group"
        # sits below the fold -- a plain 5s click auto-scrolls and succeeds,
        # but click_inside_open_modal_dismissing_promo's 2s-per-attempt
        # budget isn't enough to also do that scroll every retry. Scroll it
        # into view explicitly first so each retry's click is fast.
        create_button.scroll_into_view_if_needed(timeout=5000)
        click_inside_open_modal_dismissing_promo(page, create_button)

        _assert_group_thread_opened_in_place(page)

    return scenario


def make_group_creation_breakpoint_staleness_scenario(target: CanaryTarget):
    """Returns a Scenario (Callable[[Page], None]). Starts WIDE, resizes to
    narrow immediately after clicking "Create group" (while creation is
    still in flight), and asserts the thread still opens correctly in the
    narrow viewport -- exercising the live-ref-vs-stale-closure fix from
    MR !6451, flagged by QualityHub-Greptile."""

    def scenario(page: Page) -> None:
        enable_feature_flag_panel(page)
        set_feature_flag(page, "enable_aw_new_keypad", True)
        disable_feature_flag_override_panel(page)
        close_settings(page)
        dismiss_any_modal(page)

        page.set_viewport_size(_WIDE_VIEWPORT)

        open_new_group_panel_and_add_participants(page, target.external_participants)
        create_button = page.get_by_role("button", name="Create group", exact=False)
        # Confirmed live (2026-09-22): at a narrow viewport with the default
        # suggestions list rendered below the members chips, "Create group"
        # sits below the fold -- a plain 5s click auto-scrolls and succeeds,
        # but click_inside_open_modal_dismissing_promo's 2s-per-attempt
        # budget isn't enough to also do that scroll every retry. Scroll it
        # into view explicitly first so each retry's click is fast.
        create_button.scroll_into_view_if_needed(timeout=5000)
        click_inside_open_modal_dismissing_promo(page, create_button)

        # Resize DURING the in-flight creation, not before or after --
        # only this timing can distinguish a stale closure read from a
        # live ref read (see module docstring).
        page.set_viewport_size(_NARROW_VIEWPORT)

        _assert_group_thread_opened_in_place(page)

    return scenario
