# Validation results as detailed Jira comments

**Status:** approved 2026-10-05 (option A)
**Covers:** `Frontend_Test` (Storefront, Overview, Settings Hub) and `Backend_Test` (backend)
**Stages:** MR preview and staging post-merge validation (local runs can use it too)

## Goal

Every post-MR and post-merge validation run ends with one Jira comment that a teammate can read without opening anything else: an overall verdict, each acceptance criterion's result, every finding written out in full with an annotated screenshot shown inline, the test video, and a clear statement that automation plus AI did the testing, not a person. Same format for all four surfaces. Modelled on the MES-5326 staging report.

## Comment layout (top to bottom)

1. **Verdict line, always first**
   - `Validation PASSED ✅` when every AC passed
   - `Validation FAILED ❌` when any AC failed
   - `Validation PARTIAL ⚠️` when nothing failed but at least one AC could not be fully tested
2. **Context:** ticket key and title, stage (Local / MR preview / Staging post-merge), app (Storefront / Overview / Settings Hub / Backend), build SHA, browser (e.g. Google Chrome 154) or "API" for backend, date.
3. **Acceptance criteria table:** AC id, what was checked, actual result, status emoji (✅ ❌ ⚠️).
4. **Findings beyond the ACs:** one block per finding, in this order: severity tag and title, where, steps to reproduce (numbered), expected, actual, why it matters, suggested fix, then the annotated screenshot inline.
5. **Exploratory checks:** one line each with a status emoji.
6. **Video:** embedded inline from the Jira attachment. If Jira rejects the file (size/type), the comment says so and links the GitLab copy instead.
7. **Disclaimer:** "⚠️ This validation was run by automated tests with AI assistance, not by a person. It covers the acceptance criteria and the extra checks listed above, not every scenario. Please do a human check before closing this ticket."
8. **Last line:** `🤖 Verified via messaging-frontend-canary-dev-qa-test` (UI) or `🤖 Verified via Backend_Test-dev-qa-test` (backend).

## Inline images: confirmed approach

Spiked live on MES-3535 on 2026-10-05 (test comments and attachment deleted afterwards). Upload the file with `POST /rest/api/3/issue/{key}/attachments`, then `GET /rest/api/3/attachment/content/{id}` without following redirects. The `Location` header points at `api.media.atlassian.com/file/<media-uuid>/binary`. An ADF `mediaSingle` → `media {type: "file", id: <media-uuid>, collection: ""}` node renders the image inline. (Wiki markup `!file.png!` via the v2 API also worked; not used, to stay on ADF.)

## Components

| Unit | Responsibility | Depends on |
|---|---|---|
| `frontend_test/validation_report.py` | `results.json` data model: `ValidationReport`, `AcResult`, `Finding`, `ProbeResult`, `Evidence`; verdict rule; load/save | stdlib only |
| `frontend_test/evidence.py` | Playwright helpers (browsers come from the existing `runner.launch_browser`, Chrome first): `browser_label`, `capture_finding(page, path, marks=[(locator, label)])` records element boxes from the live page and writes raw + annotated PNG, `annotate_png` (SVG overlay rendered in the browser, original pixels untouched) | Playwright |
| `frontend_test/jira_report.py` | Render a `ValidationReport` to ADF; upload screenshots/video and resolve media ids; video fallback; markdown preview of the same content for the draft step | `jira_client.JiraClient`, `validation_report` |
| `frontend_test/post_validation.py` (CLI) | `python -m frontend_test.post_validation <results.json>` writes a local preview and prints it (draft, default); `--post` uploads and posts | the above |
| `Backend_Test` checks | Write the same `results.json` (request/response excerpts as evidence, no video) | none from frontend — the file is the contract |

## Rules

- Nothing posts without `--post`. The draft step is the default and prints the full comment for review.
- An upload rejected by Jira (400/413/415) is stated in the comment; an auth/network/5xx error stops the run.
- Credentials come from `.env`: `JIRA_BASE_URL`, `ATLASSIAN_EMAIL`, `ATLASSIAN_API_TOKEN`.
- Every finding must carry where/steps/expected/actual/why/fix; the model rejects a finding missing any of them.

## Skills and template

- `qa-validation-in-dev` (+ `-hydra`) and `backend-validation-in-dev`: final step becomes "write results.json → run post_validation (draft) → show draft → `--post` after approval", for preview and staging runs. Fix the env var names (`ATLASSIAN_*`, not `JIRA_EMAIL`/`JIRA_API_TOKEN`).
- `templates/verify_fix_live_template.py`: Chrome-first launch, `capture_finding`, writes `results.json`.

## Testing

Unit: verdict rule (pass/fail/partial), verdict line first and footer last, disclaimer present, finding block fields and order, finding validation, results.json round trip, annotation box math from bounding boxes, upload-rejected fallback text. Live: first real use posts the MES-3535 staging re-validation comment (after draft approval).

## Out of scope

HTML artifact output, Slack posting, automatic triggering on deploy (tracked separately in the preview/post-merge automation TODO).
