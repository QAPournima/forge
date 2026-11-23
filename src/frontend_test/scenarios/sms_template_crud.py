"""SMS/MMS template CRUD scenario -- create, edit, and delete a template via
the composer's "Select a template" picker, exercising the full lifecycle in
one flow against a real staging conversation (agent 46667, +15550001006).

WhatsApp templates are explicitly OUT of scope for create/edit/delete here --
they require Meta approval and can't be created ad hoc by a test run. See
whatsapp_template_conditional_enablement.py for WhatsApp's own (UI-only)
coverage.

Confirmed live (2026-09-22):
- Every click inside the picker/confirmation-dialog uses
  click_inside_open_modal_dismissing_promo, not click_dismissing_modals --
  the picker uses the SAME [data-test="modal-backdrop"] wrapper as the
  recurring "Outbound Campaigns is now available" promo (see
  click_inside_open_modal's docstring for the underlying bug), and that
  promo has been observed stacking as a 2nd or 3rd nested layer even on
  TOP of this scenario's own delete-confirmation dialog.
- Card selector: [role="option"][data-template-id], filtered by name text.
  Do NOT climb from the inner text node via xpath (unreliable in both
  directions); filter the option container directly.
- The delete confirmation's confirm button IS
  [data-test="confirmation-dialog-confirm-button"] as documented, but it is
  NOT nested inside the same [data-test="modal-backdrop"] element as the
  "Delete this template?" dialog's own visible text/heading -- querying
  buttons scoped to that backdrop's subtree returns empty. Locate it as a
  plain page-level locator instead of scoping through the backdrop.
- Real product quirk, not a test bug: right after a successful delete
  (network response confirmed {"deleteAgentTemplate": {"success": true}}),
  the STILL-OPEN picker's own template list does not re-render -- the
  deleted card keeps showing until the picker is closed and reopened (or
  the page reloads). Because every scenario run starts a fresh browser
  session, this stale-cache quirk never actually affects a real test run
  (each run only ever opens the picker once per template) -- but it means
  the delete step must assert success via the mutation's network response,
  NOT by re-querying the same still-open picker's DOM list right after.
"""

import time

from playwright.sync_api import Page, expect

from ..targets import CanaryTarget
from .dismissals import (
    click_dismissing_modals,
    click_inside_open_modal_dismissing_promo,
    fill_inside_open_modal_dismissing_promo,
    hover_then_click_inside_open_modal_dismissing_promo,
)
from .navigation import open_existing_conversation_by_search

_SEARCH_PLACEHOLDER = "Search by name or content..."


def _card(page: Page, name: str):
    return page.locator('[role="option"][data-template-id]').filter(has_text=name)


def make_sms_template_crud_scenario(target: CanaryTarget):
    """Returns a Scenario (Callable[[Page], None]) that creates a uniquely
    named template, edits it, then deletes it -- leaving no leftover
    template behind on a successful run."""

    def scenario(page: Page) -> None:
        open_existing_conversation_by_search(page, target.external_number)

        template_button = page.locator('[data-test="select-template-button"]')
        click_dismissing_modals(page, template_button)

        search_input = page.get_by_placeholder(_SEARCH_PLACEHOLDER)
        search_input.wait_for(state="visible", timeout=10000)

        # --- CREATE ---
        name = f"canary_crud_{int(time.time())}"
        content = "canary crud original content"
        # Tracks whichever name currently exists in staging (None once nothing
        # is left to clean up) -- see the finally block below.
        current_name: str | None = None

        def _delete_by_name(template_name: str) -> None:
            """Deletes template_name via the picker, reopening it first if it
            isn't already open -- used both by the scenario's own DELETE step
            and by the cleanup path below, which can run after the picker has
            already been closed by an earlier failure."""
            picker_search = page.get_by_placeholder(_SEARCH_PLACEHOLDER)
            if picker_search.count() == 0 or not picker_search.first.is_visible():
                click_dismissing_modals(page, page.locator('[data-test="select-template-button"]'))
                picker_search = page.get_by_placeholder(_SEARCH_PLACEHOLDER)
                picker_search.first.wait_for(state="visible", timeout=8000)
            picker_search.first.fill(template_name)

            card = _card(page, template_name)
            expect(card).to_have_count(1, timeout=10000)
            delete_button = card.locator('[data-test="template-delete-button"]')
            hover_then_click_inside_open_modal_dismissing_promo(page, card, delete_button)

            confirm_button = page.locator('[data-test="confirmation-dialog-confirm-button"]')
            confirm_button.wait_for(state="visible", timeout=8000)

            with page.expect_response(
                lambda r: "graphql" in r.url
                and r.request.method == "POST"
                and "DeleteAgentTemplate" in (r.request.post_data or ""),
                timeout=10000,
            ) as response_info:
                click_inside_open_modal_dismissing_promo(page, confirm_button)
            response_body = response_info.value.json()
            assert response_body.get("data", {}).get("deleteAgentTemplate", {}).get("success") is True, (
                f"Delete mutation did not report success: {response_body}"
            )

        try:
            create_entry = page.locator('[data-test="create-template-button"]')
            click_inside_open_modal_dismissing_promo(page, create_entry)

            name_input = page.locator('[data-test="create-template-inline-name-input"]')
            body_input = page.locator('[data-test="create-template-inline-textarea"]')
            name_input.wait_for(state="visible", timeout=8000)
            fill_inside_open_modal_dismissing_promo(page, name_input, name)
            fill_inside_open_modal_dismissing_promo(page, body_input, content)

            create_save = page.locator('[data-test="create-template-inline-create-button"]')
            click_inside_open_modal_dismissing_promo(page, create_save)

            search_input.fill(name)
            expect(_card(page, name)).to_have_count(1, timeout=10000)
            current_name = name  # created -- staging has this template now, clean up on any later failure

            # --- EDIT ---
            edited_name = f"{name}_edited"
            edited_content = "canary crud edited content"

            card = _card(page, name)
            edit_button = card.locator('[data-test="template-edit-button"]')
            hover_then_click_inside_open_modal_dismissing_promo(page, card, edit_button)

            edit_name_input = page.locator('[data-test="edit-template-inline-name-input"]')
            edit_body_input = page.locator('[data-test="edit-template-inline-textarea"]')
            edit_name_input.wait_for(state="visible", timeout=8000)
            fill_inside_open_modal_dismissing_promo(page, edit_name_input, edited_name)
            fill_inside_open_modal_dismissing_promo(page, edit_body_input, edited_content)

            edit_save = page.locator('[data-test="edit-template-inline-save-button"]')
            click_inside_open_modal_dismissing_promo(page, edit_save)

            search_input.fill(edited_name)
            expect(_card(page, edited_name)).to_have_count(1, timeout=10000)
            expect(_card(page, edited_name)).to_contain_text(edited_content)
            current_name = edited_name  # renamed -- clean up under the NEW name from here on

            # --- DELETE ---
            _delete_by_name(edited_name)
            current_name = None  # deleted successfully -- nothing left to clean up
        finally:
            # Confirmed real (2026-09-23, matches the bot's finding): any
            # failed edit/wait/assertion/delete after CREATE previously left
            # the template permanently in staging, since deletion only ever
            # ran at the end of the normal path. Best-effort here -- a
            # cleanup failure must not mask the original error.
            if current_name is not None:
                try:
                    _delete_by_name(current_name)
                except Exception:  # noqa: BLE001 -- best-effort; the original exception (if any) must still propagate
                    pass

    return scenario
