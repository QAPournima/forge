# Confluence PRD flow

`qualityhub specify` publishes `templates/prd_confluence.md` before any ticket is written. The page has two zones. Humans edit the block between `<!-- HUMAN_PRD_START -->` and `<!-- HUMAN_PRD_END -->`. Ticket slicing and QA sign-off read only the YAML between `<!-- AI_SPEC_START -->` and `<!-- AI_SPEC_END -->`, and they read it again at approval time.

1. A person sends `qualityhub specify` with a demo key such as `SPEC-12`, or with a raw prompt.
2. FORGE fills the template and publishes version 1 of a DRAFT page. `PRD_TARGET` chooses the destination: `html` (the local page, the default), `confluence`, or `gdocs`. A change or a regenerate writes the next version of that same page. Earlier versions stay under `state/confluence/versions/<QH-id>/`. Demo mode (`JIRA_API_TOKEN=dummy-jira-token`, `DUMMY_CONFLUENCE=true`, or no `CONFLUENCE_BASE_URL`) does not call Confluence. A missing `GDOCS_ACCESS_TOKEN` does not call Google.
3. With auto mode off, the run stays in `WAITING_PRD_APPROVAL` until **Approve PRD**. Approve re-reads the page, stores that revision, and sets `prd_status` to `APPROVED`.
4. With auto mode on, the page is stamped `AUTO_APPROVED` and `prd_status` is `APPROVED` without waiting.
5. The approved AI spec is sliced into ordered tickets `[1/N]`, `[2/N]`, …. Each ticket gets branch `forge/<QH-id>/<ticket-key>` stacked on the previous ticket, then its own MR. A ticket that still fails after 5 tries stops the queue.
6. After QA, every `AC-*` id is checked against those MRs and the scenario results. All passing marks the page `VERIFIED`. A gap marks it `INCOMPLETE` and names the missing ids.

The run state stores `confluence_page_id`, `confluence_version`, `prd_status` (`DRAFT`, `APPROVED`, `VERIFIED`), and `ticket_queue`.
