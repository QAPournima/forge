# messaging-cdo-agent — Design

Date: 2026-10-05 · Owner: Pournima Tele · Status: draft for review
Proposal: https://claude.ai/artifact/MvgRGYyY2DMakor4G3VFL7

## Goal

A local scheduled agent that picks up Messaging CDO and Support tickets, investigates them, and moves each one forward step by step. It stops for the user's approval at three gates: the first Jira comment, the MR, and each review-comment fix. Phase 1 (this spec's build scope) is intake, classification, investigation and Gate 1.

## Rules it never breaks

1. Production is read-only. It reads logs and data and never sends to or changes a real customer account. Operational requests (delete data, enable a feature/flag, config change, prod DB or admin tools) are never attempted.
2. Nothing is merged or deployed by the agent.
3. Nothing reaches Jira, GitLab or any team Slack channel outside the gates. The only exception is the automatic preview/staging validation reports (Phase 3). Gate messages go only to the user's own DM.
4. A gated action runs only when `state.json` records the user's approval, read from the Slack thread in that same run. Never from memory or a summary.
5. A failing step marks the ticket `needs_you` with a Slack note. No endless retries.
6. The runner enforces a $20/day cost cap. Claude never decides its own budget.

## Intake

Every run looks at everything since the last successful run (`state/_meta.json: last_run_at`), so after-hours and weekend tickets are picked up on the next working-day run.

**Jira (primary, Python, free):** project MES, `updated >= last_run_at`. Two cases:
- `issuetype = "Support Ticket"`, always picked up (no rotation check). The #qa-support "Bug reporter" app tags one fixed person per Jira project, and for Messaging that is the user ("Please @Pournima have a look", e.g. MES-5218). So every new MES Support Ticket is the user's, unless it is **assigned to someone else** (MES-5135 and MES-5006 were taken by Benjamin and James). Same rule as CDO: unassigned or assigned to the user. About 5 tickets per 60 days.
- `issuetype = "CDO"`. Only while the user is in Slack group @messaging-cdo (S016HH7GA02), checked each run with `usergroups.users.list`. Only if the ticket is **unassigned or assigned to the user**. The rotation has 2 people, so a ticket another person took (e.g. MES-5341, assigned to Ajay) is left alone.
- Status not in Done/Closed/Won't Do.

**Slack (secondary, Haiku via the claude.ai Slack connector):** every 2 hours (when `now - last_slack_read_at >= slack_interval_hours: 2`, about 6 times per workday), one headless Haiku call reads new messages since `last_slack_read_at` in #qa-support (CC23SB3SS), #eng-messaging (C05TWG1TCLR) and #eng-messaging-support (C05Q06X6GN4). The bot token can't read these channels, so the read happens through the connector, as the user. It returns JSON only: a list of `{channel, ts, permalink, jira_key|null, summary}` for messages that tag @messaging-cdo or the user, including the #qa-support Bug reporter posts ("Please @Pournima have a look", with the Jira link). Those are a cross-check: the same tickets are found from Jira every 30 min. In #eng-messaging-support most requests are posted by the existing "CDO Agent" intake bot with a Jira link already, so Slack mostly adds keys Jira also finds. Its real value is requests that never became a ticket.
- Verified 2026-10-05: works headless, about $0.06 per call, about 13s, so roughly $0.40/day at 2-hourly reads.
- A Slack item without a Jira key gets a DM to the user ("untracked request in #channel, create a ticket?"). The agent never creates Jira tickets itself in Phase 1.

**De-dup:** everything is keyed by Jira key; `state/<KEY>/` existing means already known. A Slack-only item is keyed `SLACK-<channel>-<ts>` until it has a key.

## Classification (Haiku, one call)

Input: summary, description, labels, last 5 comments. Output JSON `{type: bug|question|operational|unsure, reason}`.
- `operational` or `unsure`: state `skipped_needs_human`, plus a DM note "needs a human: <reason>". Nothing is posted to Jira.
- `question`: read-only investigation, then answer draft via Gate 1. Stops after posting unless the investigation concludes "this is a bug", in which case Phase 2 continues.
- `bug`: investigation, then Gate 1, then Phase 2.

Labels like `production-config` push towards `operational`, but the model decides from the text.

## Investigation (Opus 5.5, effort high, one headless session)

Prompt: the `investigate-ticket` skill in this repo. It is self-contained (a teammate may not have `senior-qa-mindset` installed), writes the QA THINKING block first, and has read-only tools (Jira/Confluence read, Datadog MCP read tools, code search in local repos). Staging reproduction comes in Phase 2 with the local Chrome run.

Outputs written to `state/<KEY>/`:
- `findings.md`: plain explanation with an analogy, then the technical detail, the evidence links, and the risk.
- `draft_comment.md`: the first Jira comment in the MES-5291 format (comment 1921976): plain explanation, **Bug finding details**, **The actual issue in code**, **Proposed fix**. For questions: the answer plus evidence. No reviewer mention.
- `result.json`: `{needs_code_fix: bool, repo: str|null, confidence, open_questions[]}`.

The session must stay under ~300k tokens. When it nears that, it writes what it has to `findings.md` with `"status": "partial"` and exits. The next run resumes from the file. Heavy log/code reading is done by subagents that return summaries.

## Gate 1 (Python)

1. The runner sends the draft to the user's DM as the bot (`chat.postMessage`, channel = the user's Slack id looked up from the profile email) with the ticket link and a short summary, plus the draft comment in a thread reply. It stores `{channel, ts}` in `state.json`.
2. Each run reads that thread (`conversations.replies`, `im:history`) and takes the user's newest reply:
   - `approve`: re-check the ticket is still unassigned or the user's own. Post the comment (ADF), transition to In Progress, assign to the user. Record `{approved_text, approved_at, comment_id}`. Reply in the thread with the comment link.
   - `change: <note>`: rerun the investigation with the note (Opus, effort medium) and send a new draft in the same thread.
   - `skip`: state `skipped_by_user`, done.
   - Only replies from that user id count. Anything else is ignored.
3. If the ticket was assigned to someone else in the meantime, don't post. State becomes `needs_you`, with a DM note.

## Reusable setup (any teammate)

Nothing personal is in the code. A teammate sets it up like this:

1. Clone the repo, then run `./install.sh`. It creates `.venv`, installs requirements, and copies `config/profile.example.yaml` to `config/profile.yaml` and `.env.example` to `.env` if they are missing.
2. Edit `config/profile.yaml`: their work email and display name, plus the team settings (Jira project, issue types, CDO Slack group, channels to read, working hours). The Messaging defaults are already filled in.
3. Fill `.env` with their own Atlassian API token and the shared Slack bot token.
4. Run `./install.sh` again. It checks the setup, then generates and loads `~/Library/LaunchAgents/com.<mac-user>.messaging-cdo-agent.plist` (built with Python's plistlib). The project path, the path to `claude` and the schedule come from that person's machine and profile.

The ids are looked up, never typed by hand: the Slack user id from the email (`users.lookupByEmail`), and the Jira account id from their own token (`/rest/api/3/myself`). Both are cached in `state/_meta.json`. `./install.sh --uninstall` unloads and removes the plist.

`config/settings.yaml` (committed, shared) holds non-personal settings: models, effort, the cost cap, the Slack interval, the watch window, and the allowed repos.

## State and files

```
messaging-cdo-agent/
  runner.py               # entry point: one run, then exit
  cdo_agent/              # small modules: jira.py, slack.py, intake.py, classify.py,
                          # investigate.py, gate1.py, state.py, budget.py, claude_call.py
  skills/investigate-ticket/SKILL.md
  config/settings.yaml    # shared: models, effort, cap, slack_interval_hours, watch_days: 3, repos
  config/profile.yaml     # personal + team: email, name, Jira project/types, CDO group, channels, hours (gitignored; from profile.example.yaml)
  .env                    # JIRA_BASE_URL, ATLASSIAN_EMAIL, ATLASSIAN_API_TOKEN, SLACK_BOT_TOKEN (gitignored)
  install.sh              # venv + config copy + launchd install/uninstall
  state/<KEY>/state.json  # step, type, source, gate threads, approvals, history
  state/<KEY>/findings.md, draft_comment.md, result.json, log.md
  state/_meta.json        # last_run_at, last_slack_read_at
  state/_costs.jsonl      # one line per Claude call: date, key, step, model, effort, cost_usd, tokens
```

`state.json.step` values: `new → classified → investigating → gate1_pending → gate1_done | skipped_needs_human | skipped_by_user | needs_you`. Phase 2 adds `fixing → gate2_pending → mr_open`, and Phase 3 adds `validating`, `watching`, `gate3_pending`.

Each run moves every ticket **one step** forward, then exits. A lock file (`fcntl` on `state/.lock`) stops overlapping runs.

## Claude calls

`claude -p <prompt> --model <id> --output-format json`, with `--allowedTools` limited per step and the effort set per step from `settings.yaml`. Each step runs in a fresh session. The cost comes from the JSON `total_cost_usd` and is appended to `_costs.jsonl`.

| Step | Model | Effort |
|---|---|---|
| Slack intake, classify | claude-haiku-4-5-20251001 | n/a |
| Investigate | claude-opus-5-5 | high |
| Rework after `change:` | claude-opus-5-5 | medium |

**Budget bands** (today's sum in `_costs.jsonl` vs `daily_cap_usd: 20`):
- under 50%: normal
- 50–75%: Opus effort one level lower
- 75–90%: no new investigations; Gate replies still handled
- over 90%: no Claude calls; one DM note

Gates themselves are pure Python and keep working at any budget.

## Schedule

launchd `StartCalendarInterval` every 30 min, Mon–Fri 08:00–19:00 (23 runs/day), generated from the profile's `schedule`. A missed run (Mac asleep) is covered by the `last_run_at` catch-up. Logs go to `~/Library/Logs/messaging-cdo-agent.log`.

## Errors

- Jira/Slack HTTP errors: log and skip this ticket this run. After 3 runs in a row, `needs_you` + DM.
- Claude call fails or returns invalid JSON: retried on the next run; after 3 runs in a row, `needs_you` + DM with the state path.
- Missing env var: exit non-zero, nothing done, one line in the log.

## Testing

- Unit tests (pytest) with fakes for Jira, Slack and the Claude call: intake filters (rotation on/off, assigned to another person, Done status), de-dup, classification routing, the Gate 1 approve/change/skip parsing (only the user's replies count), the re-check before assigning, budget bands, lock.
- One live dry-run mode, `runner.py --dry-run`: it does real reads (Jira, Slack, rotation check) and real Claude calls, but sends gate DMs only to the user and never writes to Jira. Run it on MES-5291 and MES-5218 and compare the draft with the real comments.

## Later phases (not in Phase 1)

- **Phase 2:** fix in a fresh worktree of an allowed repo (messaging, hydra, conversation-service, internal-api, messaging-ai-agent, messaging-extension), using TDD, the QA THINKING block and a local Chrome run with video. Commits use HUSKY=0 with a subject check. Then Gate 2 (MR draft in DM; on approve: push + open MR; never merge).
- **Phase 3:**
  - Preview and staging validation reports through the canary's `post_validation.py`; with MR !28 it requires an `APPROVED-POST` line.
  - The agent writes that line only for the automatic reports allowed by rule 3.
  - Review-comment watch from MR creation until 3 days after merge.
  - Gate 3: fix + reply in DM. On approve: commit to the MR branch, reply, resolve. If already merged: new fix branch + follow-up MR via Gate 2.

## Open points for review

- None left; ready for the implementation plan.
