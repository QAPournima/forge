# messaging-cdo-agent

A local agent that picks up your Messaging Support and CDO tickets, investigates them, and drafts the first Jira comment for you to approve in a Slack DM. It never merges, never deploys, and never writes to production.

## Set up (anyone on the team)

1. Clone this repo and run `./install.sh`. It creates `config/profile.yaml` and `.env`.
2. In `config/profile.yaml`, set `person.email`, `display_name` and `repos_root` (the folder with your local clones). Change the `team` block only if you are not on Messaging.
3. In `.env`, add your own Atlassian API token and the shared Slack bot token (same app as Frontend_Test). In `config/profile.yaml`, set `person.review_channel_id` to your own private Slack channel and invite the bot to it: review messages go there (marked :robot_face:) and you reply in their threads. Leave it empty to get them as a DM from the bot.
4. Run `./install.sh` again. It checks Jira, Slack, your CDO group membership and the `claude` CLI. It does not turn on the schedule.
5. Try it in dry-run (see Commands, in that order). Dry-run DMs start with `[DRY RUN]` and nothing is written to Jira.
6. Run `./install.sh --enable` (or `./install.sh --enable-dry-run` to schedule dry runs first: drafts arrive as usual, nothing goes to Jira) to install the launchd job. By default it runs every 30 min, Mon–Fri 08:00–19:00 (set in config).

If your claude.ai connectors have different tool names (check with `/mcp` in `claude`), change `connectors` in `config/settings.yaml`.

Your Slack and Jira ids are looked up from your email and token; nothing personal is in the code.

## How it works

- **Support work is always on** in working hours (unless `stop all`). It picks up MES "Support Ticket"s assigned to you only (also ones assigned to you after they were created), and reads only the channels marked `use: support` in your profile (#qa-support): messages that tag you.
- **CDO work has its own switch** (`stop CDO` / `resume CDO`, below). It picks up new "CDO" tickets (unassigned or yours) and reads the channels marked `use: cdo` (the default for a channel without `use`: #eng-messaging, #eng-messaging-support), including @messaging-cdo tags. It runs only while the switch is on and you are in @messaging-cdo.
- **Which channel is for what** is set per channel in `config/profile.yaml` (`team.slack_channels`, `use: support` or `use: cdo`). No ids are hard-coded.
- **Team channels** (the Slack channels in your profile) are read to catch requests that never became a ticket. The bot reads them itself with its own token (no Claude call, free): messages that tag you (or @messaging-cdo in the CDO channels, while CDO is on and you are in it), also when the tag is inside a bot's blocks or attachments. Invite the bot app to each channel and give it the scopes `channels:history`, `groups:history`, `channels:read` and `groups:read`. A channel the bot is not in (`not_in_channel`, `channel_not_found`, `missing_scope`) is read through the claude.ai Slack connector instead (one Haiku call for those channels only). When every channel is read directly the read runs every `slack_direct_interval_hours` (default 0.5, so every run); otherwise every `slack_interval_hours` (2). `python -m cdo_agent.doctor` prints both switches and one line per channel: `OK` when the bot reads it, `INFO` when it still needs the connector. The read window moves only when every channel was read. If the connector read fails (for example it needs signing in again, so Claude answers in prose instead of JSON), the same window is kept and the next try waits one interval (`slack_interval_hours`) instead of every run. The reply is saved in `state/_slack/last_failed_reply.txt`. After the second failure in a row you get one line in the review channel; check the Slack connector in claude.ai settings. A good read resets it.
- For each ticket it classifies the request (bug, question, or operational). Operational and unclear requests get a message saying a human is needed. Bugs and questions get a one-line `:eyes: picked up` note in the review channel (never in Jira, once per ticket; classifying and planning are always separate runs, so the plan is never the note), are investigated, and the draft comment comes to your review channel (or DM).
- Choose how much you review in `config/profile.yaml` under `attention`: `always_ask` (default: every Jira comment waits for your `approve`), `ask_when_unsure` (posts on its own only when the investigation is verified, high confidence and has no open questions), or `just_tell_me` (posts, then tells you; still asks when confidence is low). With `checkins: [plan]` (default) the agent first posts its plan in the ticket's thread and waits for `ok`, `change: …` or `skip` before the deep investigation, so a misread ticket is caught early.
- New investigations (the slow, expensive step) run up to `max_parallel` at a time per run (default 3, in `config/settings.yaml`); quick steps (classifying, reading your replies, posting) stay one after another. Parallel investigations split what's left of today's budget, so together they stay under the daily cap.
- Two switches, set from your review channel with a top-level message (only your own messages count; the agent confirms in the thread on its next run, within 30 minutes):
  - `stop CDO` / `resume CDO`: CDO work only. No new CDO tickets, no CDO channels, and CDO tickets in progress wait (your direct asks still run). Support work, ad-hoc tasks and direct asks keep going. Messages the CDO channels get while it is stopped are read after `resume CDO`.
  - `stop all` / `resume all`: everything autonomous, Support too (no new tickets, no other Claude calls, no posts; drafts keep your replies for later; direct asks still run). It is the old `stop CDO`. `resume all` clears only the all-stop; if CDO was stopped too, say `resume CDO`.
  - `status CDO` (or `status all`): both switches, for example `Support: running, CDO: stopped`, tickets in progress, today's spend.
  - Which tickets are CDO work: the Jira issue type kept in the ticket's state (`CDO`, or anything that is not the support type). A ticket whose type is unknown (a state from before this was kept, or added by hand) is looked up in Jira once; if that fails it counts as CDO, the safer side.
  - The switches live in `state/_meta.json`: `paused` is the all-stop (it was the only switch before, so an existing `paused: true` stays fully stopped until `resume all`) and `cdo_paused` is the CDO switch (missing = on).
  - The schedule keeps firing; a stopped run only reads the channel and runs your direct asks (see Ask it directly).
- On a draft thread you can reply `approve`, `change: <what to change>`, `info: <details>` (new facts, for example what the Twilio console shows: the draft is reworked with them as evidence from you), `question: <your question>` (answered in the thread by a read-only Sonnet session, step `answer`, capped at $0.50; the draft is not changed and stays waiting; a free-text question read by Haiku goes the same way), or `skip` / `cancel` (the same: the bot stops and leaves the ticket to you; `cancel` works wherever `skip` does). Questions to the bot inside a `change:` are answered separately (`*Answers to your questions:*` in the thread after the new draft), never inside the Jira text. If a rework fails, the thread gets one `:warning:` note per failure streak; the run retries as before.
- Reply in the message thread with just `approve` or `skip` (emoji such as ✅ or `:white_check_mark:` and punctuation after it are fine, but no other words), or `change: <what to change>`. `approve` posts the comment, moves the ticket to In Progress and assigns it to you. On a draft only `approve` posts to Jira; `ok` is an acknowledgement (below). On a plan check-in `ok` still means go ahead.
- Any other free-text reply (on a plan, draft, fix, MR review, task or report) is read by Haiku (`reply_intent`, about $0.01, capped at $0.05, no tools): a change request or a question becomes a `change:` (a question is put to the rework as "The person asks: ..."), thanks or similar is an acknowledgement, anything else (or a failed read) gets the one-line hint. It can never approve or skip, each reply is read once, and a budget wait retries it next run. Notes (`look`) are unchanged.

## Quiet and finished threads

Plans, drafts and task threads that wait for your reply stop being read when they go quiet. Hours are working hours (the profile schedule: weekdays, `start_hour`, `end_hour`), so a draft posted at 17:30 is 1.5 hours old at 19:00 and idle at 09:30 the next morning.

- **Idle**: no reply for `idle_hours` (default 3, `config/settings.yaml`). The agent reads the thread one last time; if you replied, that reply is handled as usual. Otherwise it posts a friendly closing line in the thread (it says nothing was posted to Jira and how to `wake` it) and stops reading it (step `dormant`). Phase 3 watching and `needs_you` are not affected.
- **Acknowledged**: a reply that only says it is fine (`looks good`, `lgtm`, `thanks`, `great`, `cool`, `perfect`, `nice`, `all good`, `sounds good`, `done`, `ok` on a draft, or a thumbs-up, check mark or ok-hand, written or as a reaction from you; reactions from others are ignored) never approves or posts anything. The agent notes it once, keeps watching for `ack_watch_hours` (default 3) in case you reply `approve`, `change:` or ask something, then stops. A later reply that is not an acknowledgement is handled normally.
- **`wake <KEY>`** (top-level message in the review channel, for example `wake MES-123` or `wake T-20261006-1`) puts a dormant thread back on its step, says so in its thread, and reads it in the same run. It also works while stopped (the ticket itself then waits for `resume all`, or `resume CDO` for a CDO ticket while only CDO is stopped). A look ask naming a dormant ticket wakes it too. An `approve` you wrote while it slept is used exactly once after the wake.
- **`cleanup <KEY>`** (top-level message in the review channel) removes that ticket's Phase 2 fix worktrees (see Phase 2 below).
- A top-level message of yours that is no command gets one hint in its thread: "No command found, so I haven't started anything." Reply `task` (or `look`) there and it starts a task from that message, as if it began with `task:`; reply `skip` and I leave it. Other replies are ignored, and a hint nobody answers is dropped after 3 days. It also works while stopped.
- `status CDO` lists dormant tickets with the time and whether they went idle or were acknowledged.
- Cost cap: $20/day (`config/settings.yaml`). The log is at `~/Library/Logs/messaging-cdo-agent.log`; costs are in `state/_costs.jsonl`.

## Ask it directly

Post a top-level message in your review channel and the agent picks it up on its next run, also while it is stopped:

- `can you take a look on this - MES-1234` (also `could you take a look`, `take a look`, `have a look`, `pls look at`; `-`, `:` or `—` after it is fine).
- `take a look: <Slack message link or text>`: no Jira key means it is handled like a `task:` (see Ad-hoc tasks).

With a Jira key (any project, also inside a Slack link) the agent starts that ticket right in your message's thread: plan check-in, draft and `approve` all happen there. It takes the first key and names any others in its reply. A ticket it already tracks gets its current step instead of a second copy. Only your own top-level messages count; asks to change customer data are skipped.

- `task:` and look asks keep running after `stop all` (and after `stop CDO`); everything autonomous (Jira and Slack intake, other tickets, Phase 3 watching) stays frozen. The daily budget cap still applies.
- Tickets outside your Jira project (for example `AW-1234`): `approve` posts the comment only, with no move to In Progress and no assignment, and says so.
- `./install.sh --uninstall` stops everything, asks included.

## Commands

```bash
.venv/bin/python -m cdo_agent.runner --dry-run                  # 1. first dry run: sets the baseline (starts from now)
.venv/bin/python -m cdo_agent.runner --dry-run --add MES-1234   # 2. queue an existing ticket in the dry-run state
.venv/bin/python -m cdo_agent.runner --dry-run                  # 3. one run: DMs only, never writes to Jira
./install.sh --enable                                           # turn on the schedule
.venv/bin/python -m cdo_agent.runner --add MES-1234             # queue an existing ticket for real
./install.sh --uninstall                                        # stop the schedule
.venv/bin/pytest -q                                             # tests
```

## Phase 3: validation on preview and staging

When a ticket's fix is in an MR, the agent reruns the check that proved the fix: on the MR preview (projects that have one) and on staging after merge. It posts the result and a draft Jira validation report in the ticket's thread. Only a PASSED report is posted: a failed run, or a FAILED/PARTIAL report, is never posted (reply `change: rerun` or `skip`). A dry run never posts to Jira.

- By hand: `.venv/bin/python -m cdo_agent.runner --watch MES-1001 --check backend:<module> --repo messaging`.
  Running it again on a watched ticket only updates the check; on a finished watch (`validated`, `needs_you`) it starts a fresh watch (earlier runs and posts are kept). It is refused while the ticket is still before Gate 1.
- Automatically: with `validation.auto_watch: true` in `config/settings.yaml`, a ticket that needs a code fix joins after you approve its Gate 1 comment. It is `false` by default; turn it on after the first live dry run. Your Gate 1 `approve` never counts as approval of a validation report.
- Check format: `frontend:<path to a script>` (in the canary at `validation.canary_root`) or `backend:<module>`. `--repo` is a project name from `validation.projects` in `config/settings.yaml`.
- Replies in the thread: `check: <spec>` (backticks ok; also how you answer when no check is set), `approve` (posts the report through the canary's `post_validation.py`), `change: ...` (reruns the check), `skip` (drops that stage; while watching it closes the watch).
- Only preview hosts matching `validation.projects.<name>.preview_hosts` are run. Any other host is reported, never opened.
- On staging, a deploy job that is manual, skipped or canceled counts as not deployed (it keeps waiting). While waiting for staging, `change: rerun` runs the staging check now (only after the merge).
- Checks run inside the agent's run, one at a time, up to `check_timeout_minutes` each, so a run with several checks takes longer. Backend checks take no arguments: the target comes from the `CANARY_*` environment variables. A run whose `results.json` names another stage, ticket or (preview) build counts as failed.
- If posting fails or times out, the thread says so and the run is not sent again: check the ticket in Jira, and reply `change: rerun` for a new run that can be posted.
- `attention.validation_report` (profile): `always_ask` waits for your `approve`; `ask_when_unsure` posts a PASSED report on its own; `just_tell_me` posts PASSED and FAILED reports on its own. A PARTIAL report (scenarios that could not run) is never posted.
- `doctor` checks `glab auth status`, the canary's `.venv`, `scripts/post_validation.py` (with its `APPROVED-POST` guard) and `Backend_Test/checks`.
- Rollback: code from before Phase 3 can't read state that has `watch`; roll back only with a fresh state folder, or finish/skip watched tickets first.

## Phase 2: the bot fixes the bug and drafts the MR

**Off by default** (`phase2.enabled: false` in `config/settings.yaml`). After you approve the first Jira comment (Gate 1) on a bug that needs a code fix, in a repo listed under `phase2.repos`, the agent follows the team's per-ticket QA workflow up to a draft MR and hands over to Phase 3. It never merges and never marks an MR ready. Any other ticket (Phase 2 off, repo not listed, no code fix, another team's ticket) goes the old way.

Flow, all in the ticket's Slack thread:

1. `fix_plan_pending`: a fix plan written by following `skills/fix-ticket/SKILL.md`: what the ticket is for and why it matters, the root cause, how it will be fixed, each file it changes and why, what we achieve after the fix, the tests and live check that prove it, and the risks. Reply `ok` to write the fix, `change: ...` to adjust the plan, `skip` to leave it to you.
2. `fixing`: Python makes a git worktree (`<repos_root>/<repo>-worktrees/cdo-<KEY>`, branch `fix/<KEY>/<slug>` from `origin/<default branch>`) and installs dependencies; a Claude session writes the fix and its tests there (it cannot commit, push, call GitLab or post anything); then Python checks it: the new test files fail at the base commit and pass with the fix (red to green), the repo's test, lint and typecheck commands pass, size guard (more than 15 files or 600 lines, or CI config, lockfiles, migrations, auth paths: it stops and asks; a `change:` reply lets it go on with exactly what it listed), the commit (`HUSKY=0`), and for hydra the live Playwright check on localhost on that commit. A failure goes to `fix_failed` in the thread (`change:` or `skip`); nothing is pushed.
3. `mr_review_pending`: the review message (commit, files, summary, red to green output, check results, the check for Phase 3, evidence paths, the draft MR title and description). Only `approve` acts here (`ok` is only an acknowledgement). `approve` is bound to the reviewed commit: if the branch head moved or the worktree is dirty, nothing is pushed and a fresh review is posted. Then `git push origin <branch>` (never forced) and a **draft** MR through `glab api` (title `Draft: <KEY>: <title>`, `draft=true`; the bot stops if GitLab does not report a draft). Repos with a `validation.projects` entry go to Phase 3 (`watching`, with the check and the repo); the others end at `mr_open`. This starts Phase 3 on its own, whatever `validation.auto_watch` says.
4. After Phase 3 `validated` with a PASSED staging report, the agent asks Claude (`canary_promote`) whether the check is a durable workflow, and if so offers a draft canary MR (`canary_review_pending`, `approve` / `change:` / `skip`). Its branch, title, description and commits use `MES-000` only, never the real ticket. Nothing durable: it says so and opens nothing. Needs `phase2.canary.project`.

Right after the review message (which never waits for it), the agent starts a local Qodo review of the fix worktree (`qodo review --base <base commit> --async`, read-only, also in a dry run) and says so in the thread. On later runs, while the fix waits for you, it checks the review once per run and posts the findings as a separate message, or "did not run" / "did not finish in N min" and that this is not a clean review. It never blocks `approve`: you decide, and the draft MR description gets one line with the Qodo result at push time (still running counts as such). A `change:` rework reviews the new commit again; the old result is dropped. Settings under `phase2:` in `config/settings.yaml`: `qodo_enabled` (default true), `qodo_timeout_minutes` (10), `qodo_binary` (`~/.qodo/bin/qodo`).

Waiting steps follow the usual rules: the hint, the acknowledgement, the closing message after `idle_hours` and `wake <KEY>`. `stop all` freezes Phase 2 like other autonomous work; `stop CDO` freezes it for CDO tickets only.

- `cleanup <KEY>` (top-level message in the review channel) removes that ticket's fix and canary worktrees at once. It refuses while the fix still waits for you (reply `skip` first), only touches `<repo>-worktrees/cdo-<KEY>`, never the main checkout or the remote branch. Worktrees also go after Phase 3 `validated` and 7 days (`phase2.keep_days`) after a `skip`; a repo that ends at `mr_open` keeps its worktree until `cleanup`.
- Dry run (`--dry-run`): runs through the review message with a real worktree and a real fix session, shows the MR it would open and stops; nothing is pushed.
- Cost: `fix_plan` (Sonnet medium, $1), `fix` (Sonnet high, $6), `fix_deep` (Opus high, $7, only when the plan lists a risk: migration, auth, data change), `fix_rework` (Sonnet medium, $2), `canary_promote` (Sonnet medium, $2), about $5-7 per fixed bug. From 75% of the daily cap they wait (no failure). A fix session may run up to `phase2.fix_timeout_s` (1 hour).
- Fix session limits: reads the repos and the canary; writes only in the worktree and `<canary_root>/tmp-artifacts/cdo-fix/<KEY>/`; Bash only the repo's own test, lint and typecheck commands, `git diff`, `git status` and (hydra) the ticket check against localhost. Denied: git commit, add, push, checkout, reset, stash, rebase and similar, `glab`, `curl`, `wget`, publishing, the GitLab connector, Jira and Slack writes, the canary's pytest and `runner.py`. Headless sessions cannot use skills, so the prompt tells the session to Read the skill file listed under `phase2.skills`.
- Backend (messaging) check: the session writes it in the artifacts folder; on `approve` it is copied to `Backend_Test/checks/cdo_fix_<key>.py` for Phase 3.

Prerequisites before `phase2.enabled: true`:

1. The canary MRs !27, !29, !30 and !31 are merged (`CANARY_*` targets; Phase 3 needs them too).
2. Phase 3 is switched on after its own dry run (`validation.auto_watch` is not needed, Phase 2 starts the watch).
3. `glab auth status` works, `git`, `pnpm`/`yarn` are on the PATH of the launchd job, and the canary's `.venv` exists.
4. Every repo in `phase2.repos` has its GitLab `project`, install, test, lint and typecheck commands and `test_one` (only the six configured repos are fixable; each is enabled by listing it). hydra also needs `local_run` (the command that starts aw-web on `{port}`).
5. Optional: set `phase2.canary.project` for canary MRs. The bot's Slack `files:write` scope is not used yet: evidence is listed as local paths.
6. Do a dry run on one or two past bugs that were fixed by hand and compare the MR it shows with the real fix.

## Ad-hoc tasks

Hand the agent an ask that is not a ticket (for example a Slack message saying "Group messaging not looking too healthy, could you do some manual tests?") by posting a top-level message in your review channel:

- `task: <Slack link>`: the agent reads that message and its thread (DMs included, read-only).
- `task: <text>`: the text is the ask; a Slack link inside it is read too.

Only your own top-level `task:` messages start a task (a reply in a thread never does), and only when `person.review_channel_id` is set. A top-level message that is no command at all gets a hint instead; replying `task` in its thread starts the task from that message. Each task gets an id like `T-20261007-1`, and everything happens in the thread of your `task:` message:

1. The agent plans: it decides the kind (`test`, `code`, `question` or `mixed`), which existing canary checks it would run on staging, which MRs it needs, and whether it needs a one-off check. Reply `approve`, `change: <what to change>` or `skip`.
2. After `approve` it runs the listed checks on staging (test accounts only, `tasks.staging_url`), reads the MRs through `glab` (GET only), then reads Datadog, Jira, Slack and code read-only, and posts a draft reply: an opening answer, What's happening, How we know, What's next, Evidence. You post it yourself; the agent never writes outside the thread.
3. If no existing check fits, it writes a one-off check and posts the script in the thread. It runs only after a second `approve` of that exact script (it is copied into the canary's git-ignored `tmp-artifacts/cdo-tasks/` and run with the canary's Python). `change:` reworks the script, `skip` goes on without it.
4. On the draft: `change: <what to change>` reworks it; `approve` or `skip` closes the task. With no reply it closes after `tasks.followup_days` (3).

- One task does its Claude or canary work per run; others wait their turn. Task costs count toward the daily cap, and a task keeps running after `stop all` and `stop CDO` (it is a direct ask). `status CDO` lists open tasks and marks direct asks `(asked)`.
- Asks to delete, update or export customer data (in the ask, the source message or a `change:` reply) are skipped and left to you.
- Untracked Slack requests (a tag without a ticket of ours, or another team's key) get a note in the review channel ending with "Reply `look` in this thread and I'll investigate it (comment only, after your approve)." Reply `look` in that note's thread and it starts like a look ask: with another team's key the comment is posted only after `approve`; with no key it is handled like a `task:` for the message text and its link. The plan and draft come in the note's thread. Another reply gets one hint line; a note nobody answers for `idle_hours` working hours gets a closing line and is dropped (`state/_notes.json`, newest 50 kept). Notes are read from Slack only (no cost until you reply) and also while stopped. Asks to change customer data get a note that says it is human only, with no `look` offer.
- A task that fails 3 runs in a row posts a warning in its own thread and waits in `needs_you`. Reply `retry` in that thread to put it back to the step that failed.
- Checks a plan lists must be live check scripts that exist in the canary (`tests/**/*_live.py`, `templates/`, `scripts/verify_*.py`, or `Backend_Test/checks/<module>.py`); anything else is dropped and shown to you as not used. `tasks.staging_url` must be an https staging host.
- A dry run (`--dry-run`) still runs the checks on staging; its thread posts start with `[DRY RUN]`.

## Cost routing

Each Claude call has a step; `config/settings.yaml` (`models`, `step_caps_usd`) sets its model, effort and the most one call may spend. Opus is never a default.

| Step | Model / effort | Tools | Used for |
|---|---|---|---|
| `slack_intake`, `classify` | Haiku | Slack read / none | reading channels, ticket type |
| `reply_intent` | Haiku | none | what a free-text reply means (change / question / ack / other) |
| `plan` | Sonnet, medium | read | plan check-in; writes `state/<KEY>/state_ctx.json` |
| `investigate` | Sonnet, high | read | full investigation, from `state_ctx.json` plus Jira comments newer than it (no file = full ticket) |
| `investigate_deep` | Opus, high | read | verify pass after an escalation; also reworks of an escalated ticket |
| `rework_text` | Sonnet, low | none | a `change:` that is only about wording, length, tone or format |
| `answer` | Sonnet, low | Read, Glob, Grep | a `question:` in a draft thread (answer posted in the thread, draft untouched) |
| `rework` | Sonnet, medium | read | any other `change:` (new evidence, content) |
| `task_plan`, `task_work` | Sonnet, medium / high | task tools | ad-hoc tasks |
| `task_rework` | Sonnet, low | none | a wording-only `change:` on a task draft, and the write-up after the checks |
| `fix_plan`, `fix`, `fix_rework`, `canary_promote` | Sonnet, medium / high | fix tools (Phase 2) | the fix plan, the fix in a worktree, a `change:` on it, the canary scenario |
| `fix_deep` | Opus, high | fix tools | a fix whose plan lists a risk (migration, auth, data change) |

Daily cap (`daily_spending_cap`, default $20) bands, from today's spend in `state/_costs.jsonl`:

- under 50%: normal.
- 50-75%: effort one level lower; Opus only for `high_risk_prod` or `repeated_failure`.
- 75-90%: no new investigations, reworks, tasks or Phase 2 fix steps; classify, plan, `rework_text` and `answer` still run.
- 90% and over: only classify. Anything else waits for the next run: a call the budget refuses (`BudgetQueued`) is not a failure and does not count towards `max_failures`.

Where Opus can run: only the `investigate_deep` step, and only through `routing.route()` with a reason. A ticket escalates once, when the Sonnet result has `needs_deeper: true` with a `reason` in `result.json` (one of `conflicting_evidence`, `distributed_or_race`, `architecture`, `repeated_failure`, `high_risk_prod`; any other text is recorded as `other` and never unlocks the 50-75% band), or is `partial` twice (`repeated_failure`), or has `needs_code_fix` with confidence below `high` (`low_confidence_fix`). The Opus pass gets the compact state and the findings, not the full ticket. The escalation is in the ticket's history and in `state.json` (`escalation`); if the band does not allow Opus, the Sonnet draft goes out as it is. After that, `change:` replies on that ticket use Opus too (unless they are wording-only).

Log fields in `state/_costs.jsonl` (one line per call): `at`, `date`, `key`, `step`, `model`, `effort`, `cost_usd`, `route_reason`, `escalated`, `budget_band`, `budget_decision`, `spent_before_usd`, `call_cap_usd`, `outcome` (ok, error, queued), and token usage when the CLI reports it.

```bash
.venv/bin/python -m cdo_agent.cost_report            # last 7 days: spend per step, model and ticket
.venv/bin/python -m cdo_agent.cost_report --days 1   # today only
```

## Safety

- Investigations may read code, Jira, Confluence and Datadog, and write files only in their own `state/<KEY>/` folder.
- Jira/Confluence writes, Slack writes, the GitLab connector, `glab`, and `git log/show --output` are denied explicitly. Denied tool attempts are logged in the run log and the ticket history (a hint, not a full audit).
- Data changes are human-only: tickets or Slack asks to delete, update, restore or export customer data, messages or accounts (staging or production) are skipped and sent to you, `change:` replies asking for one are not reworked, and investigations never draft steps to do it.
- If intake (Jira search, Slack lookups) fails, tickets already in progress still move and replies still work; after 3 failed runs in a row you get one DM.
- Ad-hoc tasks use the same deny list as investigations and write only in `state/<T-id>/`. Their Claude sessions get no Bash rule beyond git log/show/blame: canary checks run from the agent's own Python on staging after your `approve`, and MRs are read with `glab api` GET by the agent, not by Claude.

- Phase 2 Claude sessions can write only in their worktree (and the ticket's `tmp-artifacts/cdo-fix/<KEY>/`); every git and GitLab write is done by the agent's own Python in `gitops.py`, through one process runner, never with `--force`, and a push needs your `approve` of the exact commit you reviewed.

## Known limits

- Phase 2: a dry run and a real run of the same ticket share the worktree folder (`cdo-<KEY>`) and the branch name (`fix/<KEY>/<slug>`). Run `cleanup <KEY>` after a dry run and delete its local branch before the real run, or the real run starts from the dry run's commit. Removing a worktree never deletes the local branch. One fix session can run up to an hour inside a run, and other tickets wait for it (the run takes the single run lock).

- A Claude call that times out is charged that call's cap (its step cap, or what is left of the day if that is lower), so one stuck call can use up at most one step's cap, not the day.
- A Slack read whose reply is not a JSON array, or that reports denied tools, is read again after one `slack_interval_hours`, from the same window start; if that keeps happening you get one line after the second failure (see How it works). A reaction has no time in Slack, so a thumbs-up counts from the run that notices it, and only on the agent's newest message in the thread (the last part of a long draft).

## Daily status post

Once per working day, on the first run at or after `daily_status_time` (`config/settings.yaml`, `HH:MM` local, default `08:00`),
the agent posts one message to the review channel (or DMs you) listing your open Support and CDO tickets in four groups:
needs you, others working, no human review yet, quiet. It reads Jira comments and the bot's own state only, so it costs $0.
It shows both switches (`Support: running, CDO: stopped`). It is skipped while everything is stopped (`stop all`) but still goes out when only CDO is stopped; a failed post is logged and retried on the next run.
