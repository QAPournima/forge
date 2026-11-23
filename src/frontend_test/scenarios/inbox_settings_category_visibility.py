"""Settings > Inbox settings category-visibility regression scenario --
pure UI check, no message sent. Verifies unchecking a category in
Settings > Inbox settings hides that category's chip from the Messages
tab filter row, and re-checking it restores the chip.

Confirmed live (2026-09-22):
- Reached via the sidebar [data-test="settings-sidenav-item"] -> "Inbox
  settings" nav item, NOT via the "Customize Inbox" banner in the Messages
  tab (tried first) -- that banner has its own one-time dismiss and does
  not reliably reappear once dismissed for a real account, which made this
  scenario flaky across repeated runs on the same test account. The
  sidebar route always works regardless of that banner's dismissed state.
- Each checkbox's data-test is "quick-filter-preference-tag-Messages<Key>",
  under the "Messages" fieldset (a SEPARATE fieldset from "Conversations"
  and "Calls" on the same page, which have their own similarly-named
  checkboxes for a different part of the UI entirely -- do not confuse
  quick-filter-preference-tag-MessagesSmsMms with any Conversations-section
  checkbox). Confirmed present keys: Unread, SmsMms, Whatsapp,
  AssignedToYou, AiMessaging, All. The chip's own visible label differs
  from the key (e.g. key "SmsMms" -> chip text "SMS", key "AiMessaging" ->
  chip text "AI messaging") -- pass both explicitly, don't derive one from
  the other.
- The checkbox is a custom Base UI component (role="checkbox", aria-checked
  reflects state), not a native <input type="checkbox">.
- The panel has no [data-test="modal-backdrop"] (unlike most Storefront
  modals) -- it's a dedicated route (/settings/inbox), not the generic
  modal wrapper. Its close ("X") button has no aria-label; located by
  position (top-right of the header, y < 60, x > 1150 on a 1280-wide
  viewport) rather than by accessible name, same technique already used
  for the FF override panel's Settings modal in the QA skill.
"""

import contextlib

from playwright.sync_api import Page, expect

from .dismissals import click_dismissing_modals, dismiss_any_modal, wait_visible_dismissing_modals


def _close_settings(page: Page) -> None:
    for i in range(page.locator("button").count()):
        btn = page.locator("button").nth(i)
        box = btn.bounding_box()
        if box and box["y"] < 60 and box["x"] > 1150:
            btn.click(timeout=3000)
            return
    raise AssertionError("Could not find the Settings panel's close button by position")


def _close_outbound_campaigns_promo(page: Page, attempts: int = 6) -> None:
    """dismiss_promo_interstitial (dismissals.py) doesn't reliably close this
    specific promo -- confirmed live (2026-09-22): its "climb 2 levels up,
    click the first button" heuristic finds no button in this promo's actual
    DOM shape, so the click silently no-ops. Position-matching against the
    heading's row was ALSO confirmed unreliable: it matched an unrelated
    button on the page BEHIND the modal that happened to sit at a similar
    y-coordinate ([data-test="sorting-dropdown-trigger"]), since position
    alone can't distinguish "in front of the modal" from "behind it".

    This promo DOES use the standard [data-test="modal-backdrop"] wrapper
    (confirmed live: its heading carries [data-test="modal-title"], the same
    generic modal used elsewhere) -- dismiss_any_modal just can't close it
    because its close button has no aria-label="Close" and it doesn't
    respond to Escape. Scope to the real backdrop and click the one button
    inside it with no text content (the icon-only X), instead of guessing
    by page position.

    Also probabilistic -- confirmed live it doesn't appear on every session,
    so this returns immediately (no-op) if the backdrop never shows up."""
    for _ in range(attempts):
        backdrop = page.locator('[data-test="modal-backdrop"]')
        if backdrop.count() == 0 or not backdrop.first.is_visible():
            page.wait_for_timeout(500)
            continue
        if backdrop.first.get_by_text("Outbound Campaigns", exact=False).count() == 0:
            # A different modal is open (e.g. Settings) -- not ours to close.
            return
        buttons = backdrop.first.locator("button")
        closed = False
        for i in range(buttons.count()):
            btn = buttons.nth(i)
            with contextlib.suppress(Exception):
                if btn.inner_text(timeout=1000).strip() == "":
                    btn.click(timeout=2000)
                    closed = True
                    break
        page.wait_for_timeout(500)
        if closed and page.locator('[data-test="modal-backdrop"]').count() == 0:
            return


def _chip(page: Page, chip_label: str):
    return page.locator('[data-test="tag"]').filter(has_text=chip_label)


def make_inbox_settings_category_visibility_scenario(category_key: str, chip_label: str):
    """Returns a Scenario asserting that unchecking the Messages-section
    category checkbox identified by category_key (e.g. "SmsMms") hides the
    chip_label chip (e.g. "SMS") from the Messages tab filter row, and
    re-checking it restores the chip -- leaving preferences exactly as
    found."""

    def scenario(page: Page) -> None:
        click_dismissing_modals(page, page.get_by_text("Messages", exact=True).first)
        dismiss_any_modal(page)
        _close_outbound_campaigns_promo(page)

        # Land on "All" defensively -- confirmed live (2026-09-22): a leftover
        # "Unread" (or other) sub-filter from a prior session can hide a chip
        # from the row entirely when there happen to be zero matching items
        # under that sub-filter, which looks identical to the chip being
        # disabled in settings but has nothing to do with it. Same defensive
        # pattern messages_tab_filters_ui.py already uses for this reason.
        click_dismissing_modals(page, page.locator('[data-test="tag"]').filter(has_text="All").first)
        dismiss_any_modal(page)
        _close_outbound_campaigns_promo(page)

        checkbox_selector = f'[data-test="quick-filter-preference-tag-Messages{category_key}"]'

        def open_settings():
            # NOT via the "Customize Inbox" banner -- confirmed live
            # (2026-09-22): that banner has its own one-time dismiss ("X")
            # and does not reliably reappear once dismissed for an account,
            # which made this scenario flaky across repeated runs on the
            # same real account. The sidebar Settings entry point always
            # exists regardless of that banner's dismissed state.
            _close_outbound_campaigns_promo(page)
            settings_item = page.locator('[data-test="settings-sidenav-item"]').first
            wait_visible_dismissing_modals(page, settings_item, timeout_ms=10000)
            click_dismissing_modals(page, settings_item)

            inbox_settings_link = page.get_by_text("Inbox settings", exact=True).first
            wait_visible_dismissing_modals(page, inbox_settings_link, timeout_ms=10000)
            click_dismissing_modals(page, inbox_settings_link)

            checkbox = page.locator(checkbox_selector)
            wait_visible_dismissing_modals(page, checkbox, timeout_ms=10000)
            return checkbox

        checkbox = open_settings()
        was_checked = checkbox.get_attribute("aria-checked") == "true"
        assert was_checked, (
            f'Precondition failed: "{category_key}" checkbox was already unchecked before this '
            f"scenario ran -- cannot verify the hide/restore behavior from an unknown starting state"
        )

        restored = False
        try:
            click_dismissing_modals(page, checkbox)
            expect(checkbox).to_have_attribute("aria-checked", "false", timeout=5000)
            _close_settings(page)

            expect(_chip(page, chip_label)).to_have_count(0, timeout=10000)

            checkbox = open_settings()
            click_dismissing_modals(page, checkbox)
            expect(checkbox).to_have_attribute("aria-checked", "true", timeout=5000)
            _close_settings(page)
            restored = True

            wait_visible_dismissing_modals(page, _chip(page, chip_label).first, timeout_ms=10000)
        except Exception:
            # Best-effort restore so a failure mid-scenario doesn't leave the
            # shared test account's real preferences permanently altered.
            # Confirmed live (2026-09-23): a failure AFTER _close_settings
            # (e.g. the unhide assertion above) leaves Settings closed, so
            # looking for the checkbox on the current (Messages tab) page
            # finds nothing and silently skips the restore -- reopen Settings
            # unconditionally here rather than assuming it's still open.
            if not restored:
                try:
                    checkbox = open_settings()
                    if checkbox.get_attribute("aria-checked") == "false":
                        click_dismissing_modals(page, checkbox)
                    _close_settings(page)
                except Exception:
                    pass
            raise

    return scenario
