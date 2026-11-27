# QualityHub Report Format Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace QualityHub's re-skinned canary report with its own self-contained report (`report/index.html` + `img/` + `vid/`) in the format of the multi-WABA Claude report.

**Architecture:** The canary saves each run's per-scenario results as data (`results.json`) next to its `report.html`. QualityHub reads that file, plus `expectations.yaml` and an optional `notes.json`, and builds `report/` inside the run's history folder. Runs that have no `results.json` (older runs) keep the current `rebrand()` page.

**Tech Stack:** Python 3, pytest, FastAPI (existing QualityHub app), PyYAML (already used by `catalog.py`), plain HTML/CSS/JS with no external scripts.

## Global Constraints

- Spec: `docs/superpowers/specs/2026-11-03-qualityhub-shareable-reports-design.md`. This plan is rollout step 2 only. No Pages, no CI changes, no `.gitlab-ci.yml` edits.
- `history_store.py`: data-only change (write `results.json`). No change to the canary report's look (user, 2026-11-03: "A looks good").
- Do not touch `html_report.py` or `runner.py`.
- Pass/fail comes only from the test results. `notes.json` never changes counts or badges.
- Masking in report text: phone numbers and Twilio SIDs show the last 4 characters only. Screenshots are not changed.
- `download.zip` is never copied into `report/`. Traces are linked, never copied, and exist only for failed tests.
- MR code comments: one short line, only for a non-obvious "why", no ticket keys.
- Commits: `MES-000 <summary>`; MR title uses MES-000 only.

---

### Task 1: Canary saves `results.json` per run

**Files:**
- Modify: `src/frontend_test/history_store.py` (`record_run`, after `write_html_report`)
- Test: `tests/test_history_store.py`

**Interfaces:**
- Produces: `history/<run_id>/results.json`. It is a JSON list with one object per result: every `ScenarioResult` field (`asdict`), with `screenshot_path`, `video_path` and `trace_path` reduced to basenames in the run folder (or null), plus `category` (the key from `group_results_by_category`), `category_description` (`_category_description(category)`) and `developer_details` (`_developer_details_text(r)` for failed results, else null).

- [ ] Step 1: Write a failing test `test_record_run_writes_results_json_with_run_folder_file_names`. It records one passed and one failed result with a screenshot, video and trace, then asserts the file exists, has 2 entries, has basenames that exist in the run folder, has `category` set, and has `developer_details` only on the failed result.
- [ ] Step 2: Run `pytest tests/test_history_store.py -k results_json -v` and expect FAIL (no file).
- [ ] Step 3: Implement the change: in `record_run`, after `write_html_report`, call `_write_results_json(rewritten_results, run_dir)`.
- [ ] Step 4: Run `pytest tests/test_history_store.py -v` and expect all PASS.
- [ ] Step 5: Commit `MES-000 Save each canary run's results as results.json`.

### Task 2: Report builder

**Files:**
- Create: `qualityhub/src/ondemand/report_builder.py`
- Create: `qualityhub/src/ondemand/report_page.py` (HTML/CSS template only)
- Test: `qualityhub/tests/test_report_builder.py`

**Interfaces:**
- `mask(text: str) -> str`: `+15550001008` becomes `…3209`, and `AC6e55…1410` (34 characters) becomes `AC…1410`. The same applies to `SM`, `MM`, `ME` and `XE` SIDs.
- `load_notes(path: Path) -> dict | None`: returns None if the file is missing or invalid, and logs a warning if invalid.
- `build_report(run_dir: Path, meta: ReportMeta, expectations: dict[str, str], files_url: str | None) -> Path | None`: writes `run_dir/report/index.html` and copies screenshots into `img/` and videos into `vid/`. Returns the index path, or None when `results.json` is missing.
- `ReportMeta` dataclass: `public_id: str`, `subtitle: str`, `details: list[str]`, `status_url: str | None`, `generated_at: str`, `duration_seconds: int | None`.

Tests (write first, watch them fail, then implement):
- `test_builds_index_with_one_row_per_scenario_and_copies_media`
- `test_counts_and_badges_come_from_results_not_notes`: notes say "pass" for a failed scenario, and the badge is still Failed.
- `test_without_notes_no_verdict_classification_or_observations`
- `test_invalid_notes_ignored_with_warning` (uses `caplog`)
- `test_manual_checks_labelled_and_counted_separately`
- `test_masks_phone_numbers_and_sids_in_text`
- `test_download_zip_and_traces_are_not_copied`
- `test_failed_trace_links_to_playwright_viewer`
- `test_expected_line_shown_only_when_known`
- `test_returns_none_without_results_json`

Commit: `MES-000 Build QualityHub's own report from results.json`.

### Task 3: `expectations.yaml` and its coverage check

**Files:**
- Create: `qualityhub/expectations.yaml`
- Create: `qualityhub/src/ondemand/expectations.py` (`load_expectations(path) -> dict[str, str]`, `missing_expectations(scenario_names, expectations) -> list[str]`)
- Test: `qualityhub/tests/test_expectations.py`

Content: one short "Expected" line for each live WhatsApp scenario name and the main SMS/MMS send scenarios. The test `test_lists_scenarios_without_an_expected_line` checks `missing_expectations`. `test_expectations_file_loads` checks the real file is a non-empty `str -> str` map.

Commit: `MES-000 Add expected lines for canary scenarios`.

### Task 4: Wire the builder into the local runner

**Files:**
- Modify: `qualityhub/src/ondemand/runners.py` (`LocalRunner.report_path`)
- Test: `qualityhub/tests/test_report.py`

Behaviour: if `history/<run>/results.json` exists, build `report/` (rebuilt when `results.json`, `notes.json` or the details change) and return `"{run_id}/history/{run}/report/index.html"`. Otherwise keep the current `rebrand()` path. The `/report/{run_id}` route is unchanged.

Tests:
- `test_report_route_serves_the_new_report_when_results_json_exists`
- The existing rebrand tests stay green (the fallback for older runs).

Commit: `MES-000 Serve the new QualityHub report for runs with results.json`.

### Task 5: Verify with real runs and document

- Run the canary unit tests and the QualityHub tests (full suite, no `.env` in the worktree).
- Build reports from two real run folders, one passed and one failed. Check the page in a browser: light and dark theme, phone width, video plays, trace link opens.
- README: add a short "Report" section covering `results.json`, `expectations.yaml`, `notes.json` and the Claude Code publish flow.
- Local Qodo review, then the walkthrough doc, the MR description draft, and the user's ok before pushing.
