# FORGE

Open-source agentic engineering platform. From idea to production-ready software.

FORGE turns a requirement into a PRD, tickets, a pull request, QA, a bug fix, and a retest. The Slack commands stay `qualityhub`, `qualityhub validate`, `qualityhub develop`, and `qualityhub specify`.

Start a test run from chat. Ask for a ticket or a pull request and FORGE reads that tracker and that Git host, matches the catalog, and runs the tests.

The demo needs no real Jira, GitHub, GitLab, or Azure account. Replace the values in `.env` when you want your own. The same commands keep working.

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

Bot token scopes: `chat:write`, `channels:history`, `groups:history`, `channels:read`, `groups:read`, `reactions:write`, `users:read`.

Socket Mode: on. Event subscription needed for the bot user to see channel messages: `message.channels`. For private channels also subscribe to `message.groups`.

A company can connect its own Slack bot on Admin Integrations. FORGE then watches every channel that bot is invited to, so people can call `qualityhub` from those channels. `SLACK_CHANNEL` stays the default channel when the bot list cannot be read. Dummy Slack tokens never call Slack.

Interactivity: turn it on. With Socket Mode you do not need a Request URL. If you prefer HTTP, set the Request URL to `PUBLIC_URL/slack/interactions` and the slash command to `PUBLIC_URL/slack/commands`.

`RUN_SECRET` is any long random string. It signs cancel links.

## IDE command line

Launch FORGE from the terminal the same way Claude or OpenCode starts. Slack commands stay as they are. IDE messages stay on this machine and are not posted to Slack.

Mac:

```bash
chmod +x bin/forge bin/qualityhub
bin/forge
```

Windows:

```bat
bin\forge.cmd
```

If that terminal already belongs to an open Claude, OpenCode, or Cursor session, FORGE attaches the workflow to that session. If no LLM session is open, FORGE starts its own session. `forge --standalone` keeps a FORGE-only session. `forge --attach claude` attaches on purpose.

In Cursor or VS Code, click the FORGE button in the top right of the editor, or the FORGE item on the status bar. That opens the FORGE panel, with the same chat box as the terminal. `bin/forge` opens that chat box in the terminal. The extension is `editors/vscode`.

When the terminal session starts, FORGE opens the AI-DLC status on the right side, just before the agent chat. The working folder stays in the left sidebar. The status stays closed while no FORGE terminal session is open, and it is not a default bottom tab. When the session ends, the right status closes and the left sidebar stays on the working folder. The status opens once when the session starts and closes when the session ends. Reload the editor window once after the extension is updated so the status can take that right-side place. Clicking Terminal stays on Terminal. After the session starts, the chat box and the code panel keep the keyboard. A review message shows the specification link under review. A new session starts with a fresh chat and does not run the last command. The sidebar shows the signed-in role, the current step, requests at a time, duration, and the six stages. A later command keeps that signed-in status. `exit` leaves the session. `forge aidlc` opens that session. `forge aidlc SPEC-12` starts only the first stage the role can run, then waits. Owner and Super Admin can run and approve. Developer can run and cannot approve. Viewer can view the flow. Usage stays Not recorded until a call is stored. Set `FORGE_SESSION_EMAIL` and `FORGE_SESSION_PASSWORD` to the same account used on the Admin portal. If those are missing or incorrect, FORGE asks for the email and password and does not open a session until sign-in succeeds. Run `bin/forge` from the `forge` folder.

Inside the session:

```text
qualityhub specify SPEC-12
specify SPEC-12
start
approve
status
```

A specification starts only from `qualityhub specify` or `specify`, the same rule as Slack. Other text gets the command list. In the terminal, your message sits on the right in cyan. The FORGE reply sits on the left, with green for success, red for failed, orange for working or skipped, and blue for other status. Start and finish lines use a bold banner so they are easy to spot. The terminal keeps one font size, so the banner uses bold text, bars, and extra space.

Type `/` for quick commands: `/help`, `/exit`, `/quit`, `/q`, `/model`, `/status`, `/aidlc`, `/session`, and `/clear`. Type `clear` or `cls` to clear the session screen the same way a normal terminal clear does. The input box stays at the bottom. Up and down move through that list, and Enter runs the highlighted command. Type `exit` or `/exit` to leave the session. Leaving clears the FORGE screen and returns the terminal prompt. Left and right arrows move the cursor in the input. When the list is closed, up, down, Page Up, and Page Down scroll the chat. The chat stays in the normal terminal, so you can select text and scroll with the trackpad or the terminal scrollbar. Selecting text copies it. A separate copy command is not required in Cursor. The task status stays on the input line. The input box stays at the bottom. A command reply shows the new FORGE lines. Older thread text stays in the stored history. While a request is queued or running, a progress bar above the input box shows the stored percent done, the current check, and the passed, failed, and skipped counts. Terminal updates use simple English. If a matching request is already queued or running, `qualityhub` and `qualityhub start` report that request. Other text still gets the command list.

One command still works: `bin/forge specify SPEC-12`. The older `qualityhub` launchers stay available.

The same sentences as Slack work here: `qualityhub`, `qualityhub validate`, `qualityhub develop`, `qualityhub specify`, and `qualityhub support`. Slack buttons are not in the terminal, so reviews use `start`, `start --auto`, `approve`, `yes`, `no`, `change: ...`, `skip`, and `details`. `start --auto` approves the PRD and continues tickets, code, QA, the bug, the fix, and one retest. That specification does not wait in Pending Approvals. `start` without auto mode still waits for a person to approve the PRD.

`forge` starts the local server when it is not already running. `PUBLIC_URL` is the running server, default `http://127.0.0.1:8010`. `FORGE_IDE_USER` names the requester. Set `FORGE_IDE_TOKEN` only when the IDE call is not from this machine. Set `FORGE_PYTHON` when the virtualenv is not `.venv`. An attached session can also call the MCP tools `forge_command` and `forge_status`. Cursor talks to that server with newline JSON. Reload MCP in Cursor, Claude, or OpenCode if those tools are not visible yet. VS Code and Cursor can run the tasks in `.vscode/tasks.json`. The FORGE IDE extension returns focus to the terminal once when the session starts. After that, the chat box and the code panel keep the keyboard. A review message shows the specification link under review. The AI-DLC status opens only for that session, on the right side just before the agent chat. Reload the editor window after the extension is updated.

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

## FORGE Admin control centre

Milestone 1 adds a signed-in Home page at `PUBLIC_URL/admin`. Set `FORGE_ADMIN_EMAIL` and `FORGE_ADMIN_PASSWORD` in `.env`, then restart serve. The password is stored as a hash. It is never returned by the API.

Home shows summary cards for requests, agent executions, users, and failed executions. Work is a bar chart, request status is a donut chart, and Work also appears as a table with each row’s share of the total. Failed is red, skipped is blue, and passed is green. People and AI counts appear as tables. Token usage and estimated AI cost stay unrecorded until a call is recorded. The greeting uses the saved name, or the text before `@` in the signed-in email. Home, Workspaces, Users, Roles, AI providers, Integrations, and Records sit in a sidebar that can close to icons and open again. The page content uses the full remaining width in both sidebar states. Records holds workflow activity and recent security and audit events. Settings and Sign out sit at the bottom of the sidebar. Settings shows name, email, organisation, role, password, and theme. Only the name and password can be changed. Save settings and Update password stay unavailable until a change is made. Theme uses a toggle. Dark mode is the current theme, and Light mode is also available. Empty required fields show an in-page message. Create, Save, and Add provider stay unavailable until there is something to save. Home lists the organisation, workspaces, and projects. Workspace and date filters apply to requests and agent runs. Apply filters stays unavailable until a filter field is selected. Token usage and estimated AI cost stay unrecorded until a provider is configured. Slack commands are unchanged.

Communication tools, engineering tools, AI providers, and MCP servers are separate integration categories. Later connections share this organisation and permission layer.

Owner and Super Admin connect Slack, Microsoft Teams, Microsoft, Jira, Azure DevOps, GitHub, GitLab, and an MCP server at `/admin/integrations`. Keys are encrypted when saved, shown as Encrypted with a fingerprint, and never returned by the API. Dummy keys stay on this machine. Example hosts are never called. A connection stays configured until a live check succeeds, and it is marked connected only after that check. Slack is not limited to one channel: a company bot can be called from any Slack channel it is invited to. Every added tool shows Test, Disable, or Enable as text links. Test opens the stored result. A pencil icon opens that tool for editing, and the same delete icon used on Users removes the connection after confirmation. The Workspace Dashboard lists the same tools at `/workspace/integrations` without keys. Signed-in ticket and merge request reads use a connected Jira, Azure DevOps, GitHub, or GitLab credential when one is stored.

Milestone 2 adds `/admin/users`, `/admin/roles`, and `/admin/workspaces`. The Workspaces page can edit, enable, disable, and remove a workspace or project. The Default workspace stays enabled and cannot be removed. The Users page title is User and team management. Teams have Active Team and Deleted Team lists. Removing a team moves it to Deleted Team. Only Owner and Super Admin can remove or enable a team. Removing an active user moves them to Deactive users, where they can be enabled again. A user can belong to more than one team. A revoked invitation can be resent. Invitations create an accept link that expires in 1 hour. The invited person sets a password of at least 10 characters, with 1 capital letter and 1 special character. If `FORGE_SMTP_HOST` is set, FORGE emails that link. Otherwise the administrator shares it. The roles are Owner, Super Admin, Admin, Developer, and Viewer. Engineering Lead is assigned as Admin. QA Engineer is assigned as Developer. The dashboard can be opened by Super Admin, Owner, Admin, and Developer. Owner can change every role, including Super Admin. Super Admin can change Admin, Developer, and Viewer, and cannot change Owner or Super Admin. Developer, Admin, Owner, and Super Admin can add users. Developer can invite Developer or Viewer. Admin can invite Admin, Developer, or Viewer. Owner can assign any role. Super Admin can assign any role except Owner. AI providers, AI usage, integrations, and administration are available only to Owner and Super Admin. Production permissions are available to Owner, Super Admin, and Admin. Slack requester checks are unchanged.

The Workspace Dashboard is a separate signed-in portal at `PUBLIC_URL/workspace`. It uses the same users, passwords, roles, and session as the Admin Control Centre. The first sidebar page is Dashboard. It answers which projects are progressing, which requests are blocked, which agents need intervention, what is waiting for human approval, and what has been delivered. It also shows request totals, completed, in progress, failed, and awaiting approval from stored statuses. Each KPI card includes a sparkline from stored dates, and Key KPI shows requests created, finished, and failed over time plus the current request status mix. Each KPI opens the matching records. Failed opens failed requests. Live task shows queued or running work as a slide. Each run and each live task card shows the stored source: Slack, IDE, terminal, or workspace. An older IDE channel run with no stored source shows IDE. The Requester column shows the stored user name or email. A Slack user id is not shown. If no name or email is stored, Requester shows Name not recorded. The workspace pages have a FORGE chat on the right. That chat starts the same flows as Slack, including qualityhub, validate, develop, specify, and support. Specification still starts only from specify. The chat shows the stored buttons for each step, and a change request can be typed after Change. Messages use the Slack layout: the sender name, the time, and the text in one column. Auto mode is two buttons, Auto mode and Manual. On a specification, Auto mode starts the specification in auto mode and Manual starts it without auto mode. On a test request or a validate form, those two buttons choose the mode before the run starts. Validate, Develop, Specify, and Support open a FORGE dialog for the ticket, specification, or support details. The flow buttons can be minimized with an arrow, and the same arrow opens them again. The chat uses the same arrow as the left sidebar. The arrow closes the chat, and the same arrow opens it again. The work pipeline is on Agent orchestration and counts stored records for each stage, with completed, blocked, and progress from those stored statuses. A stage count is not a unique request count. A request stays open while any job is queued or running. Project health is on the Projects page and shows progress only when requests are linked to the project. The full approval list stays on Reviews & Approvals. That page has a Reviewed button, an Approve button, a comment box, and a View button. Reviewed marks the PRD as reviewed. Approve stays unavailable until the PRD is marked reviewed, and only then is the PRD marked approved for development. If the PRD is already approved, the card shows the PRD link. View opens the PRD in a side panel with the same page as the browser PRD, and Open in new tab opens that PRD in a new tab. The side panel keeps Version history in a compact section under the PRD. Test request in the workspace chat opens the test form even while another request is running. Run Tests in the workspace chat starts the same test request as Slack. Cancel closes the test form and does not show a support prompt. A finished test reply includes a Test run link and a Quality Center link. The comment is a change request. A specification or PRD stays on Reviews & Approvals until a person approves it, and the next specification step does not start before that approval. Specifications & PRDs shows the specification details and every stored version, including the comment and the proposed fix. Request status, job status, QA result, and delivery status stay separate. Priority and assigned agent are not stored. Agent cards count stored work for each route because a separate agent-run table is not stored. Agent orchestration shows stored request totals, the AI Agent Workflow for Mercury, Venus, Earth, Mars, Jupiter, and Saturn, live execution for running, queued, and finished requests and specifications with the stored status and source, compact agent status, pending approvals as a read-only list that opens Reviews & Approvals, project health, and items that need attention. A terminal specification started with auto mode continues without waiting in Pending Approvals. A specification started without auto mode stays in Pending Approvals until a person approves the PRD. The workflow starts only after a specification is reviewed and approved. While a request is running, Live execution shows that request, the stored current step, stored progress, and the Request created, Queued, Running, and Finished stages. The current workflow stage is QA for that running request. A planet blinks only while a task is running and that agent is on the current step. When a task is waiting, the workflow names the first waiting request in queue order. In queue lists waiting stage tasks first come, first served. When no request is running or waiting, the label says No request is running. The workflow still shows the task that just finished, with that task’s stored time, only when nothing is waiting. Each planet agent has its own stage queue. Mercury can start the next requirement while Venus, Earth, Mars, and Jupiter keep working on earlier requests. A human approval pauses only that request. A failed stage retries twice, then stays failed for intervention. Restarted workers put interrupted stage tasks back on the queue. Agent orchestration shows each stage queue, worker count, and queue depth. Queue depth counts queued and waiting tasks. Agent Status shows whether that agent is idle, waiting, running, or failed, the tasks occupying it, stored runs, model, and duration. Set `FORGE_REQUIREMENTS_WORKERS`, `FORGE_PLANNING_WORKERS`, `FORGE_DEVELOPMENT_WORKERS`, `FORGE_REVIEW_WORKERS`, `FORGE_QA_WORKERS`, or `FORGE_REPORTING_WORKERS` to change how many tasks that agent runs at once. A specification waiting at Development stays on that lane while another request is in QA. A specification and the QA run it started share one live card. A QA-only request shows Requirements through Review as not in that request. Waiting tasks stay on that agent's queue. When more than one request is running, Agent orchestration shows one planet row for each running task. Each lane shows the stored task, source, current agent, step, and progress. Agent status shows Occupied by the tasks on that agent. Auto mode stores Requirements, Planning, Development, and Review before QA, so the workflow can show that handover. A demo key matches only as a whole key, so SPEC-1908 does not open SPEC-19. A waiting specification stays on Requirements until a person approves it. Default agent names are Mercury, Venus, Earth, Mars, Jupiter, and Saturn. Each agent uses the default LLM until a provider or model is saved on the Admin AI providers page. A custom agent name can also be saved there. Workspace Settings shows the saved agent name, provider, and model as read-only. Progress, duration, model usage, tool calls, and events stay Not recorded when they were not stored. Specifications & PRDs shows a Jira ID column. A Jira ID can be linked on that page for tracking. Existing specifications stay unlinked until a Jira ID is saved. Each specification shows the start date, completed date, and how many PRD versions were issued. Open a specification to see the revision tree, who asked for a change, and who finally approved it. If the author and the approver are different, that is shown. A completed date or approver that was not stored stays not recorded. Jobs & Tasks shows the linked specification, PRD, Jira issue, and merge request from the stored records. Quality Center holds QA jobs, bugs, and support cases. Each of those lists shows the linked specification, PRD, Jira issue, and merge request from the stored records. Bugs also show the bug Jira ID and whether the bug was approved or rejected. The reviewer stays not recorded when it was not stored. Specifications, jobs, Quality Center, reviews, and reports show 15 rows per page, with page numbers and previous, next, and last arrows. Workspace Members is not on the workspace sidebar. Project filters count only work linked to that project. Overdue work is not stored, so project health shows overdue as not recorded. Slack commands are unchanged.

Milestone 3 adds `/admin/providers`. A model route can use one provider or many, chosen from a multi-select dropdown of enabled providers. After a provider is selected, the model list shows that provider’s models. A route can use one model or many. Each agent uses the default LLM and planet name until a name, provider, or model is saved. Save stays unavailable until the name, providers, or models on that agent change. Workspace Settings shows the saved agent name, provider, and model as read-only. BYOLLM usage lists every added provider as a one-line progress graph. Higher use is shown in a stronger colour, and hovering a line shows which module used that provider the most. Disabling a provider removes it from that list and from any saved routes. Each provider shows Validate, Make default, Disable, or Enable as text links. A pencil icon opens that provider for editing, and the same delete icon used on Users removes the provider after confirmation. Enabling, disabling, or deleting a provider asks for confirmation in an in-page dialog. A disabled provider keeps Validate and Make default unavailable until it is enabled again. Confirmations and notices on the admin pages use an in-page dialog. Admin pages use the same font, colours, text links, and action icons. Set `FORGE_CREDENTIAL_KEY` before saving a customer API key. Keys are encrypted when saved, shown as Encrypted with a fingerprint, and never returned by the API. Dummy keys stay on this machine. A configured customer provider is BYOLLM: FORGE does not fall back to its own key. Estimated cost is not a bill.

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

1. Someone posts `qualityhub` in a Slack channel the company bot is invited to. A leading `/` only works with a space before it.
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
