"""WhatsApp template CRUD scenario -- creates a real template via the
QualityHub OVERVIEW (not Storefront) UI, verifies it appears, then deletes it,
leaving no leftover template behind on a successful run.

Unlike sms_template_crud.py's picker-based flow (Storefront, composer's
"Select a template" picker), this scenario drives a completely different
app: console.example.com's Numbers -> Integrations -> WhatsApp
template management. Confirmed live (2026-09-28) that the SAME
authenticated session/cookies from a Storefront login work here unchanged --
no second SSO step -- so this scenario reuses login.py's login() as-is and
only adds its own post-login navigation.

WhatsApp templates elsewhere in this repo (whatsapp_template_conditional_
enablement.py) avoid create/edit/delete because a real send-side template
needs Meta approval and can't be created ad hoc. That constraint does not
apply here: this scenario deletes its own template before approval status
would ever matter, so its lifecycle never depends on Meta's review.

Confirmed live (2026-09-28) selectors/flow:
- The Message field is NOT a real <textarea> -- it's a Lexical rich-text
  contenteditable div ([data-lexical-editor="true"]). page.fill() does not
  work on it; must page.locator(...).click(force=True) then
  page.keyboard.type() (force=True because the placeholder text's own <p>
  intercepts a plain click).
- Category step defaults to "Marketing" (the first radio) -- clicking
  "Continue" without selecting anything keeps that default, matching what
  this scenario actually needs (no category-specific behavior under test).
- Submitting the create form triggers a createTemplate GraphQL mutation
  whose response must be inspected for a GenericException typename --
  Twilio/Meta validation failures surface as a 200-OK GraphQL response
  with an error payload, not an HTTP error status.

Safety boundaries (hard constraints, not suggestions -- see this repo's own
design spec, docs/superpowers/specs/2026-09-28-multi-ui-reorg-and-repo-
merge-design.md):
- The delete step matches ONLY the exact name this run just created, by
  full string equality -- never a partial/fuzzy match, never "the most
  recent template."
- This scenario never clicks "Disconnect WhatsApp," and never navigates to
  or modifies the Call flow, Settings, or Teams and users tabs. Its only
  interactions are the Templates section's own search box, "Add template,"
  the create wizard's own fields/buttons, a template row, and that row's
  own slide-over "Delete template" button.
"""

import time

from playwright.sync_api import Page, expect

from ...targets import CanaryTarget

# Deliberately distinct from slack_notifier.py's CANARY_OVERVIEW_BASE_URL env
# var, which is this canary TOOL's own reporting overview -- unrelated to the
# real QualityHub product's Overview app this scenario drives.
QUALITYHUB_OVERVIEW_BASE_URL = "https://console.example.com"

_NAME_PREFIX = "canary_wa"


def make_whatsapp_template_crud_scenario(target: CanaryTarget):
    """Returns a Scenario (Callable[[Page], None]) that creates a real
    WhatsApp template via the Overview UI, verifies it, then deletes it."""

    def scenario(page: Page) -> None:
        page.goto(f"{QUALITYHUB_OVERVIEW_BASE_URL}/numbers")
        page.wait_for_load_state("networkidle", timeout=20000)

        search_input = page.get_by_placeholder("Search by number or location")
        search_input.wait_for(state="visible", timeout=15000)
        search_input.fill(target.line_phone_number)
        # The table renders the number with spaces inserted (e.g. "+1 424 253
        # 0150"), so matching target.line_phone_number's unspaced form as text
        # fails even though the search itself narrows to exactly one row --
        # click that filtered row by position instead of by text.
        row = page.locator("tbody tr")
        expect(row).to_have_count(1, timeout=10000)
        row.first.click()

        page.get_by_text("Integrations", exact=True).click()
        page.wait_for_timeout(1000)

        name = f"{_NAME_PREFIX}_{int(time.time())}"
        current_name: str | None = None

        def _delete_by_name(template_name: str) -> None:
            search = page.get_by_placeholder("Search templates")
            search.wait_for(state="visible", timeout=10000)
            search.fill(template_name)
            row = page.get_by_text(template_name, exact=True)
            expect(row).to_have_count(1, timeout=10000)
            row.first.click()
            page.get_by_text("Delete template", exact=True).click()
            # Confirmed live (2026-09-28): clicking "Delete template" opens a
            # "Delete permanently" confirmation dialog (Cancel/Confirm) --
            # nothing is actually deleted until Confirm is clicked too.
            page.get_by_role("button", name="Confirm").click()
            page.wait_for_timeout(1000)

            search.fill(template_name)
            expect(page.get_by_text("No templates match your search")).to_be_visible(timeout=10000)

        try:
            # --- CREATE ---
            page.get_by_text("Add template", exact=False).click()
            page.get_by_text("Continue", exact=True).click()  # category: Marketing (default)

            page.get_by_placeholder("Enter template name").fill(name)
            message_box = page.locator('[data-lexical-editor="true"]').first
            message_box.click(force=True)
            page.keyboard.type("Canary CRUD check -- created and deleted by an automated test.")

            with page.expect_response(
                lambda r: "graphql" in r.url and r.request.method == "POST", timeout=15000
            ) as resp_info:
                page.get_by_text("Submit template", exact=True).click()
            body = resp_info.value.json()
            create_result = body.get("data", {}).get("createTemplate", {})
            assert create_result.get("__typename") != "GenericException", (
                f"Template creation failed: {create_result}"
            )
            current_name = name  # created -- staging has this template now, clean up on any later failure

            # --- VERIFY ---
            search = page.get_by_placeholder("Search templates")
            search.fill(name)
            expect(page.get_by_text(name, exact=True)).to_have_count(1, timeout=10000)

            # --- DELETE ---
            _delete_by_name(name)
            current_name = None  # deleted successfully -- nothing left to clean up
        finally:
            # Best-effort, same pattern as sms_template_crud.py -- a failed
            # edit/verify/delete after CREATE must not leave a real template
            # permanently in staging. Cleanup failure must not mask the
            # original exception (if any).
            if current_name is not None:
                try:
                    _delete_by_name(current_name)
                except Exception:  # noqa: BLE001 -- best-effort cleanup only
                    pass

    return scenario
