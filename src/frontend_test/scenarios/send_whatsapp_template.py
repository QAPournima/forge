"""WhatsApp template send scenario -- ALWAYS forces the template-selection
flow via the composer's own template icon, regardless of service window
state.

Per user feedback (2026-09-20): make_send_whatsapp_scenario's template
branch only runs when the service window happens to be closed -- which is
rare on this account (its auto-reply loop keeps the window open most of
the time), so that whole code path was essentially never exercised by a
real test run despite being committed and "passing" for weeks. This
scenario removes that dependency entirely: it clicks the composer's
[data-test="select-template-button"] icon directly, which is confirmed
live (2026-09-20) to always be present and open the template picker
whether the window is open or closed, guaranteeing deterministic coverage
of the template + variable + Apply flow on every run.

Confirmed live: the template picker uses the SAME [data-test="modal-backdrop"]
wrapper as every nuisance promo modal -- see click_inside_open_modal's
docstring for the real bug this caused (dismiss_any_modal was closing the
picker itself mid-flow) and why every click inside the picker/variable
popover uses that helper instead of click_dismissing_modals.
"""

import uuid

from playwright.sync_api import Page, expect

from ..runner import set_current_execution_id
from ..targets import CanaryTarget
from .dismissals import click_dismissing_modals, click_inside_open_modal
from .navigation import open_existing_conversation_by_search, switch_whatsapp_line
from .send_whatsapp import TEMPLATE_NAME, TEMPLATE_VARIABLE_EXAMPLE_VALUE


def select_and_send_approved_template(page: Page) -> str:
    """Selects the approved staging template, fills its variable, and sends
    it -- assumes the target conversation is already open on `page` (caller
    navigates first). Returns the per-run execution_id used to fill the
    variable, so a caller wanting to also assert on the sent bubble's exact
    text can reuse it.

    Extracted out of make_send_whatsapp_template_scenario so
    whatsapp_template_conditional_enablement.py can reuse the exact same
    proven flow without re-navigating (it's already on the conversation,
    mid-way through its own composer-state assertions) -- per user
    feedback (2026-09-22): that scenario's name promises template coverage
    but was only checking composer enablement, never actually touching a
    template.

    Callers are responsible for switching to the target's configured line
    (see send_whatsapp.py) BEFORE calling this, not after -- for
    whatsapp_template_conditional_enablement.py that has to happen before
    its own composer-state assertions too, not just before this function."""
    execution_id = str(uuid.uuid4())
    set_current_execution_id(execution_id)

    template_button = page.locator('[data-test="select-template-button"]')
    click_dismissing_modals(page, template_button)

    # Everything from here through Apply happens INSIDE the template
    # picker / variable popover -- click_inside_open_modal only, no
    # modal dismissal. See module docstring.
    search_input = page.get_by_placeholder("Search by name or content...")
    search_input.wait_for(state="visible", timeout=10000)
    search_input.fill(TEMPLATE_NAME)

    template_card = page.get_by_text(TEMPLATE_NAME, exact=False)
    template_card.first.wait_for(state="visible", timeout=8000)
    click_inside_open_modal(page, template_card.first)

    variable_pill = page.get_by_text(TEMPLATE_VARIABLE_EXAMPLE_VALUE, exact=False)
    variable_pill.first.wait_for(state="visible", timeout=10000)
    click_inside_open_modal(page, variable_pill.first)

    value_input = page.get_by_placeholder("Enter a value")
    value_input.wait_for(state="visible", timeout=8000)
    value_input.fill(execution_id)

    apply_button = page.get_by_role("button", name="Apply", exact=False)
    click_inside_open_modal(page, apply_button)

    send_button = page.locator('[data-test="send-message-btn"]')
    click_dismissing_modals(page, send_button, timeout_ms=20000)

    bubble = page.get_by_text(execution_id, exact=False)
    expect(bubble.first).to_be_visible(timeout=10000)

    return execution_id


def make_send_whatsapp_template_scenario(target: CanaryTarget):
    """Returns a Scenario (Callable[[Page], None]) that always exercises
    the template-selection + variable-fill + Apply flow, independent of
    service window state."""

    def scenario(page: Page) -> None:
        open_existing_conversation_by_search(page, target.external_number)
        if target.line_id is not None:
            switch_whatsapp_line(page, target.line_id)
        select_and_send_approved_template(page)

    return scenario
