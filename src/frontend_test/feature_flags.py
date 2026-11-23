"""Storefront feature-flag override panel -- toggles a flag without a
deployment, via Settings > Developer's floating "Feature-flag override"
panel. Ported (selectors/control-flow) from
aiqa-messaging-test's messaging-qa-skills test-ticket-messaging SKILL.md
"Feature-flag override (Storefront only)" section -- same "copy logic, own
it here" rule as login.py.

Only confirmed reliable in isolation (per the source skill's own warning):
in a full multi-scenario suite run it can raise "FF override panel not
visible" even with this exact code -- treat that as a real signal the
account/session isn't in a state this can run against, not a bug to
re-debug from scratch.
"""

import contextlib
from typing import Any

from playwright.sync_api import Page

from .login import BASE_URL, dismiss_tutorial_modal, handle_all_onboarding


def _toggle_for_label(page: Page, label_text: str):
    """Locate the toggle <input> for a labeled settings row precisely -- do
    NOT widen the ancestor search or drop exact=True; a loose match here
    can toggle an unrelated row (e.g. "Realtime health") instead of the
    intended one."""
    row = page.get_by_text(label_text, exact=True).first
    return row.locator("xpath=../..").locator('input[data-test="toggle"]').first


def _toggle_container(toggle_input) -> Any:
    """The <input data-test="toggle"> itself has pointer-events disabled by
    its own styling (confirmed live, 2026-09-22: clicking it directly hits
    "element intercepts pointer events", the real target is its styled
    parent wrapper div) -- click the parent, not the input."""
    return toggle_input.locator("xpath=..")


def enable_feature_flag_panel(page: Page) -> None:
    """Opens Settings > Developer via in-app click and enables the FF
    override floating panel. Do NOT use page.goto('/settings/developer') --
    direct URL navigation re-triggers the onboarding overlay even after
    onboarding is complete. Call once per session, before any FF-gated
    scenario steps -- the panel persists across page.goto() calls, and
    stays visible even while the Settings modal is still open behind it
    (confirmed live: it's an independent floating overlay, not nested
    inside Settings), so there's no need to close Settings afterward
    before interacting with it."""
    if not handle_all_onboarding(page):
        raise RuntimeError("Onboarding never cleared -- cannot safely attempt Settings/FF panel on an unclean page")
    dismiss_tutorial_modal(page)
    page.wait_for_timeout(1000)

    opened = False
    for _ in range(3):
        with contextlib.suppress(Exception):
            page.locator('[data-test="settings-sidenav-item"]').first.click(timeout=8000)
            opened = True
            break
        dismiss_tutorial_modal(page)
        page.wait_for_timeout(1000)
    if not opened:
        raise RuntimeError(
            'Could not open Settings -- [data-test="settings-sidenav-item"] not clickable after 3 retries'
        )

    page.get_by_text("Developer", exact=True).click(timeout=8000)

    dock_toggle = _toggle_for_label(page, "Dev tools dock")
    if not dock_toggle.is_checked():
        _toggle_container(dock_toggle).click(timeout=5000)
        page.wait_for_timeout(500)

    panel_toggle = _toggle_for_label(page, "Feature-flag override")
    if not panel_toggle.is_checked():
        _toggle_container(panel_toggle).click(timeout=5000)
        page.wait_for_timeout(500)


def close_settings(page: Page) -> None:
    """Closes the Settings panel -- its close ("X") button has no
    aria-label, so locate it by position (top-right of the header, y < 60,
    rightmost such button) -- viewport-width-independent, unlike an
    earlier version hardcoded to x > 1150 (assumed a 1280-wide viewport).
    Confirmed live (2026-09-22): when this runs right after a
    narrow-viewport scenario left the browser at ~700px wide (scenarios in
    the same ScenarioSet share a browser session), that fixed threshold
    never matched anything, since no coordinate on a 700px-wide page can
    exceed 1150. Also, a narrow layout adds a back ("<-") arrow at
    top-LEFT that a pure "y < 60" check alone could wrongly grab -- taking
    the rightmost candidate specifically avoids that.

    The floating Feature-flag override panel is independent of Settings
    and stays open after this."""
    candidates = []
    for i in range(page.locator("button").count()):
        btn = page.locator("button").nth(i)
        box = btn.bounding_box()
        if box and box["y"] < 60:
            candidates.append((box["x"], btn))
    if not candidates:
        raise AssertionError("Could not find the Settings panel's close button by position")
    candidates.sort(key=lambda pair: pair[0])
    candidates[-1][1].click(timeout=3000)


def disable_feature_flag_override_panel(page: Page) -> None:
    """Toggles the floating "Feature-flag override" panel back off (via
    Settings > Developer, same toggle enable_feature_flag_panel turned on)
    -- does NOT revert any flag override already set through it, only
    hides the floating panel itself. Confirmed live (2026-09-22): the
    panel renders at a FIXED bottom-right screen position that can overlap
    real UI at narrow viewport widths (e.g. a group-creation panel's own
    "Create group" button), intermittently intercepting clicks depending
    on exact scroll position. Call this while Settings > Developer is
    still open -- i.e. right after set_feature_flag, before
    close_settings -- and before any further UI interaction in a scenario
    that also uses a narrow viewport."""
    panel_toggle = _toggle_for_label(page, "Feature-flag override")
    if panel_toggle.is_checked():
        _toggle_container(panel_toggle).click(timeout=5000)
        page.wait_for_timeout(500)


def set_feature_flag(page: Page, flag_name: str, enabled: bool) -> None:
    """Sets a single flag's state via the floating FF override panel
    opened by enable_feature_flag_panel. flag_name is the raw snake_case
    flag (e.g. "enable_aw_new_keypad") -- confirmed live the panel's own
    rows use lowercase, unlike the ALL_CAPS convention used when referring
    to flags elsewhere (tickets, PRDs)."""
    filter_input = page.locator('input[placeholder^="Filter flags"]')
    filter_input.wait_for(state="visible", timeout=8000)
    filter_input.fill(flag_name)
    page.wait_for_timeout(500)

    toggle = _toggle_for_label(page, flag_name)
    if toggle.is_checked() != enabled:
        _toggle_container(toggle).click(timeout=5000)
        page.wait_for_timeout(500)
