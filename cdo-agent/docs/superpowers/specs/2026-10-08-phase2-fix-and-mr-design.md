# Phase 2: the bot fixes the bug and drafts the MR

Date: 2026-10-08. Status: design approved section by section by the owner; spec waiting for review.

## Goal

After the owner approves the first Jira comment (Gate 1) on a bug that needs a code fix, the bot runs the
team's existing per-ticket QA workflow (the 9 steps of "QA, built into the dev workflow", slide 4) up to a
draft MR, and hands over to Phase 3 for preview and post-merge validation. It never merges.

Principle: reuse the existing workflow and skills as they are. Phase 2 only adds the glue: messages and
gates, state, a safe git/MR module, and Python-side proof checks.

## Mapping onto the 9-step workflow

| Step | In the bot |
|---|---|
| 1 Understand the issue | Phase 1 investigation (live) |
| 2 Propose a fix | Fix plan posted in the ticket's Slack thread |
| 3 Review, 4 Go / no-go | Owner replies `ok` / `change: <note>` / `skip` |
| 5 Local validation | Headless Claude writes the fix and tests in a worktree, using `qa-validation-in-dev-hydra` (hydra) or `backend-validation-in-dev` (messaging); Python then re-checks the proof and runs the final local check |
| 6 MR created | Owner's `approve` on the evidence; Python pushes and opens a draft MR |
| 7 Preview, 9 Post-merge | Phase 3 (built, switched off) reruns the same check |
| 8 Ready for review | Human review, unchanged |
| Canary promotion | `ticket-regression-suite-hydra`, after Phase 3 reaches `validated`, then a draft canary MR on approve |

## Scope

- Repos: all six configured (`messaging`, `hydra`, `conversation-service`, `internal-api`,
  `messaging-ai-agent`, `messaging-extension`), each enabled through `phase2.repos`.
- Local live check before the MR: hydra only (aw-web on localhost + Playwright check with video).
  messaging: unit/integration/lint/typecheck before the MR; the Backend Test check runs on staging after
  merge through Phase 3. The other four repos: unit/lint/typecheck only, and they stop at "MR open" (no
  Phase 3 project config yet).
- Out of scope: merging, marking an MR ready, MR review-comment watch (Gate 3), production writes.

## Flow and states

Entry: `gate1_done` with `needs_code_fix` true, `phase2.enabled` true and the investigation's `repo` in
`phase2.repos`. Otherwise the ticket goes to `step_enter_watch` as today.

```
gate1_done
  -> fix_plan_pending      fix plan posted in the Gate 1 thread
       ok      -> fixing
       change: -> new fix plan (same step)
       skip    -> skipped_by_user
  fixing                   worktree + deps (Python) -> Claude fix session -> proof checks (Python)
       proof ok   -> mr_review_pending
       proof fail -> fix_failed (posts what failed; waits for change: / skip)
  mr_review_pending        evidence posted in the thread
       approve -> mr_open -> watching (Phase 3) when the repo has a validation project, else mr_open stays final
       change: -> fixing (rework in the same worktree)
       skip    -> skipped_by_user (worktree kept)
  validated (Phase 3) -> canary_promote -> canary_review_pending
       approve -> canary_mr_open
       skip    -> done (no canary MR)
```

- `fix_plan_pending`, `mr_review_pending`, `fix_failed` and `canary_review_pending` are waiting steps: the
  3-working-hour idle rule, acknowledgements, closing message and `wake <KEY>` apply to them as to every
  waiting thread. `ok` approves only on the fix plan; on reviews only `approve` acts.
- Branch: `fix/<KEY>/<short-slug>`. MR title: `<KEY>: <title>`. Phase 3's `find_mr` matches the key in
  either.
- New state fields (all optional, existing states load unchanged): `repo` (read from result.json),
  `fix` = {plan_ts, worktree, branch, base_sha, commit_sha, check_spec, reviewed_sha, mr: {iid, web_url},
  canary: {worktree, branch, commit_sha, mr}}.

## Fix plan (steps 2-4)

Sonnet medium, $1 cap, read-only tools (same allowlist as investigation). Same writing style as Phase 1
drafts. Contents: root cause in one line; files to change; the test it will add (unit, plus the Playwright
check for hydra, or the backend check module for messaging); the live check; risks; and whether a listed
risk applies (DB migration, auth/permissions, data change), which routes the fix to the Opus pass.

## Safety

Worktree (Python, before Claude):
- `git fetch origin`, then `git worktree add <repos_root>/<repo>-worktrees/cdo-<KEY> -b fix/<KEY>/<slug>
  origin/<default branch>`. Default branch per repo in `phase2.repos` (default `main`). Main checkouts are
  never touched.
- Dependencies installed by Python: messaging `yarn install --frozen-lockfile`, hydra `pnpm install
  --frozen-lockfile`, others per `phase2.repos.<name>.install`.

Claude fix session (Sonnet high, $6 cap; Opus high $7 only for a listed risk):
- Read: the repo, the other configured repos, the canary repos.
- Write: only the worktree and `Frontend_Test/tmp-artifacts/cdo-fix/<KEY>/`.
- Bash allowlist: the repo's test/lint/typecheck commands from `phase2.repos.<name>` (e.g. hydra
  `pnpm --filter aw-web exec vitest run *`, `pnpm lint`, `pnpm typecheck`; messaging `yarn test *`,
  `yarn lint`), `git diff *`, `git status`, and running the single ticket check with the canary venv
  python. Skill tool for `qa-validation-in-dev`, `qa-validation-in-dev-hydra`, `backend-validation-in-dev`,
  `senior-qa-mindset`.
- Denied: `git commit/push/checkout/reset/stash/rebase`, `glab`, `curl`, `wget`, package publishing, the
  GitLab MCP, Atlassian and Slack write tools, running the canary pytest suite or `runner.py` (with `.env`
  present it sends real messages), and every skill posting step (MR/Jira/Slack). The prompt states that
  evidence only goes to the Slack review thread; the deny list enforces it.
- Investigation rules still hold: production read-only, test accounts only, data-change requests are
  human only.

Proof, checked by Python after the session (not trusted from the model):
- Red -> green: Python makes a temporary worktree at `base_sha`, copies in only the new/changed test
  files, runs them (must fail), then runs them in the fix worktree (must pass). Removed afterwards.
- Full repo tests/lint/typecheck commands from config must pass in the fix worktree.
- Size guard: more than 15 files or 600 changed lines, or any change to CI config, lockfiles, DB
  migrations, or auth/permission paths (patterns per repo in config) -> stop and ask in the thread.
- Commit by Python: `HUSKY=0 git commit -m "<KEY>: <title>"` (the messaging husky hook appends the main
  checkout's key in worktrees). The commit sha is recorded as `commit_sha`.

`approve` binds to the reviewed sha: on approve, Python checks the branch head still equals
`reviewed_sha`; otherwise it refuses and posts a fresh review. Push is `git push origin <branch>` (never
force). MR via `glab api -X POST projects/:id/merge_requests` with `draft: true`, source branch, target
default branch, title, description. The bot never marks an MR ready and never merges.

Off switch: `phase2.enabled: false` by default; `phase2.repos` allow list; `stop CDO` pauses Phase 2 steps
like other autonomous work (a `wake` or reply from the owner still works as today).

## Live check and evidence (step 5)

Ticket check written in `fixing`:
- hydra: `tmp-artifacts/cdo-fix/<KEY>/check_<key>.py` from `templates/verify_fix_live_template.py`, reading
  `CANARY_STAGE`, `CANARY_BASE_URL`, `CANARY_OUT_DIR`, `CANARY_BUILD` and writing `results.json`
  {stage, ticket_key, build, passed, ...}. Spec `frontend:tmp-artifacts/cdo-fix/<KEY>/check_<key>.py`.
- messaging: a backend check module in the canary's `Backend_Test/checks/` staging area for the
  ticket; Python only compiles it (`py_compile`). Spec `backend:<module>`.
- Other repos: no check.

Final local run (hydra, Python): start aw-web from the worktree on a free port, wait for it to answer, run
the check with `CANARY_STAGE=local`, `CANARY_BASE_URL=http://localhost:<port>`, `CANARY_BUILD=<commit_sha>`,
stop the server. Accept only a passing `results.json` that matches stage, ticket and sha. A failure posts
the annotated screenshot and the error in the thread (`fix_failed`).

MR review message (thread): commit sha; files and line counts; 3-5 bullet summary; red -> green test name
and output tail; tests/lint/typecheck results; hydra check result with video and screenshot uploaded to the
thread (needs the bot's `files:write` scope, else local paths); the check spec for Phase 3; the draft MR
title and description.

After approve: push, draft MR (description = summary, test proof, evidence), then `st.watch = {check,
repo}` and step `watching` so Phase 3 runs the same check on preview (step 7) and staging (step 9), each
report drafted for approve as Phase 3 already does.

Canary MR: only after Phase 3 reaches `validated` (earlier would turn the hourly canary red until deploy).
The bot runs `ticket-regression-suite-hydra` (Sonnet medium, $2 cap) in a canary worktree; the skill
decides whether the behaviour is durable and, if so, turns the check into a permanent scenario. Result
posted in the thread; `approve` opens a draft canary MR whose title, description and commits use
`MES-000` only (Airbot comments on canary MRs that name real tickets). Nothing durable -> it says so, no MR.

## Cost

| Step (router name) | Model | Cap | Estimate |
|---|---|---|---|
| `fix_plan` | Sonnet medium | $1 | ~$0.45 |
| `fix` | Sonnet high | $6 | ~$3-5 |
| `fix_deep` (listed risk only) | Opus high | $7 | ~$5 |
| `fix_rework` | Sonnet medium | $2 | ~$1 |
| `canary_promote` | Sonnet medium | $2 | ~$1 |
| git, proof, local run, push, MR | Python | - | $0 |

About $5-7 per fixed bug on top of Phase 1. Fix steps are not low-cost steps: from the 75% band they
queue (BudgetQueued), nothing fails.

## Failure handling

- Cap reached mid-fix: post progress; worktree kept; `change:` continues, `skip` leaves it.
- Install, dev server or check run error: one retry, then `needs_you` in the thread with the error and
  worktree path.
- Tests red or red -> green proof failed: `fix_failed`, nothing pushed.
- Branch exists on the remote or push rejected: stop and tell; never force.
- Three failing runs in a row: `needs_you` (existing rule).
- Cleanup: worktrees removed after Phase 3 `validated`, or 7 days after `skip`; `cleanup <KEY>` removes
  at once.

## New and changed modules

- `cdo_agent/fix.py`: fix plan prompt, fix session prompt, tool allow/deny lists, output parsing.
- `cdo_agent/gitops.py`: worktree, install, commit, red -> green run, size guard, push, draft MR (glab
  api POST). All through an injectable process runner; the only module allowed to write to git/GitLab.
- `cdo_agent/localrun.py`: start/stop aw-web on a free port, run the check, validate results.json.
- `cdo_agent/phase2.py`: the steps and their Slack messages, wired into runner STEPS.
- `config.py`/`settings.yaml`: `phase2` block (enabled, repos with default_branch, install, test/lint/
  typecheck commands, guarded path patterns, local run command for hydra), router steps and caps.
- `investigate.py`/`state.py`: read `repo` from result.json into state.
- `control.py`: `cleanup <KEY>`.

## Tests

Unit tests with the existing fakes: state steps and replies; gitops with a fake process runner (no real
git/glab); size guard; sha pin on approve; red -> green logic; allow/deny lists; idle/wake on the new
waiting steps; canary MR naming uses `MES-000` only; entry rules (disabled, repo not allowed, no code fix).

Dry run before go-live: Phase 2 on 1-2 past bugs that were fixed by hand; in dry-run mode it runs through
the MR review message and prints the MR it would open, without pushing; compare with the real fix.

## Prerequisites to switch on

1. Canary MRs !27 -> !29 -> !30 -> !31 merged (CANARY_* targets; Phase 3 needs them too).
2. Phase 3 switched on after its own dry run.
3. Optional: Slack `files:write` scope for the bot.
4. `phase2.enabled: true` with the six repos in `phase2.repos`.
