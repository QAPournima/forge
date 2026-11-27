# Frontend_Test

Playwright E2E regression canary for QualityHub Storefront (aw-web) messaging —
SMS, MMS, WhatsApp, group messages — including error/edge cases (delivery
failed, carrier rejections, oversized attachments, the WhatsApp
audio+caption split from MES-3535, etc.). Drives the real UI against real
staging, so it catches regressions that live purely in frontend code and
would never trip a backend-only check.

Companion to the backend `messaging-canary` in `messaging-observability`
(`example/group/tooling`), which proves the messaging *backend* works by calling
its API directly.

Full architecture/plan: `../Frontend_Test-architecture.html`.

## What this is actually for

There's no dedicated QA window for Messaging frontend work, so this suite is
built into the dev workflow itself as a personal validation gate, not a
separately-run QA artifact:

1. Understand the issue, propose a fix, review it, get an explicit go/no-go.
2. **Local validation** — unit tests + this suite's Playwright scenarios run
   against the local dev server, before an MR exists.
3. MR created only after local validation passes.
4. **Preview validation** — same scenarios rerun against the MR's preview URL.
5. Ready for human review once preview validation passes.
6. **Post-merge validation** — once merged and staging has actually deployed
   it, the same scenarios run once more against real staging.

All three validation passes are run manually today (Playwright driven by
hand, not wired into CI) and currently only cover messaging workflows in and
around Storefront — expanding to Settings Hub and Overview as work starts
touching those apps. See `.claude/skills/qa-validation-in-dev/SKILL.md` for
the concrete steps, and `.claude/skills/ticket-regression-suite/SKILL.md` for
deciding whether a given ticket's edge cases are worth adding as a permanent
scenario here (vs. a one-off throwaway check).

## Using this repo during development (steps 2, 4, 6 above)

This repo *is* the Playwright suite referenced in steps 2/4/6 — it's not a
separate QA tool, it runs from your own machine as part of working the
ticket. Per ticket:

1. **One-time setup**, if you haven't already — see Setup below (venv,
   `pip install`, `playwright install chrome chromium`, `ffmpeg`, `.env` with agent
   credentials). Skip if already done on this machine.
2. **Decide the shape of the check** — a one-off script proving this
   specific fix (most tickets), or a permanent addition to this suite's
   scenarios (recurring/high-risk paths). See
   `.claude/skills/ticket-regression-suite/SKILL.md` for that call.
3. **Write or reuse a script** for the repro steps. Don't start from a blank
   file — copy `templates/verify_fix_live_template.py` and adjust the login
   account, the repro actions, and the specific assertion (the literal
   symptom the fix removes, not just "no crash").
4. **Step 2, local validation** — point the script at the local dev server,
   run it, confirm the video + screenshot actually show the fix working.
5. **Step 4, preview validation** — once the MR pipeline passes and a
   preview URL exists, rerun the *exact same script* against that URL
   instead of localhost. Same script, different target.
6. **Step 6, post-merge validation** — once merged and the staging deploy
   job for that commit has actually succeeded (not just "merged"), rerun the
   same script once more against real staging.

Full detail on each of these (including how to safely find/validate the
preview URL) is in `.claude/skills/qa-validation-in-dev/SKILL.md` — the list
above is the short version.

## How video evidence gets into the MR

The video from step 2 (local validation) is what backs up the fix in the MR
— but it isn't wired into CI to attach itself. The flow is a tool-assisted
upload, not a silent automation:

1. After local validation passes and the video/screenshot confirm the fix,
   they're uploaded to GitLab (`POST /projects/:id/uploads`), which returns
   the markdown to embed them.
2. That markdown is drafted directly into the MR description (or a comment
   on an existing MR) — but never posted automatically. The exact text is
   shown first, and only posted after explicit go-ahead, same rule as any
   other team-visible content this workflow produces.
3. Net effect: by the time the MR is ready for human review, the evidence is
   already sitting in the description/thread — the reviewer doesn't have to
   ask "does this actually work" or wait for a separate demo.

The preview-validation (step 4) and post-merge-validation (step 6) evidence
follows the same upload-then-confirm pattern, typically added as follow-up
comments on the same MR once each rerun finishes.

## Automating steps 4 and 6 (opt-in, off by default)

**Status: built, not yet wired up or live-validated** — the pieces exist
(`src/frontend_test/jira_client.py`, the skill's "Automated mode"
section, the env vars below) but nothing calls this code yet, and it
hasn't been proven against a real Jira comment. Full design in
`docs/superpowers/specs/2026-09-24-preview-postmerge-automation-design.md`,
implementation plan in
`docs/superpowers/plans/2026-09-24-preview-postmerge-automation.md`. See
`.claude/skills/qa-validation-in-dev/SKILL.md`'s "Automated mode" section
for the concrete steps.

Steps 4 and 6 above (preview and post-merge validation) will get an optional
automated assist: once a dev sets `CANARY_AUTO_RERUN=1` in their own `.env`,
invoking the skill for either step finds the target, reruns the script,
uploads evidence to the GitLab MR *and* the ticket's Jira comment (real
screenshot + video attachment, not just a link — falling back to a link only
if Jira itself rejects the upload), and optionally DMs the dev a Slack
self-note. Nothing changes for anyone who doesn't set the flag — the manual
flow described above stays exactly as-is. This never posts to the team
`#eng-mes-aiqa-test` channel; that channel stays scoped to this repo's
separate, always-on scheduled pipeline run (see `.gitlab-ci.yml`), not this
per-ticket dev workflow.

## Design note: no cross-repo runtime dependency

This project does not import code from `messaging-observability`,
`hydra/apps/aw-testing`, or `aiqa-messaging-test` at runtime. Where a pattern
from one of those repos is reused (login/onboarding flow, the ping/pong
marker protocol, the streak-based failure taxonomy), the logic is ported and
owned here, not imported as a dependency — so a change in those repos can
never silently break this one. See each module's docstring for what it was
ported from and when.

## Credentials

Never in this repo, ever. Copy `.env.example` to `.env` (gitignored) and fill
in the real email/password for each agent referenced in `targets.py`, keyed
by agent ID: `AGENT_<id>_EMAIL` / `AGENT_<id>_PASSWORD`. `credentials.py`
loads these at runtime via `get_agent_account(agent_id, label)` and raises a
clear error naming the exact missing env vars if they're not set — it will
not silently proceed with an empty credential.

Optional overrides, also read from `.env`:
- `CANARY_HISTORY_DIR` — where a real run's overview/history gets written
  (defaults to `./history`, gitignored).
- `SLACK_BOT_TOKEN` **and** `SLACK_CHANNEL` — post-run Slack summary, posted
  to whichever channel `SLACK_CHANNEL` names (there is no built-in default
  channel — both must be set). If either is unset, posting is silently
  skipped entirely, not attempted against a fallback channel.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 -m playwright install chrome chromium
cp .env.example .env   # fill in agent emails/passwords
```

Real Google Chrome is what `runner.launch_browser()` tries first (`channel="chrome"`) — but it falls back to bundled Chromium if Chrome fails to launch, so both need to actually be installed, not just Chrome. Installing only `chrome` leaves that fallback with no executable to fall back to.

Also install `ffmpeg` on PATH (e.g. `brew install ffmpeg` on macOS) and confirm with `ffmpeg -version`. It's not a Python dependency, so `pip install` won't catch a missing install: without it, `runner._fix_video_duration`'s remux step (see "Failure artifacts" below) silently does nothing and every recorded video keeps showing 0:00 / non-seekable, exactly the bug it exists to fix.

## Scenario sets — one login per group, not per scenario

Storefront shows a full onboarding flow (language, microphone, location,
tutorial modal) after every fresh login. Logging in once per scenario would
pay that cost N times for N scenarios. Instead, `runner.py` groups scenarios
into `ScenarioSet`s that share one agent account: one login/session-restore,
one onboarding pass, then every scenario in that set runs sequentially in the
same browser context. Sets are typically split by channel/account (e.g. an
SMS set under an SMS agent, a WhatsApp set under a WhatsApp agent), since
different channels usually need different line/account setups anyway.

A saved session (`.session-state/<account-label>.json`, gitignored) can be
reused across repeated runs too — if it's still valid, login and onboarding
are skipped entirely on the next run, not just batched within one run. This
only applies to direct `runner`/`ScenarioSet` callers that use the default
`session_state_dir` (e.g. `templates/verify_fix_live_template.py`), **not**
to this project's own `test_*_live.py` pytest suite: every one of those
tests points `session_state_dir` at pytest's own `tmp_path` instead, so each
pytest invocation logs in and onboards fresh, deliberately, for hermetic
test isolation between runs.

## What a real run produces

`tests/conftest.py`'s `pytest_sessionfinish` hook is what turns a plain
`pytest` invocation into a real, durable run (as long as at least one real
scenario executed — an all-skipped session, e.g. no credentials set,
intentionally writes nothing):

- **`history/overview.html`** — a dark-theme overview: KPI tiles, a
  15-day stability history chart, per-suite pass/fail breakdown, and a
  table of every run in the retention window (default 15 days — older
  runs get pruned automatically, artifacts and all).
- **`history/<run_id>/report.html`** — that run's own self-contained
  report: one row per scenario, with Screenshot/Video/Trace/Logs artifact
  cards, an Assertion/Console/Network breakdown (click to expand, not
  always-visible), and a Datadog log-search link scoped around the
  failure's timestamp.
- **`history/<run_id>/download.zip`** — the whole run's report + evidence,
  zipped for easy download/sharing.
- A Slack summary (in whichever channel `SLACK_CHANNEL` names, if both
  `SLACK_BOT_TOKEN` and `SLACK_CHANNEL` are set): one thread per category,
  each scenario's pass/fail line, and that scenario's own screenshot +
  video attached under it. The generated `report.html`/`overview.html`/
  `download.zip` are **not** attached to Slack — they stay in
  `history/`, linked from there rather than duplicated into the channel.

Preview the overview locally with `scripts/serve_history.py` instead of a
bare `python -m http.server` — the stdlib server never implements HTTP Range
requests, which makes Chrome treat every video as a non-seekable stream
(confirmed directly: dragging the scrub bar snaps back to 0). This script
adds real Range support so video playback/seeking works:

```bash
.venv/bin/python scripts/serve_history.py 18901 history
# then open http://127.0.0.1:18901/overview.html
```

## Failure artifacts (per scenario, within one run)

Since this is a UI-focused test suite, a failure is much easier to debug
with visual evidence than with logs alone:

- **One video per set** — Playwright records video at the context level, and
  a set shares one context by design (that's the whole point of the login
  batching above), so there's no clean way to get one video per scenario
  without giving that up. Every `ScenarioResult` in a set points to the same
  shared video file. Recorded as `.webm`; automatically remuxed on capture
  (`runner._fix_video_duration`) so it has a real, seekable duration —
  Playwright's raw output never writes that field back, which otherwise
  makes the video appear stuck at 0:00 everywhere it's viewed.
- **A screenshot per scenario either way, a trace only on failure** — every
  scenario (pass or fail) gets its own screenshot, so a passing run still
  has visual evidence to attach to Slack, not just a failing one. Traces
  stay failure-only: passing scenarios discard their trace chunk
  immediately so the artifacts directory doesn't fill up with noise on
  green runs. A failing scenario additionally gets a `<name>-trace.zip`
  (open with `npx playwright show-trace <path>`, or drag it onto
  trace.playwright.dev, for a full replay — action timeline, DOM snapshots,
  network, console, before/after state) and its screenshot is named
  `<name>-failure.png`, taken at the exact moment of failure, instead of
  the passing path's `<name>-success.png`. Both kinds of screenshots get
  copied into `history/` and can be uploaded to Slack the same way.

## Running tests

```bash
# Unit tests only (no staging login needed):
.venv/bin/python -m pytest tests/test_html_report.py tests/test_history_store.py tests/test_runner.py tests/test_conftest.py -v

# All unit tests, skipping live/staging-dependent ones:
.venv/bin/python -m pytest tests/ -v --ignore-glob='*_live.py'

# Everything, including live tests (skip cleanly if credentials aren't set):
.venv/bin/python -m pytest tests/ -v
```

Bare `python3`/`pytest` on PATH may not have this project's dependencies —
always use the `.venv/bin/python` from Setup above. Live tests
(`test_*_live.py`) skip automatically when the relevant `AGENT_<id>_EMAIL`/
`AGENT_<id>_PASSWORD` aren't set in `.env` — they never fail loudly just
because credentials are missing.

## Skills

`.claude/skills/` has three Claude Code skills this project's own workflow
depends on:

- **`qa-validation-in-dev`** — the local/preview/post-merge validation loop
  described above, as concrete steps.
- **`ticket-regression-suite`** — given a ticket, decide what's worth
  covering beyond the fix itself (edge cases, a regression sweep), and
  whether to promote any of it into this suite permanently.
- **`review-comment-live-verification`** — when an MR reviewer asks a
  product-behavior question a unit test alone can't settle ("what actually
  happens if X fails?"), reproduce it live against real staging and deliver
  video evidence instead of another mocked test or a text explanation.

## Backend_Test (backend sibling)

`Backend_Test/` lives inside this repo as a sibling project (merged
in as a subtree, see MES-000), not a submodule or external dependency — same
discipline, different layer. Where this suite drives the browser against
QualityHub Storefront, `Backend_Test` covers what a browser can't see:
Public API sends, outbound webhooks, carrier callbacks, verified against
real staging with the same local/post-merge validation pattern used above.

See `Backend_Test/README.md` for setup/usage and
`Backend_Test/.claude/skills/backend-validation-in-dev/SKILL.md`
for its own two-stage (local, post-merge) validation workflow.

<!-- MES-5290 dry-run marker: disposable, delete this MR/branch after the automation dry run is confirmed working. -->
