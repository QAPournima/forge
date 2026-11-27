# Validation Jira Report Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn a validation run's results into one detailed Jira comment (verdict first, AC table, full findings with inline annotated screenshots, video, AI/automation disclaimer, tool footer) for Storefront, Overview, Settings Hub and backend checks.

**Architecture:** A check writes `results.json` (plain data, `validation_report.py`). UI checks build their evidence with `evidence.py` (Chrome-first browser, element-box annotation). `jira_report.py` turns a report into ADF, uploading files and resolving Jira media ids so images render inline. `post_validation.py` is the CLI: draft preview by default, `--post` to send. Backend checks in `Backend_Test` write the same JSON with their own small writer; the file is the contract.

**Tech Stack:** Python 3.14, Playwright (sync API), requests, python-dotenv, pytest with hand-written fakes (no `unittest.mock`).

## Global Constraints

- Verdict line is the first ADF node: `Validation PASSED ✅` / `Validation FAILED ❌` / `Validation PARTIAL ⚠️`.
- Disclaimer text, verbatim: `⚠️ This validation was run by automated tests with AI assistance, not by a person. It covers the acceptance criteria and the extra checks listed above, not every scenario. Please do a human check before closing this ticket.`
- Last node: `🤖 Verified via messaging-frontend-canary-dev-qa-test` (UI apps) or `🤖 Verified via Backend_Test-dev-qa-test` (backend).
- Nothing posts without `--post`.
- Upload rejected by Jira (400/413/415) → stated in the comment; any other HTTP error raises.
- Env vars: `JIRA_BASE_URL`, `ATLASSIAN_EMAIL`, `ATLASSIAN_API_TOKEN`.
- Inline media: ADF `mediaSingle` → `media {type: "file", id: <media uuid>, collection: ""}`; media uuid read from the `Location` header of `GET /rest/api/3/attachment/content/{id}` (no redirect follow).
- Tests use hand-written fakes, matching `tests/test_jira_client.py`.

---

### Task 1: Report data model

**Files:**
- Create: `src/frontend_test/validation_report.py`
- Test: `tests/test_validation_report.py`

**Interfaces:**
- Produces: `Evidence(path, caption="", kind="image", text="")`, `AcResult(ac_id, title, status, actual, evidence=[])`, `Finding(severity, title, where, steps, expected, actual, why, fix, evidence=[])` with `.validate()`, `ProbeResult(title, status, detail)`, `ValidationReport(ticket_key, ticket_title, stage, app, build, tested_on, date, acs, findings=[], probes=[], videos=[], mr_url="")` with `.verdict`, `.verdict_line`, `.footer_line`, `.save(path)`, `ValidationReport.load(path)`; constants `PASS="pass"`, `FAIL="fail"`, `PARTIAL="partial"`, `DISCLAIMER`, `STATUS_EMOJI`, `STAGE_LABELS`, `APP_LABELS`.

- [ ] Step 1: write `tests/test_validation_report.py` covering: verdict all-pass → `pass`; any fail → `fail` (fail beats partial); partial-only → `partial`; no ACs → `ValueError`; `verdict_line` strings; `footer_line` backend vs UI; `Finding.validate()` raises naming the empty field; round trip `save`/`load` equal; unknown stage/app/status → `ValueError`.
- [ ] Step 2: run `pytest tests/test_validation_report.py -q` → fails (module missing).
- [ ] Step 3: implement `validation_report.py` (dataclasses + `__post_init__` validation + json via `dataclasses.asdict`).
- [ ] Step 4: run → pass.
- [ ] Step 5: commit `MES-000: Add validation report data model`.

### Task 2: Evidence capture and annotation

**Files:**
- Create: `src/frontend_test/evidence.py`
- Test: `tests/test_evidence.py`

**Interfaces:**
- Consumes: `Evidence` from Task 1.
- Produces: `launch_browser(p, **kw) -> Browser` (prints which browser), `Mark(x, y, w, h, label, dashed=False)`, `mark_for_box(box, label, viewport) -> Mark` (clamps to viewport, sets `dashed=True` and appends "(off-screen)" to the label when the element lies outside), `label_position(mark, index, viewport) -> (x, y)`, `annotation_html(png_bytes, marks, title, viewport) -> str`, `annotate_png(browser, src, dst, marks, title, viewport)`, `capture_finding(page, stem, targets, title) -> Evidence` where `targets` is `[(locator, label)]` or `[(locator, label, dashed)]`.

- [ ] Step 1: tests for `mark_for_box` (inside, partly outside → clamped + dashed + suffix, fully outside right edge → pinned to edge), `label_position` (below box when room, above when not, x clamped so a 460px label stays on screen), `annotation_html` contains one numbered circle per mark, the title, dashed stroke for dashed marks, and the base64 image; one live test `annotate_png` on a 40×30 generated PNG using bundled Chromium producing a file of the viewport size.
- [ ] Step 2: run → fail.
- [ ] Step 3: implement (SVG mask dim + boxes, HTML tags for labels, rendered via `page.set_content` + `page.screenshot`).
- [ ] Step 4: run → pass.
- [ ] Step 5: commit `MES-000: Add Chrome-first launch and annotated finding capture`.

### Task 3: Jira rendering and media upload

**Files:**
- Modify: `src/frontend_test/jira_client.py` (add `upload_attachment_id`, `media_id_for_attachment`)
- Create: `src/frontend_test/jira_report.py`
- Test: `tests/test_jira_report.py`, extend `tests/test_jira_client.py`

**Interfaces:**
- Consumes: Task 1 model; `JiraClient`, `_adf_text`, `_adf_paragraph`, `_adf_heading`, `_adf_table_cell`, `_adf_table_row`.
- Produces: `JiraClient.upload_attachment_id(issue_key, path) -> str | None`, `JiraClient.media_id_for_attachment(attachment_id) -> str | None`, `evidence_files(report) -> list[str]`, `upload_evidence(client, issue_key, files) -> dict[str, str | None]` (path → media id, `None` when Jira rejected the file), `build_report_adf(report, media) -> list[dict]`, `render_markdown(report) -> str`.

- [ ] Step 1: tests — first node is verdict line (bold); context paragraph has stage/app/build/browser; AC table has a header row + one row per AC with the right emoji; each finding renders tag+title heading, where, ordered steps, Expected/Actual/Why it matters/Suggested fix labels in that order, then a `mediaSingle` with the media id; rejected upload (media `None`) renders "Screenshot could not be attached (Jira rejected the file): <name>"; video with media id → `mediaSingle`, without → fallback text with `mr_url`; disclaimer second to last; footer last; text evidence renders a `codeBlock`; `render_markdown` begins with the verdict line and ends with the footer. Client tests: `upload_attachment_id` returns the id / `None` on 413 / raises on 500; `media_id_for_attachment` parses a 303 `Location`, returns `None` when no uuid.
- [ ] Step 2: run → fail.
- [ ] Step 3: implement.
- [ ] Step 4: run → pass (plus existing `tests/test_jira_client.py`).
- [ ] Step 5: commit `MES-000: Render validation reports as ADF with inline media`.

### Task 4: post_validation CLI

**Files:**
- Create: `src/frontend_test/post_validation.py`
- Test: `tests/test_post_validation.py`

**Interfaces:**
- Consumes: Tasks 1 and 3.
- Produces: `main(argv=None, client_factory=None) -> int`. Default: write `<results dir>/jira_comment_preview.md`, print it and the upload list, return 0, make no network call. `--post`: build a client from env (or `client_factory`), upload, post, print the comment URL `<base>/browse/<key>?focusedCommentId=<id>`.

- [ ] Step 1: tests with a fake client: draft makes zero client calls and writes the preview; `--post` uploads each evidence file once, posts one comment whose first node is the verdict line, prints the URL; missing env vars with `--post` → exit code 2 and a message naming the variables.
- [ ] Step 2: run → fail.
- [ ] Step 3: implement (`argparse`, `load_dotenv(<repo>/.env)`).
- [ ] Step 4: run → pass.
- [ ] Step 5: commit `MES-000: Add post_validation CLI (draft by default, --post to send)`.

### Task 5: Backend writer, template, skills, docs

**Files:**
- Create: `Backend_Test/lib/validation_results.py`, `Backend_Test/tests/test_validation_results.py`
- Create: `tests/fixtures/backend_results.json` and a test in `tests/test_validation_report.py` that loads it
- Modify: `templates/verify_fix_live_template.py`, `.claude/skills/qa-validation-in-dev/SKILL.md`, `Backend_Test/.claude/skills/backend-validation-in-dev/SKILL.md`, `README.md`

**Interfaces:**
- Produces: `write_results(path, *, ticket_key, ticket_title, stage, build, date, acs, findings=(), probes=(), mr_url="")` writing the Task 1 JSON shape with `app="backend"`, `tested_on="API"`.

- [ ] Step 1: backend test asserts the written keys and `app == "backend"`; frontend test loads the fixture with `ValidationReport.load`.
- [ ] Step 2: run → fail; implement; run → pass.
- [ ] Step 3: template uses `launch_browser`, `capture_finding`, writes `results.json`; skills get the new final step and the corrected env var names; README "Validation reports" section.
- [ ] Step 4: full suite `pytest -q -m "not live"` (UI) and `cd Backend_Test && pytest -q`.
- [ ] Step 5: commit `MES-000: Backend results writer, template and skill updates`.

### Task 6: Live first use on MES-3535 (staging)

- [ ] Re-run the MES-3535 WhatsApp audio + caption split check on staging with the new template (Google Chrome, video).
- [ ] Build `results.json`, run the CLI in draft mode, show the draft to the user.
- [ ] On approval, `--post`; open the comment and confirm images and video render inline.
