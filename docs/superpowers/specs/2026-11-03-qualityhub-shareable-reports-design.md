# QualityHub shareable reports: design

Date: 2026-11-03
Status: approved in conversation, waiting for spec review

## Problem

QualityHub reports today are HTML files in a local run folder, served by a local server (`http://127.0.0.1:<port>`).

1. **Results get lost.** When the folder is cleaned up or the server stops, the report is gone.
2. **Reports can't be shared.** A localhost URL only works on the machine that ran the tests.

The report built by hand for the multi-WABA validation, published as a claude.ai artifact, is the target look. It has summary tiles, a verdict, one row per scenario with expected vs actual, evidence inline, and pending and not-run cases shown.

## Goals

- Every QualityHub run produces one self-contained report in the new format.
- Runs started from Slack or CI are published to GitLab Pages at a stable, private URL and kept forever.
- Runs started from Claude Code can also be published as a claude.ai artifact, with Claude's verdict and notes.
- Storage stays small: no traces for passed tests, and no duplicate bundles on Pages.

## Non-goals

- A root index page listing all runs. QualityHub `/runs` and the Slack thread already list them.
- Calling the Claude API from QualityHub or CI. Claude notes are written only when a person runs Claude Code.
- Changing how the canary runs tests or decides pass/fail.

## Decisions (user, 2026-11-03)

| Topic | Decision |
|---|---|
| Scope | Both: the new format is QualityHub's standard report, and Claude Code runs can also publish it as an artifact |
| Hosting for Slack/CI runs | GitLab Pages on the canary project, private (project members only) |
| Judgement text | Auto fields from the run, plus optional Claude notes when run from Claude Code |
| Traces | Only for failed tests, kept 30 days as CI job artifacts, not on Pages |
| Kept forever on Pages | `index.html`, screenshots, videos |

## Measured sizes (2026-11-03 runs)

| File type | Per test |
|---|---|
| Video (`.webm`) | about 0.6 MB |
| Screenshot | about 0.2 MB |
| Trace (`.zip`) | about 16-21 MB, failed tests only |
| `download.zip` | a full copy of the run folder, about 18 MB per run |

Without traces and `download.zip`, a ticket run is about 3-5 MB and a full 53-test run is about 35-45 MB.

## Architecture

```
canary run (pytest + Playwright)
   │  results, screenshots, videos, trace only if failed
   ▼
QualityHub report builder (qualityhub/src/ondemand/report.py)
   │  inputs: run results + catalog + expectations.yaml + request details
   │          + DEVELOPER DETAILS + notes.json (optional)
   ▼
report/  →  index.html  img/  vid/
   │
   ├─ Slack / CI run   → GitLab Pages  …/runs/<QH id>/   (expire_in: never, private)
   │                      failed traces → CI job artifacts (expire_in: 30 days)
   │                      Slack final reply links the Pages URL
   │
   └─ Claude Code run  → Claude writes notes.json → rebuild → publish as claude.ai artifact
                         (and to Pages as well, if the run went through CI)
```

There is one builder and one output format. Pages and the claude.ai artifact are always built from the same `report/` folder.

## Components

### 1. `qualityhub/expectations.yaml` (new)

- Maps each scenario name to one short "Expected" line, for example: `send_whatsapp_document: "PDF sends and shows delivered (double tick)."`
- It lives next to `catalog.yaml`, so canary scenario code does not change.
- A scenario that is missing from the file shows no "Expected" box.
- A unit test lists the scenarios in the canary that have no line, so gaps are visible.

### 2. `notes.json` (optional, in the run folder)

Claude writes this file when a run is started from Claude Code. Shape:

```json
{
  "verdict": {"summary": "text", "points": ["text"]},
  "scenarios": {
    "<scenario name>": {
      "actual": "text",
      "classification": "product-bug | test-bug | requirement-gap | risk | none",
      "note": "text"
    }
  },
  "manual_checks": [
    {"id": "MW-13", "name": "text", "status": "pass | fail | pending | not-run | in-progress",
     "expected": "text", "actual": "text", "evidence": ["img/<file>.png"]}
  ],
  "observations": ["text"]
}
```

Rules:

- **Pass/fail always comes from the test results.** Tile counts and status badges use the run's results only. A note can explain a disagreement (for example "delivered, but the test failed on a canary click race"), but never changes the status.
- `manual_checks` rows are shown with a **"Manual check"** label and counted separately from automated results.
- If the file is missing or invalid, the report is built without it. The verdict, classification and observations sections are omitted, never shown empty. An invalid file is logged as a warning.

### 3. Report builder (`qualityhub/src/ondemand/report.py`)

- Replaces the current `rebrand()` re-skin of the canary HTML.
- Output: `report/index.html`, `report/img/`, `report/vid/`.
- Layout as in the multi-WABA artifact:
  - top bar
  - request details
  - summary tiles
  - verdict (only with notes)
  - status filter chips
  - one accordion row per scenario with Expected / Actual / Classification, DEVELOPER DETAILS for failed checks, and evidence cards
  - observations (only with notes)
  - footer
- Light and dark theme through CSS tokens. Works at phone width. Inline CSS and JS, no external scripts.
- Failed traces are linked to the CI job artifact URL with an "available until <date>" label. In local runs they link to the local file.
- Masking: phone numbers and Twilio SIDs in report text show the last 4 characters only. Screenshots are not changed.
- The existing `/report` route serves the new `index.html`, so old links keep working.
- `download.zip` and passed-test traces are never copied into `report/`.

### 4. CI and GitLab Pages (`.gitlab-ci.yml`)

- The canary job builds `report/` after the tests.
- A `pages` job publishes `report/` with `pages.path_prefix: "runs/$QH_ID"` and `expire_in: never` (parallel deployments).
- Failed-test trace zips are job `artifacts` with `expire_in: 30 days`.
- The Slack final reply links `…/runs/<QH id>/`. Local and Claude Code runs keep their current links.

### 5. Claude Code flow

1. Run the tests through QualityHub (local runner or CI).
2. Claude writes `notes.json` in the run folder.
3. Rebuild the report.
4. Publish `report/` with the Artifact tool (`files` for `img/` and `vid/`), and give the user the link.

Nothing is posted to Slack, Jira or GitLab without the user's approval.

## Prerequisites

1. **Enable Pages:** a `repository-mgmt` MR adding `pages_access_level = "private"` to `qa/frontend_messaging_canary.tf`, reviewed by SRE. Many projects using the same module already set it.
2. **Parallel deployments** need GitLab Premium or higher. Confirm the plan in the same SRE MR.
3. **QualityHub via CI:** `GITLAB_TOKEN` in the QualityHub `.env` (already on the QualityHub to-do list).

## Error handling

| Case | Behaviour |
|---|---|
| `notes.json` missing | Report is built without verdict, classification and observations |
| `notes.json` invalid | Same as missing, plus a warning in the run log |
| Scenario missing from `expectations.yaml` | No "Expected" box for that row |
| Video or screenshot missing | Evidence card is left out for that row |
| Pages job fails | CI job fails visibly. The Slack reply links the CI job instead of Pages |
| Trace artifact expired | The link stays, and the label shows the expiry date has passed |

## Testing

Unit tests (`qualityhub/tests`):

- builder output with and without `notes.json`
- invalid `notes.json` is ignored with a warning
- notes cannot change pass/fail counts or badges
- manual checks are labelled and counted separately
- masking of phone numbers and SIDs
- `download.zip` and passed-test traces are excluded from `report/`
- the missing-"Expected" check lists uncovered scenarios

Live checks (evidence goes in the MR, backend and frontend):

- one CI run on a branch: open the Pages URL logged in as a project member, and check it is refused when logged out
- one Claude Code run published as a claude.ai artifact
- check the report in light and dark theme and at phone width

## Later parts (user chose "C", 2026-11-03)

This spec is part 1: the shared report kit, with QualityHub as its first user. The builder and the Pages publisher are generic, with one folder per producer: `runs/QH-…`, `canary/<run>`, `validation/<TICKET>/<run>`, `cdo/<TICKET>/<run>`. Each later part is its own spec and MR:

| Part | Producer | Today |
|---|---|---|
| 2 | QA workflow validation (`validation_report.py` → `jira_report.py`) | Jira comment only. Keep the comment and add a link to the full report |
| 3 | Ticket CI (`ticket-run`) | CI artifacts, 7 days |
| 4 | CDO agent (`cdo_agent/validation.py`, `localrun.py`) | Local `state/` folder |
| 5 | Scheduled canary report + 15-day overview (`html_report.py`, `history_store.py`) | **On hold:** the user is building their own mockups. Decide after their hand-off. Do not touch these files before then |

Finding: `.gitlab-ci.yml` already has a `pages` job for the scheduled canary's `history/`, and its comment says Pages was "private" on 2026-09-28. The API on 2026-11-03 returns `pages_access_level: disabled`, probably reset by Terraform. The existing overview on Pages is likely down. The prerequisite `repository-mgmt` MR fixes both.

## Rollout

1. SRE MR to enable private Pages, and the Premium check.
2. Builder, `expectations.yaml` and unit tests (the local report already uses the new format).
3. CI `pages` job and the Slack link change.
4. Claude Code flow documented in the QualityHub README.
