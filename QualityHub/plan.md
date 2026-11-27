# Build: Slack-First On-Demand Non-Regression Testing Platform

> **Status (30 Oct 2026):** proof of concept done on the frontend messaging canary (Web, staging). One live run was started from Slack and cancelled on purpose. See [12. POC status and next steps](#12-poc-status-and-next-steps).

## Objective

Build an on-demand test execution system that allows engineering teams to request non-regression, smoke or targeted test runs directly from Slack.

The system must support multiple teams, applications, platforms and functional test areas. It must reuse existing test automation repositories, frameworks and CI infrastructure wherever possible.

**Important:** Do not build a new test automation framework. Build an orchestration layer that discovers, validates, queues, triggers and tracks existing automated test suites.

Start by inspecting the existing repository and architecture. Understand the current stack, integrations, automation execution mechanisms and reusable components before making implementation decisions. Do not replace existing working components unnecessarily.

---

## 1. User workflow in Slack

Create a dedicated Slack channel for requests, for example `#on-demand-testing`.

Users should be able to start a request using:

`/run-tests`

The command should open a Slack Block Kit modal containing the following fields:

1. **Team**
   - Select the engineering team.
   - Examples: Messaging, Calls, Routing, Analytics.
   - Teams must come from configuration or the database, not hardcoded UI values.

2. **Application**
   - Dynamically show applications supported by the selected team.
   - An application must map to its relevant repository and automation configuration.

3. **Platform**
   - Multi-select checkboxes:
     - Web
     - Mobile
     - Desktop
   - Only show platforms supported by the selected application.
   - Allow multiple platforms in one request.

4. **Functional areas / test suites**
   - Dynamically show available suites based on the selected team, application and platform.
   - Examples:
     - Messaging
     - WhatsApp
     - WhatsApp Templates
     - Calls
     - Routing
     - Analytics
   - Allow multiple selections.
   - Do not expose suites that are not configured or available.

5. **Environment**
   - Staging (default).
   - Production.
   - Production execution must have configurable permissions and safety checks.

6. **Test type**
   - Full non-regression
   - Smoke
   - Targeted

7. **Submit**
   - Validate the selection.
   - Display a confirmation or validation error where appropriate.

The modal must be easy to extend when new teams, applications, platforms or suites are added.

---

## 2. Slack request tracking and threads

Every submitted request must have a unique ID, for example `QH-1027`.

After submission:

- Create one parent Slack message in the request channel.
- Mention the person who submitted the request using their Slack user ID.
- Include the request ID and all selected configuration details.
- Show the current status and queue position.
- Store the Slack channel ID and parent message timestamp (`ts`) in the database.
- Retrieve and store the message permalink using Slack's `chat.getPermalink`.

**Critical requirement: All updates and results for a request must remain in the original Slack message thread.**

Use the original parent message timestamp as `thread_ts` for every reply.

Thread lifecycle:

1. Request accepted and queued.
2. Queue position or waiting status.
3. Execution started.
4. Platform-level progress updates when useful.
5. Final result, including passed/failed/skipped counts and report links.

Mention the original requester when:
- Execution starts.
- Execution completes or fails.

Avoid mentioning the requester for every small progress update to prevent notification spam.

Use `chat.update` to keep the parent message's summary/status current, and threaded `chat.postMessage` replies for important milestones and final results.

The requester should be able to click the Slack notification or stored permalink to return to the correct request thread.

Do not create separate channel-level messages for individual execution updates.

---

## 3. Queue management and concurrent execution

The backend must own and manage the execution queue. Slack must never act as the queue or execution engine.

Requirements:

- Persist all requests and jobs in PostgreSQL.
- Support multiple users submitting requests simultaneously.
- Generate unique request IDs.
- Maintain request and job status.
- Prevent duplicate processing.
- Support configurable execution concurrency.
- Use separate resource pools for Web, Mobile and Desktop.
- Allow different concurrency limits per platform, based on available runners and devices.
- Do not start a job when its required execution capacity is unavailable.
- Keep jobs queued until capacity becomes available.
- Use FIFO ordering initially.
- Design the scheduler so team-level concurrency limits and fair scheduling can be added later.
- Allow cancellation of queued requests.
- Support running-job cancellation only where the underlying runner supports it.
- Implement bounded retries for transient infrastructure failures.
- Ensure one failed platform does not prevent other selected platforms from executing.

Example:

A user requests Web + Mobile + Desktop.

The system creates one parent execution and three independent child jobs:

- Web job
- Mobile job
- Desktop job

Each job can start independently when its respective resource pool has capacity.

The parent execution is marked complete only when all child jobs reach a terminal state.

Do not assume a fixed number of runners. Make concurrency configurable.

---

## 4. Execution status model

Support the following states:

**Parent request:**
- Queued
- Running
- Passed
- Failed
- Partially Passed
- Cancelled

**Individual platform jobs:**
- Queued
- Running
- Passed
- Failed
- Cancelled
- Skipped
- Not Configured

A missing or unavailable test suite must never be reported as Passed. Report it explicitly as Not Configured or Skipped, with a reason.

The parent execution should aggregate the results from all child jobs.

---

## 5. Reuse existing automation

Build execution adapters that integrate with the existing automation infrastructure.

Potential integrations include:

- Web: Playwright and Cypress.
- Mobile: Maestro and Appium.
- Desktop: existing desktop automation, if available.
- CI execution: existing GitLab pipelines and runners.

First inspect the available repositories and current execution mechanisms.

For each configured suite, store the information required to trigger the existing automation, such as:

- Repository/project identifier.
- Pipeline or workflow identifier.
- Approved suite identifier.
- Platform.
- Environment.
- Required runner/resource pool.
- Supported test types.
- Execution parameters.

The orchestrator must trigger only approved, configured suites.

Do not allow Slack users to supply arbitrary shell commands, scripts, repository URLs or unrestricted CI variables.

Keep the adapters independent so a new automation framework can be integrated without changing the Slack workflow or queue manager.

---

## 6. Backend architecture

Keep the architecture modular:

### Slack integration
- Handle slash commands.
- Build and submit Block Kit modals.
- Handle Slack interactions.
- Post and update threaded messages.
- Validate Slack request signatures.
- Acknowledge Slack requests quickly and process execution asynchronously.

### Request API
- Validate submitted selections.
- Resolve team/application/platform/suite configuration.
- Create parent execution records and child jobs.
- Return request IDs and status.

### Test orchestrator
- Own execution lifecycle.
- Resolve approved suites.
- Coordinate child jobs.
- Aggregate execution results.

### Queue manager
- Persist queued work.
- Manage concurrency and resource pools.
- Dispatch eligible jobs.
- Handle retries and cancellation.

### Execution adapters
- Trigger existing Web, Mobile and Desktop automation.
- Integrate with existing GitLab pipelines/runners.
- Collect execution results, logs and artifact links.

### Result processor
- Normalize test results across frameworks.
- Update database records.
- Calculate parent execution summaries.
- Publish updates to the original Slack thread.

Prefer the existing backend technology and conventions where possible. If there is already a FastAPI backend, extend it rather than introducing another backend service without a clear reason.

---

## 7. Database design

Use PostgreSQL if it is already available in the project.

Design appropriate tables/entities for:

- Teams
- Applications
- Repositories
- Platforms
- Functional areas
- Test suites
- Suite/platform mappings
- Execution requests
- Execution jobs
- Execution results
- Runner/resource pools
- Execution history

An execution request should store:

- Unique request ID.
- Requester Slack user ID.
- Team/application.
- Selected platforms.
- Selected suites.
- Environment.
- Test type.
- Overall status.
- Created/started/completed timestamps.
- Slack channel ID.
- Slack parent message timestamp (`ts`).
- Slack permalink.

An execution job should store:

- Parent request ID.
- Platform.
- Suite identifier.
- Status.
- CI pipeline/job identifier.
- Retry count.
- Start/completion timestamps.
- Result summary.
- Logs and artifact/report URLs.
- Failure reason.

Use database transactions and appropriate constraints to prevent duplicate execution and inconsistent parent/child states.

---

## 8. Results in Slack

The final threaded response should be clear and easy to understand.

Example:

`@requester Your on-demand test execution QH-1027 has completed.`

| Platform | Passed | Failed | Skipped | Status |
|---|---:|---:|---:|---|
| Web | 28 | 1 | 0 | Failed |
| Mobile | 25 | 0 | 0 | Passed |
| Desktop | 0 | 0 | 0 | Not Configured |

**Overall result:** Partially Passed

Include:
- Total passed/failed/skipped tests.
- Failed test names or a concise failure summary.
- Environment.
- Execution duration.
- Links to CI pipeline and test reports/artifacts.
- Request ID.

The result must be posted as a reply in the original request thread.

---

## 9. Security and reliability

Implement:

- Slack signature verification.
- Slack user identity tracking.
- Role/permission checks for production runs.
- Approved suite configuration.
- Secure handling of CI credentials and secrets.
- No secrets in Slack messages or application logs.
- Idempotent request submission and job dispatch.
- Database-backed execution state.
- Error handling for Slack API and CI failures.
- Timeouts and bounded retries.
- Structured logs with request ID and job ID for traceability.

Do not rely on an in-memory queue as the source of truth.

---

## 10. Scope for the first release

Build a working MVP with:

1. Slack `/run-tests` command.
2. Dynamic Block Kit request modal.
3. Configurable teams, applications, platforms and suites.
4. PostgreSQL-backed request and job persistence.
5. Queue manager with configurable concurrency.
6. Independent platform jobs.
7. Integration with at least one existing automation pipeline end-to-end.
8. Slack parent message and threaded lifecycle updates.
9. Requester mentions on execution start and completion.
10. Aggregated results with CI/report links.
11. Cancellation of queued requests.
12. Basic automated tests for the orchestration and queue logic.

Do not build a separate frontend overview for the MVP. Slack is the primary interface.

Keep the backend API independent of Slack so a web UI, API client or other trigger can be added later without redesigning the execution engine.

Avoid unnecessary infrastructure such as Redis, Celery or additional services unless the existing architecture or measured workload justifies them. Prefer the simplest reliable implementation.

---

## 11. Implementation approach

Before coding:

1. Inspect the existing project structure and identify reusable components.
2. Identify existing automation repositories and how their pipelines are triggered.
3. Identify the current database and migration approach.
4. Identify existing Slack integrations, if any.
5. Document the proposed architecture and any assumptions.
6. Identify any missing information that genuinely blocks implementation.

Then implement incrementally:

**Phase 1:** Configuration model, database schema and migrations.

**Phase 2:** Request API, validation and execution lifecycle.

**Phase 3:** Persistent queue manager, concurrency and child-job dispatch.

**Phase 4:** Slack command, modal and request-thread creation.

**Phase 5:** First real automation adapter and end-to-end execution.

**Phase 6:** Threaded progress updates, result aggregation and report links.

**Phase 7:** Tests, error handling, security and documentation.

For each phase:
- Implement working code, not just pseudocode.
- Add relevant automated tests.
- Follow existing project conventions.
- Keep changes focused and reviewable.
- Update documentation.
- Do not silently replace or break existing functionality.

## Definition of Done

A user can open Slack, run `/run-tests`, select a team, application, platforms, functional areas, environment and test type, then submit.

The system creates a uniquely identifiable request, queues the work, dispatches the appropriate existing automation jobs when capacity is available, tracks their execution, aggregates their results and publishes all updates in the original Slack thread.

The requester receives a Slack mention when execution starts and when the final result is available, with a direct route back to the correct thread.

The system must support multiple simultaneous requests without losing, duplicating or mixing their execution states.

**Slack MOCK**

![Slack1](image.png)
![Slack2](image-1.png)
![How it would look in Slack](image-2.png)
![Every request gets its own Slack thread](image-3.png)
![slack example of test result post in thread msg](image-4.png)
---

## 12. POC status and next steps

### What the POC proved (30 Oct 2026)

Code: `on-demand-testing/` (FastAPI + SQLite, 43 automated tests, not in git yet).

| Spec item | POC | Notes |
|---|---|---|
| Request form in Slack | ✅ Partly | Form is a channel message with a start link, not a `/run-tests` modal yet (needs Slack Interactivity URL + signing secret). |
| Unique request ID (`QH-1001`) | ✅ | |
| One parent message, all updates in its thread | ✅ | Parent is updated in place; replies use `thread_ts`. |
| Mention requester on start and finish | ✅ | |
| Queue saved in a database, one run at a time for Web | ✅ | SQLite for now; PostgreSQL when hosted. |
| Cancel request | ✅ | Requester only. Queued: removed. Running: process or pipeline stopped. Tested live. |
| Result never "Passed" when nothing ran | ✅ | Missing results are reported as Failed with the reason. |
| Real counts + per-area table + report link | ✅ Unit-tested | Read from the canary's own `history/index.json`; not yet seen on a finished live run. |
| Reuse existing automation | ✅ | Two runners: **local** (canary on this Mac, used for the live POC) and **GitLab** (existing `frontend-canary-run` pipeline, needs a project token). |
| Mobile / Desktop | ❌ | Not configured; must show as "Not Configured", never Passed. |

**Live run:** a request was submitted from Slack, ran the canary's live scenarios locally (8 passed, 1 failed, 2 skipped when it was stopped), and was cancelled from QualityHub. The thread showed accepted → started (with mention) → cancelling → cancelled (with mention).

**Key finding:** the canary CI job has `allow_failure: true`, so a pipeline can be green while scenarios failed. QualityHub must read the job's own results, never the pipeline colour.

### Request form: what to improve

What the form looks like today vs what it should become:

| Today | Problem | Improve to |
|---|---|---|
| "Please configure your test execution." + small "Test request" line | No clear title; reads like a log line | Header block: **🧪 New test request**, one line of help text |
| Dropdowns with one option each, right-aligned next to the label | Looks like a choice but there is none; hard to scan | Modal with stacked `input` blocks; options come from config; hide a field when it has only one value and show it as text |
| Platforms: only "Web" | Mockup shows Web / Mobile / Desktop | Show only configured platforms; add a context line "Mobile and Desktop: not available yet" |
| Functional areas: "Messaging canary" only | Can't pick SMS, WhatsApp, Templates… | List real areas (SMS, MMS, WhatsApp, WhatsApp Templates, Group messages, Overview, Settings Hub) once the canary accepts an approved suite id |
| Label "Test suite" with value "Full non-regression" | Mixes up suite and test type | Rename to **Test type**: Full non-regression / Smoke / Targeted |
| Environment: Staging only | Production not offered | Staging default; Production only for allowed users, with a confirm step |
| Both "Open the start page" link and "Run tests" button | Two ways to do one thing | One **Run tests** button (primary), plus **Cancel** |
| Form message is replaced by the request summary | The form is gone for the next person | `/run-tests` opens a private modal; the channel only gets the request message |
| Request message link says "Pipeline" for local runs | Wrong label | "Log" for local runs, "Pipeline" for GitLab runs |
| No estimate | Requester doesn't know how long to wait | "Usually takes ~25 min" + queue position |

Slack limits to design around: no coloured pills (use emoji + text), no progress bar (text bar `▓▓▓░░ 24/60`), tables as fields or a monospace block, button styles only primary/danger/default.

### Next phases

1. **Form redesign (above)**: first as a message form (no Slack app change needed), then as a `/run-tests` modal.
2. **Put the code in git** and decide where it lives (own repo vs. canary repo).
3. **Slack app setup**: signing secret, `/run-tests` slash command, Interactivity URL (needs admin on the Slack app), then remove the start-link workaround.
4. **GitLab runner live**: project access token (Developer role, `api` scope); run once through the real `frontend-canary-run` pipeline.
5. **Canary changes** (small MR on `main`):
   - area markers + an approved `QH_SUITE` value → functional-area selection
   - JUnit report → failed test names, **Re-run failed tests**
   - progress counts → "24 / 60" in the request message
   - when `QH_REQUEST_ID` is set: skip the canary's own Slack report and overview history
6. **Hosting + PostgreSQL**, dedicated `#on-demand-testing` channel, production permission checks.
7. **Mobile and Desktop adapters** with their owning teams.
8. **Queue board** (one pinned, auto-updated message) once more than one team uses it.
