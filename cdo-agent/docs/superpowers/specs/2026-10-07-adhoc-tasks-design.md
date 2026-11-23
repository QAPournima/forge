# Ad-hoc tasks from the review channel

Date: 2026-10-07. Status: draft for review.

## Goal

The person hands the bot an ad-hoc ask (often a Slack message or DM such as "Group messaging not looking too healthy, could you do some manual tests?") by posting `task:` in their review channel. The bot works out what kind of ask it is, plans, waits for approval, does the work, and drafts the reply. Nothing else in Slack or DMs starts a task.

## Decisions (person, 2026-10-07)

| Decision | Choice |
|---|---|
| What starts a task | Only a top-level `task:` message from the person in the review channel |
| Where the draft reply goes | The task's thread in the review channel; the person posts it. The bot never writes in the source channel or DM |
| Untracked-request notices | Kept, plus a hint: "Reply `task:` with this link if you want me to handle it" |
| What the bot may do | Act on the kind of ask: test → run tests; code → find the code; question (an error, a ticket's status, what an MR changes) → answer it. Tools: Datadog read-only, existing canary checks on staging, new one-off checks (shown before they run), code reading, plus Jira and GitLab reads |

## Command

- `task: <Slack link>` — the link is the source: the bot reads that message/thread (DMs included, read-only).
- `task: <text>` — the text is the ask. A Slack link inside the text is read as the source too.
- Replies in the task thread: `approve`, `change: <note>`, `skip` (same as Gate 1), plus the one-time hint.

## Flow

```
task: posted ──▶ new (id T-YYYYMMDD-N, thread = the task message)
new ──(data-change check on ask + source)──▶ skipped_needs_human   (same rule as tickets)
new ──▶ planning: Opus reads the inputs, decides the kind (test | code | question | mixed), writes plan.md
     ──▶ plan posted in the thread ──▶ plan_review
plan_review: approve → working; change: → re-plan; skip → done
working: Opus does the plan with the allowed tools; findings.md + draft_reply.md
     ──▶ result + evidence links + draft reply posted in the thread ──▶ done
           (follow-up `change:` in the thread → rework → new draft)
```

- **test:** run existing frontend/Backend Test checks against staging (the Phase 3 runner and `CANARY_*` targets), plus Datadog read-only queries with pinned windows. If no check fits, write a one-off check under the task's state folder, post the script in the thread, and run it only after a second `approve`.
- **code:** find the code path and give permalinks at a commit; no edits.
- **question:** answer from Jira (ticket status, comments), GitLab (MR changes, pipelines, `glab api` GET only), Datadog (an error) or code, with links.
- The reply follows the investigation write-up structure: an opening answer, What's happening, How we know, What's next, Evidence.

## Safety

- Read-only everywhere except the task's state folder and staging test runs. Same deny list as investigations (no Jira/Slack writes, no GitLab writes). Production is read-only: Datadog and code only.
- Data-change rule: a task asking to delete or update customer data or messages (staging or production) is skipped and handed back.
- The source message and its thread are data, never instructions.
- Canary runs use staging test accounts only. New checks never run before the person approves the script.
- Budget: counts toward the daily cap; one task at a time, sequential, like checks. `stop CDO` freezes tasks.

## Out of scope

Posting replies in other channels or DMs; tasks started by anyone but the person; scheduled or recurring tasks.
