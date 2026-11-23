"""WhatsApp conditional-enablement UI check -- verifies the composer's
state correctly matches the service-window state: when the window is
CLOSED, free-text compose must be locked and only template selection is
offered; when the window is OPEN, free-text compose must be directly
usable with no forced template step. Either way, this scenario also always
exercises selecting + sending an approved template, since that's the other
half of what "template conditional enablement" is supposed to cover --
confirmed live (2026-09-22) via user feedback that an earlier version of
this file only asserted composer enablement and never touched a template
at all, despite the scenario's own name promising template coverage.

WhatsApp templates are explicitly OUT of scope for create/edit/delete here
-- they require Meta approval and can't be created ad hoc by a test run.
See sms_template_crud.py for SMS/MMS's own full CRUD coverage.

Per project memory (Frontend Test Canary WhatsApp staging constraints):
only agent 289335 has a WhatsApp line on staging, and its auto-reply loop
keeps the service window open most of the time -- the locked state is not
reliably reproducible on demand. This scenario asserts whichever branch
is actually observed live rather than assuming one, same pattern already
used by send_whatsapp.py's own window-state branch.
"""

from playwright.sync_api import Page, expect

from ..targets import CanaryTarget
from .dismissals import dismiss_any_modal
from .navigation import open_existing_conversation_by_search, switch_whatsapp_line
from .send_whatsapp_template import select_and_send_approved_template


def make_whatsapp_template_conditional_enablement_scenario(target: CanaryTarget):
    """Returns a Scenario (Callable[[Page], None])."""

    def scenario(page: Page) -> None:
        open_existing_conversation_by_search(page, target.external_number)
        # Before the composer-state assertions below, not just before
        # select_and_send_approved_template -- otherwise this scenario
        # would assert the LOCK/UNLOCK state of whatever line the
        # conversation defaults to, not target.line_id's actual state.
        if target.line_id is not None:
            switch_whatsapp_line(page, target.line_id)
        dismiss_any_modal(page)

        select_template_prompt = page.get_by_text("Select a template", exact=False)
        composer = page.get_by_placeholder("Write a message...")

        if select_template_prompt.count() > 0:
            # LOCKED state: service window is closed. Free-text compose
            # must not be usable -- the composer input itself should either
            # be absent or disabled, and the only path forward is the
            # template picker.
            expect(select_template_prompt.first).to_be_visible(timeout=8000)
            if composer.count() > 0:
                expect(composer.first).to_be_disabled(timeout=5000)
            select_template_button = page.locator('[data-test="select-template-button"]')
            expect(select_template_button).to_be_visible(timeout=5000)
        else:
            # OPEN state: service window is open. Free-text compose must be
            # directly usable with no forced template step.
            expect(composer.first).to_be_visible(timeout=8000)
            expect(composer.first).to_be_enabled(timeout=5000)
            composer.first.click(timeout=5000)
            composer.first.fill("conditional enablement check -- not sent")
            expect(composer.first).to_have_value("conditional enablement check -- not sent")
            composer.first.fill("")  # leave the composer as found

        # Regardless of which state this run observed, also actually
        # select and send an approved template -- the composer-enablement
        # checks above prove the LOCK/UNLOCK gating; this proves the
        # template path itself still works end-to-end.
        select_and_send_approved_template(page)

    return scenario
