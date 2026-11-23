# Phase 3: automatic preview and staging validation

Date: 2026-10-06. Status: design approved in chat ("yes go with option A, continue the design", "yes", "yes write the spec").

## Goal

When a ticket's fix is in an MR, the agent reruns the check that already proved the fix, first against the MR's preview build and then against staging after merge, and sends the result and a draft Jira validation report to the person's review thread. On approval it posts the report through the canary's own tool. No AI calls: Phase 3 is plain Python.

## Decisions

| Decision | Choice | Who |
|---|---|---|
| Which tickets | Both: agent tickets whose investigation said "needs a code fix" (after Gate 1 approval), and any ticket registered by hand | user |
| Which check | The person's existing check: a Frontend Test script or a Backend Test check module; registered once. Writing checks is Phase 2 | user |
| What is posted | Jira validation report only (`post_validation.py`); the result also appears in the review thread. No MR comment | user |
| How | Option A: the agent drives it in Python (GitLab via `glab api`, checks as subprocesses), no Claude session | user |

## Flow for one watched ticket

```
watching ──(MR with the ticket key found)──▶ waiting_preview
waiting_preview ──(pipeline success + trusted preview URL)──▶ run check on preview
   └─ result + draft report posted in the ticket's thread ──▶ preview_review
         approve → APPROVED-POST line + post_validation --post → waiting_staging
         skip    → waiting_staging (no preview report)
         change: → note kept, check re-run
waiting_staging ──(MR merged + staging deploy job success for the merge commit)──▶ run check on staging
   └─ same review ──▶ validated
```

Entry into `watching`:
- **Automatic:** a ticket reaches `gate1_done` (or `gate1_done_dry_run`) with `needs_code_fix = true`.
- **By hand:** `runner --watch MES-1234 --check <spec> [--repo <name>]`. Creates or updates the ticket state at `watching`.

A ticket with no check registered stays in `watching` and the agent asks once in the thread; the person replies `check: <spec>`.

Check spec format:
- `frontend:<path>` — a script in the Frontend Test repo (path relative to the canary root), run with the canary's Python.
- `backend:<module>` — a module under `Backend_Test/checks`, run as `python -m checks.<module>` from `Backend_Test/`.

## Components

### `cdo_agent/gitlab.py` (new, read-only)
Thin wrapper around `glab api` (subprocess; `glab` is already authenticated on the machine). Functions:
- `find_mr(project, key)` — newest MR whose title or source branch contains the key, across the configured projects; returns iid, web URL, state, head pipeline status, merge commit sha.
- `preview_url(project, iid, allowed_hosts)` — reads the MR notes for the deploy-preview comment, extracts the first `https://` URL, and returns it only if its host matches one of `allowed_hosts` (regexes). Otherwise returns the raw URL marked untrusted.
- `staging_deployed(project, merge_sha, job_name)` — true when the pipeline for the merge commit on the default branch has the job `job_name` in `success`.
No write calls exist in this module.

### `cdo_agent/validation.py` (new)
- Run folder: `state/<KEY>/validation/<stage>/<YYYYMMDD-HHMMSS>/` (the run folder), with `progress.md` in `state/<KEY>/validation/<stage>/` (the stage folder the canary guard searches).
- `run_check(spec, stage, base_url, out_dir, mr_url, build, timeout)` — runs the check as a subprocess with `CANARY_BASE_URL`, `CANARY_STAGE`, `CANARY_OUT_DIR`, `CANARY_MR_URL`, `CANARY_BUILD` set. Returns `(results_path | None, exit_code, tail_of_output)`. A missing `results.json`, a non-zero exit or a timeout is a failure.
- `draft_report(results_path)` — runs `post_validation.py <results.json>` (draft, no network) and returns the text of `jira_comment_preview.md` and the verdict line.
- `post_report(results_path, approved_text, now)` — appends `APPROVED-POST <TICKET> <stage> <run-folder> -- user said "<approved_text>" (<date>)` to the stage folder's `progress.md` (the format the canary's guard requires, canary MR !28), then runs `post_validation.py <results.json> --post`. Returns the posted comment URL from its output.

### Runner (`cdo_agent/runner.py`)
New steps: `watching`, `waiting_preview`, `preview_review`, `waiting_staging`, `staging_review`, `validated`. Each run checks each step once (cheap GitLab reads; checks only run when a stage is ready). Reuses the ticket's review thread, `approve` / `change:` / `skip`, the one-time hint, `stop CDO`, failure counting and `needs_you`.
- New reply: `check: <spec>` (only meaningful in `watching`).
- Per-step setting `attention.validation_report` (`always_ask` default; `ask_when_unsure` and `just_tell_me` post a passing report on their own; a failing report always waits for the person).
- Checks run one at a time (they share test accounts); not in the parallel investigation pool.

### Settings (`config/settings.yaml`)
```yaml
validation:
  canary_root: ~/Documents/Messaging-dev/Frontend_Test
  gitlab_projects: {messaging: example/group/service, hydra: example/group/web}
  preview_hosts: ['^[a-z0-9-]+\.preview\.example\.com$']   # trusted deploy-preview hosts
  staging_job: {messaging: deploy-staging, hydra: deploy-staging}
  staging_urls: {hydra: https://app.staging.example.com}
  max_wait_hours: 48
  check_timeout_minutes: 15
```
Real project paths, hosts, job names and URLs are filled in during implementation from the repos' CI files; examples above are placeholders.

### Canary change (separate MR in Frontend_Test, MES-000)
- `templates/verify_fix_live_template.py` reads `CANARY_BASE_URL`, `CANARY_STAGE`, `CANARY_OUT_DIR`, `CANARY_MR_URL`, `CANARY_BUILD` from the environment, falling back to the constants as today.
- The backend result writer (`Backend_Test/lib/validation_results.py`) honours the same `CANARY_OUT_DIR` / `CANARY_STAGE`.
- Existing scripts keep working unchanged.

## Stop rules

| Situation | What the agent does |
|---|---|
| No MR with the key within `max_wait_hours` | One message ("No MR with KEY yet; reply `check:` / `skip`"), keeps watching quietly |
| No check registered | Asks once for `check: <spec>`; does nothing until it gets one |
| Preview host not in `preview_hosts` | Never runs the check (no login with test accounts); posts the URL and asks the person to confirm or add the host |
| Pipeline failed, or staging deploy not successful within `max_wait_hours` | Tells the person; stops for that stage |
| Check fails, times out or writes no `results.json` | Posts the verdict, the failing AC and the output tail; waits. `change: rerun` reruns; `skip` drops the stage. Never posted as a pass |
| Ticket reassigned to someone else | Stops and tells the person (same as Gate 1) |
| Three errors in a row | Existing `needs_you` path |

## Safety

- GitLab access is read-only. The only write is the Jira validation comment, after approval or the per-step setting, through `post_validation.py`, whose guard refuses to post without the `APPROVED-POST` line.
- Checks run only against local, preview or staging URLs with staging test accounts; a production URL is rejected by the allowlist.
- Dry run: checks run and drafts are posted in the thread; `--post` never runs.
- `stop CDO` freezes Phase 3 as well.

## Testing

- Unit tests with fakes for `gitlab.py` (MR found / missing; pipeline states; preview comment with trusted / untrusted host; merged + deploy job success / pending / failed) and `validation.py` (pass, fail, timeout, no `results.json`; `APPROVED-POST` line format; draft vs post).
- Runner tests for every transition, the `check:` reply, approve / change / skip, hints, the stop rules, dry run, and the per-step setting.
- Canary MR: tests that the template reads the environment variables and that old scripts still run.
- Live dry run on one past ticket with a known backend check before posting is allowed.

## Out of scope

Writing checks (Phase 2); the MR review-comment watch and Gate 3 (later in Phase 3); comments on the MR; merging.
