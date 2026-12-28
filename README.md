# FORGE

Open-source agentic engineering platform. From idea to production-ready software.

FORGE turns a requirement into a PRD, tickets, a pull request, QA, a bug fix, and a retest. The Slack commands stay `qualityhub`, `qualityhub validate`, `qualityhub develop`, and `qualityhub specify`.

This repository is private. The FORGE system specification page is kept outside this repo so it can be shared. It belongs to FORGE and describes this repository.

Start a test run from chat. Ask for a ticket or a pull request and FORGE reads that tracker and that Git host, matches the catalog, and runs the tests.

The demo needs no real Jira, GitHub, GitLab, or Azure account. Replace the values in `.env` when you want your own. The same commands keep working.

The app in `forge/` calls the other projects in this repo:

- `src/` and `tests/` are the canary. Playwright checks and the ticket planner live here. `CANARY_DIR` is this repository.
- The developer task lives in `cdo-agent/`. It investigates a bug, drafts the fix, and opens the merge request. Copy `cdo-agent/config/profile.example.yaml` to `config/profile.yaml` and fill in your own tracker and chat ids. Tokens stay in `.env`.
- `native-mobile-flow/` is the phone path: catalog rows, the agent, and the safety check.
- `canary.env.example` lists the canary account variables. Leave them empty for the public shop check.

## Demo

```bash
cd forge
python3.11 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp .env.example .env
```

Leave the demo tokens as they are:

```
QH_CHAT=slack
QH_TRACKER=jira
QH_GIT=github
JIRA_API_TOKEN=dummy-jira-token
GITHUB_TOKEN=dummy-github-token
```

Fill in the Slack values from the next section, then:

```bash
set -a && . ./.env && set +a
export PYTHONPATH=src
.venv/bin/python -m ondemand.cli serve
```

In the channel:

- `qualityhub` opens the non-regression form.
- `qualityhub validate NOR-1042` reads the demo ticket "Public shop visit on amazon.com" and the linked GitHub pull request `example/shop#42`.
- `qualityhub validate https://github.com/example/shop/pull/42` reads the same pair.
- `qualityhub develop NOR-1042` builds that ticket first, opens a local draft merge request, then asks to test it. A failure continues to create bug, fix, and retest.
- `qualityhub specify SPEC-12` reads the demo specification "Public shop visit on amazon.com", writes the PRD and ticket NOR-1042, then opens draft pull request `example/shop#42`. Yes runs QA on that change. A bug is fixed and the loop runs again. Enable auto mode on the start card to run that loop without an approval stop. The same checkbox is on the `qualityhub` form and the `qualityhub validate` form. Leave it off to keep each review.
- Other demo specifications: `SPEC-13` Google flower image, `SPEC-14` Amazon baby walker filtered by price, `SPEC-15` empty cart, `SPEC-16` checkout before payment, `SPEC-17` add a product, `SPEC-19` add a second item, `SPEC-20` leave checkout and keep the cart. Also `SPEC-18` (cart total, HAR-220, pull 43), `SPEC-24` (headphones stay in the cart, LUM-318, pull 44), `SPEC-31` (leave before payment, ATL-77, pull 45). Three specifications can be open at once.
- Up to 3 QA sessions run at once. A fourth waits until one finishes. Up to 3 developments can be open at once. A fourth asks you to wait. A development that starts its tests uses a QA slot.
- Other demo tickets: `HAR-220` (cart total), `LUM-318` (headphones stay in the cart), `ATL-77` (leave before payment). Each has its own draft pull request, `example/shop#43` to `#45`, and covers the same shop test.

Both select `tests/test_amazon_shop_live.py`. Cancel is on both forms.

`dummy-jira-token` and `dummy-github-token` are never sent to a host. A token with any other value is sent only to the base URL you set, and hosts ending in `example` or `example.com` are never called.

## Slack app

Create an app at https://api.slack.com/apps. QualityHub listens with Socket Mode, so the machine running the bot does not need a public URL for button clicks.

| Setting | Env | Where in the Slack app |
| --- | --- | --- |
| Bot token (`xoxb-`) | `SLACK_BOT_TOKEN` | OAuth & Permissions |
| App-level token (`xapp-`) | `SLACK_APP_TOKEN` | Basic Information → App-Level Tokens, scope `connections:write` |
| Signing secret | `SLACK_SIGNING_SECRET` | Basic Information. Used if you also set a Request URL |
| Channel id | `SLACK_CHANNEL` | Channel details. The bot must be invited |
| Channel name | `SLACK_CHANNEL_NAME` | Shown in messages, for example `forge_flow` |
| Public address | `PUBLIC_URL` | Links in the thread. `http://127.0.0.1:8010` works on that machine only |

Bot token scopes: `chat:write`, `channels:history`, `reactions:write`, `users:read`.

Socket Mode: on. Event subscription needed for the bot user to see channel messages: `message.channels`.

Interactivity: turn it on. With Socket Mode you do not need a Request URL. If you prefer HTTP, set the Request URL to `PUBLIC_URL/slack/interactions` and the slash command to `PUBLIC_URL/slack/commands`.

`RUN_SECRET` is any long random string. It signs cancel links.

## Real Jira, GitHub, or GitLab

Change only these values. Do not change the Slack command.

```
QH_TRACKER=jira
QH_GIT=github
JIRA_BASE_URL=https://your-domain.atlassian.net
JIRA_EMAIL=you@example.com
JIRA_API_TOKEN=your-atlassian-api-token
GITHUB_API_BASE=https://api.github.com
GITHUB_TOKEN=your-github-token
```

GitHub token needs read access to the pull requests you will paste. For GitLab instead:

```
QH_GIT=gitlab
GITLAB_API_BASE=https://gitlab.example/api/v4
GITLAB_TOKEN=your-gitlab-token
```

Paste a normal ticket key or a normal pull request or merge request link. QualityHub calls that host with the token above.

## Other trackers and chat tools

The validate path is not tied to one product. `QH_TRACKER`, `QH_GIT`, and `QH_CHAT` select the client.

| Goal | Set | Also set |
| --- | --- | --- |
| Jira | `QH_TRACKER=jira` | `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` |
| Azure Boards | `QH_TRACKER=azure` | `AZURE_ORG_URL`, `AZURE_PROJECT`, `AZURE_TOKEN` |
| TFS | `QH_TRACKER=tfs` | Same Azure/TFS host, project, and token |
| Microsoft Test Manager | `QH_TRACKER=mtm` | Same host. A test case is read as a work item |
| GitHub | `QH_GIT=github` | `GITHUB_API_BASE`, `GITHUB_TOKEN` |
| GitLab | `QH_GIT=gitlab` | `GITLAB_API_BASE`, `GITLAB_TOKEN` |
| Slack | `QH_CHAT=slack` | The Slack table above |
| Microsoft Teams | `QH_CHAT=teams` | `TEAMS_WEBHOOK_URL`, `TEAMS_CHANNEL` |

Teams does not use Socket Mode. Point the bot's messaging endpoint at `PUBLIC_URL/chat/teams`. The body is a Teams activity (`text`, `from.id`) or `{"text": "qualityhub validate AB#123", "from": "user"}`. Replies go to `TEAMS_WEBHOOK_URL`.

Azure Boards and TFS accept a work item URL (`_workitems/edit/123`) or `AB#123` / `TFS#123`. MTM accepts `TC#123` or `MTM#123`.

To add another tool, add a function with the same return shape as `read_jira` or `read_github` in `src/ondemand/providers.py` and register it in `_TICKETS` or `_CHANGES`. The Slack sentence uses the `tool` name you return, so the thread does not stay worded for Jira or GitHub.

## Keep the bot listening

The process has to stay running. It polls the channel every `WATCH_SECONDS` (5) and, when `SLACK_APP_TOKEN` is set, holds the Socket Mode connection for button clicks.

On a server:

```bash
set -a && . /opt/forge/.env && set +a
export PYTHONPATH=src
exec .venv/bin/python -m ondemand.cli serve
```

GitHub-hosted Actions stop after a few hours, so they cannot hold the Slack connection. Use a self-hosted runner that stays online and the workflow in `.github/workflows/listen.yml`. Pushing to `main`, or running the workflow by hand, starts `python -m ondemand.cli serve` on that runner. Store the tokens as repository secrets with the same names as `.env`. Do not put tokens in the workflow file.

## How a request works

## How a request works

1. Someone posts `qualityhub` in the Slack channel set in `.env`. A leading `/` only works with a space before it.
2. The bot reacts with 👀 and posts a form for that person: Team, Application, Platforms, Environment, Test type.
3. **Run Tests** opens a link that creates request `QH-1001` and queues it. Its thread links to **Live progress**.
   **Cancel** closes a form nobody ran ("No test was run."); a closed form can't start a run.
   The requester also gets a **Cancel QH-…** button only they can see (a signed link for that request: queued → removed, running → GitLab cancel).
   The public card's Cancel request button does nothing until Slack Interactivity is on.
   Both cancel links open a confirm page first, so a link preview never closes or cancels anything.
4. One run at a time. A queued request's page shows its position and what it waits for.
5. The live page (`/status/<run>`) refreshes every few seconds: progress bar, counts, and each scenario by area
   with ✅ / ❌ (reason) / ⏭️. After the run it stays as the results page.
6. At the end the thread gets one short reply: status, counts, duration, and **Report · Results · View logs**.
7. **Report** (`/report/<run>`) is QualityHub's own report, built from the canary's `results.json` into
   `report/` (`index.html`, `img/`, `vid/`) next to the canary's `report.html`, which is not changed. Older runs
   without `results.json` get the previous re-skinned copy. See [Report](#report).

The same request (team, application, platform, environment, test type) that is queued, running, or finished
within `duplicate_window_minutes` is not run again. The person gets the existing run with **Live progress**,
**Notify me when it ends** (mentioned in its final reply; the form becomes a "Following" card) and **Run anyway**.

Only `Full non-regression - Messaging` on Storefront, Web, Staging can run. Everything else in `catalog.yaml`
shows as "Not configured yet". Production is rejected.

## Run it

```bash
cd forge
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp .env.example .env          # fill in the Slack token, channel, RUN_SECRET and CANARY_DIR
set -a && . ./.env && set +a
.venv/bin/python -m ondemand serve   # web pages, queue, channel watcher
.venv/bin/python -m ondemand form    # post a form without the keyword
.venv/bin/pytest -q
```

`CANARY_DIR` is a checkout of this repository with its own `.venv` and canary `.env`.
The local runner starts `tests/*_live.py` there, grouped by area, and writes each run to `state/runs/<n>/`.

## Files

- `.env`: tokens, channel, links base (`PUBLIC_URL`), runner. Never committed.
- `catalog.yaml`: teams, applications, test types, and which test tags belong to which area.
- `expectations.yaml`: one "Expected" line per canary scenario for the report.
- `state/`: SQLite database and run folders. Never committed.

## Report

- One row per scenario: status, duration, Expected (from `expectations.yaml`), the error and Bug details
  when it failed, screenshot, video, and a trace link (failed tests only, opens in the Playwright viewer).
- Phone numbers and Twilio SIDs in the text show the last 4 characters only. Screenshots are not changed.
- `report/` is self-contained, so it can be shared as it is. `download.zip` and traces are not copied into it.
- Optional `notes.json` in the run folder (written by Claude in a Claude Code session) adds a verdict,
  per-scenario Actual/Classification, manual checks and observations. It never changes pass/fail. Manual-check
  `evidence` lists file names in the run folder; they are copied into `report/img/`. Shape:
  `{"verdict": {"summary", "points"}, "scenarios": {name: {"actual", "classification", "note"}},
  "manual_checks": [{"id", "name", "status", "expected", "actual", "evidence"}], "observations": [...]}`.
- To share a run from Claude Code: write `notes.json`, open `/report/<run>` once to rebuild, then publish the
  `report/` folder as a claude.ai artifact.

## Request page

- `/r/<QH-id>` is the one link per request: queued note, then live progress (from the CI job log for GitLab runs),
  then the saved report. It has no login, like the other pages.
- When a GitLab run ends, its report is copied to `state/reports/<QH-id>/` and served under `/reports`, so people
  without GitLab access can open it. A failed copy is logged and the result message still goes out.
- Slack shows only QualityHub links (`PUBLIC_URL` + `/r/...`), never GitLab pipeline or report URLs.

## qualityhub validate

An AI test plan for MRs and tickets, and the matching automated tests run at once.

- Post `qualityhub validate <MR links and/or ticket keys> [data: test data]` in the review channel, for example `qualityhub validate QH-000`. It works for any team's tickets and any Git host; an optional `QH_JIRA_PROJECTS` CI variable (comma list, e.g. `QH`) limits the Jira projects.
- 5 requests per person per hour. There is no approval step.
- The bot replies in your thread with one card. It starts as **Planning**: a CI job (`qualityhub-plan`) reads the MRs and tickets (about 2 min).
- The card then becomes **Planned N scenarios · M automated tests** and the catalog-matched tests run as a normal queued request. Smoke tests are listed on the page but not run.
  Queue, **Live progress**, Cancel and stop work as for any other run.
- When the run ends, the card's final reply links **View test plan & results**.
- If no scenario matches a catalog test, the card says "0 automated, nothing ran" and links **View test plan**. Nothing is queued.
- The page groups the scenarios: covered by the change, regression, not automated yet (steps and expected result for a person), and tests that also ran.
  Each ran test shows its result, screenshot and video.
- The note that the AI may have missed cases is on the page only, not in Slack.
- The run job downloads the plan (`plan.json`) from the plan job with the CI job token (`QH_PLAN_JOB` carries the job id), so the page needs no extra secret.

## Limits

- Pages and run files (`/status`, `/report`, `/runs`) have no login. Keep `HOST=127.0.0.1` until auth is added.

- Slack counts pytest tests (e.g. 34); the report counts the canary's checks (e.g. 37), as some tests run several.
- The watcher reads up to 50 new channel messages per check (every 5 s).
- If Slack is down when a run ends, that final reply is not retried; the result stays on the results page.

- The Slack app has no Interactivity Request URL, so form dropdowns do not redraw and buttons only work as links.
- Links use `PUBLIC_URL`. With `127.0.0.1` they open only on the machine running the service.
- `QH_RUNNER` empty uses the GitLab pipeline (`frontend-canary-run`) instead. It needs a project access token
  with `api` scope and the Developer role. The pipeline is green even when scenarios fail (`allow_failure`),
  so results come from the canary's own `history/index.json`, never from the pipeline status.
  That path has no per-scenario list yet, and its duplicate-request links point to local pages.
