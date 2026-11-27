# Preview + post-merge rerun automation — design

**Status**: Approved design, not yet implemented.
**Date**: 2026-09-24
**Owner**: Pournima Tele

## Why

`Frontend_Test` is already used two ways, and this design only touches the second one:

1. **The 24/7 recurring canary** (`.gitlab-ci.yml`, cron every 15 min) — runs the full suite unattended against real staging, continuously. Results feed `history/overview.html`, per-run `report.html`, and the team `#eng-mes-aiqa-test` Slack channel. Untouched by this design.
2. **The dev workflow** (`.claude/skills/qa-validation-in-dev/SKILL.md`) — a dev runs the suite by hand at up to 3 points per ticket: local (before an MR exists), preview (once the MR has a preview URL), post-merge (once staging has actually deployed the merge). Today all three are fully manual. This design adds an **opt-in automated assist for the preview and post-merge steps only** — local validation stays manual, since there's no stable target to poll for until an MR exists.

The automation doesn't replace the skill's existing manual path — it's a mode inside it, off by default.

## Non-goals

- No change to the 24/7 recurring canary, its schedule, or its Slack channel.
- No background daemon / long-running watcher process. Nothing polls continuously; a dev invokes the flow once they've noticed the preview URL exists, and again once they've noticed the merge deployed.
- No change to local validation — it stays exactly as manual as it is today.
- Not wiring anything into shared/company GitLab CI. This is a personal, opt-in tool that runs on a dev's own machine, consistent with the skill's existing "Personal, on-demand. Never wire into shared/company CI" rule.

## Opt-in gate

New `.env` var: `CANARY_AUTO_RERUN`. Unset or `0` → the skill behaves exactly as it does today; asking for the automated flow just gets pointed at the README setup section. `1` → the automated flow below runs when the preview/post-merge steps are invoked.

Two more `.env` vars are required only when `CANARY_AUTO_RERUN=1`:
- `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` — Basic Auth against Jira's REST API, same shape as the already-working `aiqa-messaging-test/auto_qa/jira_client.py`.

Two more are optional, independent of the flag above, following this repo's existing "both must be set or skip silently" pattern (same as `SLACK_BOT_TOKEN`/`SLACK_CHANNEL` today):
- `SLACK_SELF_NOTE_ENABLED=1` + `SLACK_SELF_USER_ID=<the dev's own Slack member ID>` — an optional personal DM-to-self when a rerun finishes. Reuses the existing `SLACK_BOT_TOKEN`; no new token. If either is unset, this step is silently skipped, same as the existing notifier's behavior when its own vars are unset.

## What does NOT change

- Evidence delivery to the shared Slack channel — this flow never posts there. That channel stays scoped to the 24/7 recurring canary.
- The existing "Getting the preview URL" and "Confirming the staging deploy" logic in `qa-validation-in-dev/SKILL.md` — reused as-is, including the hostname-allowlist check before ever entering real credentials, and the deploy-job-success check before rerunning post-merge. Not rewritten, not loosened.
- Draft-before-posting — every comment (GitLab, Jira) and the optional Slack self-note is shown in full before posting, every time, no exception for "it's automated now." This is the same standing rule the skill already follows for its manual path.

## Flow

Two invocation points, each a one-shot flow (not a loop, not a background process):

### Preview

1. Check `CANARY_AUTO_RERUN=1`. If not set: stop, point at README.
2. Reuse existing skill logic: confirm the MR pipeline passed, find the preview-URL comment via MR discussions, validate its hostname against the known allowlist.
3. Rerun the dev's existing script (the same one used for local validation) against that URL. Capture video + screenshot exactly as today.
4. Upload video + screenshot to GitLab (`POST /projects/:id/uploads`), draft the MR comment with both embedded.
5. Parse the ticket key from the MR title (e.g. `MES-1234:` prefix). **Skip step 6 entirely** if no key is found, or the key is literally `MES-000` (this repo's own placeholder for internal, non-ticket work) — say why in the summary shown to the dev, but still complete step 4.
6. Jira: `upload_attachment()` the screenshot. Attempt `upload_attachment()` for the video the same way.
   - Succeeds → attached directly, embedded in the comment.
   - Fails (Jira rejects the upload — most likely a size/type limit) → don't retry; fall back to a link to the GitLab MR comment from step 4 for the video, and say explicitly in the comment that this happened, so a support agent reading it later isn't confused about why one ticket has an embedded video and another has a link.
   - Build the comment via `post_comment()`, in the structure below.
7. If `SLACK_SELF_NOTE_ENABLED`+`SLACK_SELF_USER_ID` are both set, draft a short self-note.
8. Show every drafted piece of content (MR comment, Jira comment, self-note if applicable) together. Post only after explicit go-ahead.

### Post-merge

Identical shape, except:
- Step 2 becomes: confirm the merge commit's staging-deploy job actually reached `success` (existing skill logic, unchanged) before rerunning — a merge landing on `main` doesn't mean staging has it yet.
- Step 4's GitLab comment is a new comment on the (now-merged) MR rather than part of its description.
- The Jira comment posted at this step is the one meant to read as "the ticket is validated" — same structure as preview's, not a shorter version.

### Jira comment structure (both invocations — identical shape, not scaled down for post-merge vs preview)

Modeled directly on `MES-3535` comment `1918106`, which already demonstrates this exact shape working in production:

```
**Ticket**: <KEY>: <ticket summary>
**Tested on**: <browser/version> — <app> — <environment/URL>   |   **Date**: <date>

### Test Scenarios
| Step | Description | Actual Result | Status |
| AC1  | <the fix being verified, from the dev's script> | [📷 screenshot](<jira attachment content URL>) — <what was observed> | ✅/❌ |

<video: embedded Jira attachment, OR a stated fallback link to the GitLab MR if Jira rejected the upload>

🤖 canary-auto-rerun | <preview|post-merge> | <timestamp>
```

Only one `Test Scenarios` row in the common case (the one fix being verified) — this flow reruns one script, not a full AC-by-AC sweep. The table structure stays the same regardless, for a consistent read across tickets.

## Error handling

Fail loud, never guess:

| Situation | Behavior |
|---|---|
| Preview URL not found yet / MR pipeline still running | Tell the dev, stop. No retry loop. |
| Preview hostname doesn't match the known allowlist | Stop, ask the dev to confirm the real URL before entering any credentials — existing rule, unchanged. |
| Staging deploy job missing or failed (post-merge) | Stop — don't rerun against a build that isn't actually live yet. |
| MR title has no recognizable ticket key, or key is `MES-000` | Skip the Jira step only. GitLab upload still completes. State why. |
| Jira attachment upload fails for the video specifically | Fall back to a GitLab-MR link for the video in the same comment, and say so explicitly. |
| The rerun script itself fails (a real regression) | Still upload the failing evidence and draft all comments — a failure is exactly what needs to reach the ticket, not be swallowed. |

## Files touched

- `src/frontend_test/jira_client.py` — new. Ported `upload_attachment()` and `post_comment()` from `aiqa-messaging-test/auto_qa/jira_client.py` (Basic Auth via email + API token, multipart upload with `X-Atlassian-Token: no-check`). Owned here, not imported cross-repo, matching this project's existing design principle (see README's "Design note: no cross-repo runtime dependency").
- `.claude/skills/qa-validation-in-dev/SKILL.md` — new "Automated mode (opt-in)" section describing the gate and the two invocation flows above.
- `.claude/skills/review-comment-live-verification/SKILL.md` — correct the stale claim that no Jira attachment-upload mechanism exists; it does, and this design uses it.
- `README.md` — how to enable (`CANARY_AUTO_RERUN`, `JIRA_*`, `SLACK_SELF_NOTE_*`), explicit that it's off by default.
- `.env.example` — the new vars, following the existing documented-with-comments convention.
- `Frontend_Test-architecture.html` — short summary + link to this spec, for visibility outside the repo's own docs.

## Testing

- **Unit**: `tests/test_jira_client.py`, mirroring `aiqa-messaging-test`'s existing mocked-`requests` test pattern for the ported client. Explicit coverage for the video-upload-fails-falls-back-to-link branch — the one path most likely to be wrong without a real oversized file to test against.
- **Live**: one real dry run against a disposable test MR + a disposable Jira ticket, confirming the GitLab upload, the Jira comment (with real attachment), and — if enabled — the Slack self-note all land correctly.
- **Manual**: both trigger phrases (preview, post-merge) invoked once each on a real ticket before this is considered done.

## Open items to confirm during implementation

- Real Jira attachment size limit for this Jira Cloud instance, so the "falls back to a link" branch can be tested against something that actually exceeds it, not a guessed size.
- Where `JIRA_EMAIL`/`JIRA_API_TOKEN` should come from for a shared dev — a personal Atlassian API token per dev (simplest, matches "personal, opt-in") vs. a shared service-account token (one to rotate, but a shared secret in personal `.env` files is a real tradeoff). Default assumption for implementation: personal token, same as how each dev already provides their own QualityHub agent credentials in `.env` today.

**Correction (found during the final whole-branch review of the implementation, verified against real data):** this doc's "Jira comment structure" section above shows the comment as markdown text (`**Ticket**:`, `### Test Scenarios`, a pipe table) in a single ADF text node — that does not work. Jira Cloud's ADF renderer does not interpret markdown inside a plain `text` node; it renders those characters literally. The cited precedent, MES-3535 comment `1918106`, was checked directly: it's stored as proper structured ADF (real `heading`/`table`/`strong` nodes), not markdown-in-text — it was evidence of what a correctly-built ADF comment looks like, not that the markdown-in-text approach this doc originally proposed would work. The shipped code (`jira_client.py`) builds real ADF nodes (`build_validation_comment_adf`, returning a list of node dicts) instead; `post_comment` takes that node array directly, not a string. The comment's logical shape (header/table/video-line/footer) is unchanged — only the wire format is corrected.
