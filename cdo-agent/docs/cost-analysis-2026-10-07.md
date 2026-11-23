# messaging-cdo-agent: LLM cost analysis (2026-10-07)

Scope: branch `feat/cost-routing` (Phase 1 tickets, Phase 3 validation, ad-hoc tasks). This is analysis only; no code was changed.

**Prices used** (per MTok, input / output / cache read; a 5-minute cache write costs 1.25x input):
- Opus 5.5: $4 / $20 / $0.20
- Sonnet 5.5: $2 / $10 / $0.20
- Haiku 4.5: $1 / $5 / $0.10

"Luna/Sol" in the ask = Haiku/Sonnet.

**Measured anchors** (`state*/_costs.jsonl`). Only `total_cost_usd` is logged, so token counts are not known.

| Step | Model / effort | n | Measured |
|---|---|---|---|
| investigate (dry run, full) | Opus high | 3 | $2.62, $4.47, $10.31 (avg $5.80) |
| investigate (live, plan only) | Opus medium | 1 | $0.98 |
| classify | Haiku | 5 | $0.027 to $0.071 (avg about $0.05) |
| slack_intake | Haiku | 2 | $0.060, $0.069 |

**Phase 3 check:** `phase3.py` and `validation.py` make **no Claude calls**. A grep for `claude`, `_ask_claude` and `run_claude` finds nothing. Phase 3 only runs canary checks and calls the GitLab and Jira APIs.

---

## 1. Every model call

Every call goes through `runner._ask_claude` (runner.py:92). That calls `claude_call.run_claude` (claude_call.py:53), which builds `claude -p --model M --output-format json --permission-mode dontAsk [--effort] [--max-budget-usd] [--allowedTools] [--disallowedTools] [--add-dir ...]` (claude_call.py:37-50).

Model choice comes from `settings.yaml` `models` through `Config.model_for`. Task steps fall back to the investigate and rework settings via `MODEL_FALLBACK` (config.py:23), but settings.yaml defines all three task steps explicitly.

| # | Call site | Step | Model / effort | Prompt contents (approx. size) | Tools granted | Runs per ticket/task |
|---|---|---|---|---|---|---|
| 1 | runner.py:743 `_slack_intake` | slack_intake | Haiku | Short instruction list (about 0.4k tokens). The bulk is the **channel history it reads** through the Slack MCP (every message since the last read, in N channels). | `slack_read_channel`, `slack_read_thread` | Global, not per ticket: every `slack_interval_hours` (2h). Re-reads the same window if the reply has no JSON array or a tool was denied. |
| 2 | runner.py:160 `step_new` | classify | Haiku | `classify.build_prompt` (classify.py:40): type list plus `issue_brief(max_comments=5)`. Description is capped at 6000 chars and each comment at 2000 chars, so at most about 16k chars (about 1-4k tokens). | None allowed (writes and Bash denied). The full tool catalogue is still loaded (see §2). | 1 per ticket. Retried on exception up to `max_failures`=3. |
| 3 | runner.py:211 → 188 `step_investigate(plan_only)` | investigate (effort forced to `medium`) | Opus medium | `investigate.build_prompt(plan_only=True)`: "read SKILL.md, do steps 1-2" plus `issue_brief(max_comments=None, attachments=files)`, which means **every comment** and the attachment list. Skill is 8 KB (about 2k tokens). The brief can be 5-20k tokens on long tickets. The session then **reads every attachment image**, the Slack thread and linked tickets (skill step 1). | Read/Grep/Glob/**Agent**; git log/show/blame; Jira, Confluence, Datadog and Slack read MCP tools; Edit in the state folder; `--add-dir` for 6 repos | 1 per ticket, because `checkins` defaults to `["plan"]` (config.py:152) |
| 4 | runner.py:269 `step_plan` (`change:` on plan) | investigate (plan_only) | Opus medium | Same as #3 plus the note. **Re-fetches the ticket and all comments and re-downloads attachments.** | Same as #3 | 1 per `change:` reply to the plan. No limit. |
| 5 | runner.py:218 → 188 `step_investigate` (full) | investigate | **Opus high** (`medium` in the `lower_effort` band) | `investigate.build_prompt`: "Read SKILL.md first and follow it exactly", plus the full brief (all comments) and the attachment list. "If findings.md exists, continue from it." | Same as #3 | 1 per ticket, **plus 1 per `partial` result** (the step stays `investigating` and reruns next run), **plus up to 3 on exceptions** (`max_failures`) |
| 6 | runner.py:311 `step_gate1` (`change:` on draft) | rework | Opus medium | **The same full investigation prompt** with the note appended. It re-fetches the ticket and all comments, re-downloads attachments and repeats "Read SKILL.md first and follow it exactly", so step 1 may collect everything again. | Same as #3 | 1 per `change:` reply. No limit (e.g. dry-run MES-5291 "change: rewrite in plain English"). |
| 7 | runner.py:434 `_plan_task` (from :484, :509) | task_plan | Opus medium | `tasks.plan_prompt`: the ask, Slack link, canary check rules and DATA_RULE (about 1k tokens). The session reads the Slack thread, code and canary. | Full investigation tool set (`mixed`) plus the canary dir | 1 per task, plus 1 per plan `change:`, plus retries |
| 8 | runner.py:583 `_task_work` (from :571) | task_work | **Opus high** | `tasks.work_prompt`: the ask, approved plan, check results and MR file paths (1-5k tokens). The session re-reads the sources. | Kind-filtered tool set | 1 per task |
| 9 | runner.py:583 (from :682) | task_rework | Opus medium | Same as #8 plus the note (the one-off script needs a `change:`) | Same as #8 | 1 per one-off `change:` |
| 10 | runner.py:583 (from :636) | task_rework | Opus medium | Same as #8 plus the note (the draft needs a `change:`) | Same as #8 | 1 per draft `change:` within `followup_days`=3 |
| 11 | runner.py:583 (from :718) `step_task_writeup` | task_work (`writeup_only`) | **Opus high** | Same prompt: "checks have run, write the reply". This is pure summarisation of the check notes. | Full kind tool set (still allowed to re-investigate) | 1 per task with a one-off check |

**Budget-band behaviour** (budget.py:47, runner.py:88). Bands are measured against `daily_cap_usd`=20.

| Band | Share of cap | What happens |
|---|---|---|
| `normal` | under 50% | Nothing changes. |
| `lower_effort` | 50-75% | Only full and rework investigations drop one effort level. The **model never changes.** |
| `no_new_investigations` | 75-90% | Blocks plan, investigate, rework and every task step. |
| `blocked` | 90% and above | Also blocks classify and slack intake. |

**Per-call cap:** `--max-budget-usd` is set to the *whole remaining daily budget* divided by the number of parallel workers (runner.py:101). One investigation can therefore spend up to about $20. The $10.31 call shows this tail is real.

---

## 2. Is the same context sent more than once?

| Path | Re-sent? | Evidence |
|---|---|---|
| Plan check-in → full investigation | **Yes.** It starts a new session (no `--resume`). It re-fetches the ticket, every comment and the attachment list (runner.py:181-186), and tells the model to "Read SKILL.md first and follow it exactly", whose step 1 says to read every attachment, the Slack thread and linked tickets. `findings.md` (Inputs, QA THINKING, Plan) from the plan session helps only to the extent the model chooses to "continue from it". | investigate.py:102-107, SKILL.md step 1 |
| `change:` on the draft (rework) | **Yes, all of it.** The prompt is the investigation prompt plus a note: full brief, all comments, attachments, the skill, and every read tool. A wording-only change ("rewrite in plain English") pays for an Opus agent session that can redo the investigation. | runner.py:173-191, investigate.py:88-91 |
| `change:` on the plan | **Yes.** Same as above, in plan-only mode. | runner.py:269 |
| Partial → next run | It continues from `findings.md`, but resends the full brief and skill and re-downloads attachments. | runner.py:220-222 |
| Task writeup and task rework | The ask and plan are re-sent, which is fine because they are small. The full tool set lets the model re-read sources it already summarised in `findings.md`. | tasks.py:194-252 |
| **Per-call harness overhead** | **Yes, on every call.** None of `--bare`, `--tools`, `--strict-mcp-config`, `--mcp-config`, `--setting-sources`, `--disable-slash-commands` or `--system-prompt` is passed (claude_call.py:37-50). So every headless call loads the full Claude Code system prompt, all built-in tool schemas, every claude.ai connector (hundreds of MCP tool names), every installed plugin's skill list, and the user CLAUDE.md files. `--allowedTools` only controls **permission**. It does not remove tool definitions from the context. | claude_call.py:39 |

**Why Haiku classify costs $0.03-0.07** (an inference; it must be confirmed by logging tokens):
- The classify prompt itself is at most about 4k tokens, which is about $0.004 of Haiku input. Output is about 50 tokens, which is negligible.
- The remaining $0.025-0.065 is consistent with about 20-50k tokens of harness preamble (system prompt, tool catalogue and skill listing) written to cache at $1.25/MTok on a cold cache.
- There may also be extra turns where Haiku tries a tool that `dontAsk` refuses.

On Opus the same preamble is paid again on **every turn** of a long session: a cache read at $0.20/MTok each turn, plus a $5/MTok write the first time.

**What the JSON result contains:**
- Today `claude_call.py` reads only `result`, `total_cost_usd`, `is_error` and `permission_denials`. The test fakes contain only these fields.
- The `claude -p --output-format json` result object also carries `num_turns`, `duration_ms`, `duration_api_ms`, `session_id` and `usage` (`input_tokens`, `output_tokens`, `cache_creation_input_tokens`, `cache_read_input_tokens`).
- It also carries `modelUsage`, a per-model map (main model plus any subagent or fallback model) with `inputTokens`, `outputTokens`, `cacheReadInputTokens`, `cacheCreationInputTokens` and `costUSD`.

All of these can be logged with a few lines in `ClaudeResult` and `budget.record`. Verify the field names against one real output before relying on them, because the tests do not cover them. `modelUsage` is the only way to see what **Agent subagents** cost: they run on the parent model unless overridden.

---

## 3. Which steps need deep reasoning

| Step | Nature | Needs deep reasoning? |
|---|---|---|
| slack_intake | Filter messages by mention, then extract key, ts and summary | No. Extraction. It could be **deterministic**: `SlackClient.history` (slack.py:46) plus a regex for `<@user>` or `<!subteam^>`, if the bot is in the channels. |
| classify | 5-way label | No. Classification. |
| Plan check-in | Read inputs and write a 120-word plan | Mostly no: extraction and summarisation, with some judgement about where to look. |
| Investigation | Correlate code, logs and tickets; find root cause; verify claims | **Sometimes.** Simple questions (feature behaviour, config) are mid-tier work. Cross-service, race, carrier or architecture issues are deep work. |
| Rework, wording or format only | Rewrite a draft | No. Text editing. |
| Rework, new evidence ("also check X") | Targeted investigation | Mid tier, with state passed in |
| task_plan | Decide the kind and list checks and MRs | No. Classification plus extraction. |
| task_work | Depends on the kind: answer, code reading or a one-off script | Mid tier by default; deep only for complex code questions |
| task writeup | Summarise check results | No. Summarisation. |
| Phase 3 | Deterministic | No LLM |

---

## 4. Loops and retries that multiply tokens

| Loop | Multiplier today | Bound |
|---|---|---|
| Exception in any Claude step | Full rerun of the step on the next run. On a timeout, the **whole remaining budget is charged** to the log (claude_call.py:57-61), which can push the day into `blocked` with no real spend. | `max_failures`=3 |
| `partial` investigation | A new full session every run (prompt, brief, skill, attachments and preamble again) | **None** except the budget band |
| `change:` on plan or draft | A full Opus session per reply | **None**. Draft rework is blocked only at the 75% band. |
| Task draft `change:` | A full Opus session per reply | `followup_days`=3 |
| Plan check-in then investigation | Input collection done twice | 1x per ticket |
| Agent subagents inside the investigation | Each subagent has its own context and preamble on the parent model (Opus) | Model's choice |
| Parallel investigations | 3 workers × per-call cap of remaining/3 | Daily cap |
| slack_intake re-read | The same window is read again after a bad JSON reply or a denied tool | Every 2h |

---

## 5. Model table

| Current model | Workflow step | Why expensive | Recommended model | Expected quality impact | Expected cost impact |
|---|---|---|---|---|---|
| Haiku | slack_intake | Harness preamble on every call; channel dump through MCP | Haiku, lean flags. Or no LLM at all (Slack API plus regex) if the bot can read the channels. | None. Regex is stricter and deterministic. | $0.065 → about $0.01 (lean) or $0. That is about $0.5-0.8 a day at 2h intervals. |
| Haiku | classify | Preamble is about 80-90% of cost (inferred) | Haiku, `--tools ""`, `--strict-mcp-config`, `--disable-slash-commands` (or `--bare` with an API key) | None | $0.05 → about $0.005-0.01 per ticket |
| Opus medium | Plan check-in | Opus agent session; collects all inputs | **Sonnet medium**, writing `state.json` (§7) | Low. The plan is reviewed by the person. | $0.98 → about $0.45 |
| Opus medium | Plan `change:` | Full re-collection | **Sonnet low**, given the state plus the note; read tools only if the note asks for new sources | Low | about $1 → about $0.1-0.3 |
| **Opus high** | Full investigation | Long tool-heavy session at the top price; redoes the plan's reading; Opus subagents | **Sonnet high** by default, with escalation to Opus (§7). Subagents on Haiku or Sonnet. Starts from `state.json`. | Medium risk for hard bugs. It is mitigated by escalation signals and an Opus "verify" pass when confidence is low or a code fix is needed. Measure before switching (§7). | avg $5.80 → about $2.5-3.0 (non-escalated) |
| Opus medium | Rework, wording only | Full investigation prompt and tools for a text edit | **Sonnet low**, no tools; input is draft, findings and note | None | about $1.5-3 (est.) → about $0.05-0.15 |
| Opus medium | Rework, new evidence | Full re-collection | **Sonnet medium** with state, tools enabled. Opus only if the original run had escalated. | Low | about $2-3 → about $0.8 |
| Opus medium | task_plan | Opus agent session to choose a kind | **Sonnet medium**. Haiku is not recommended because the task must pick canary checks that exist. | Low | about $1 → about $0.45 |
| Opus high | task_work | Opus at high effort for any ask | **Sonnet high**; escalate to Opus for kind=code questions that need deep analysis | Low to medium | about $3-6 (est.) → about $1.5-2.5 |
| Opus medium | task_rework | Full session | Sonnet low or medium (see rework rows) | Low | about 60-90% less |
| **Opus high** | Task writeup (`writeup_only`) | Opus high used for summarisation | **Sonnet low**, Read in the state folder only | None | about $2 (est.) → about $0.1-0.2 |
| none | Phase 3 validation | — | unchanged (no LLM) | — | $0 |

---

## 6. Top 3 savings, ranked by dollars

1. **Default investigation to Sonnet and escalate to Opus only on signals** (rows 3 and 5).
   - Investigation is about 97% of measured spend: $17.39 of $17.89 in the dry run, $0.98 of $1.11 live.
   - Sonnet costs half of Opus per token (all four token classes). Starting from state and moving subagents to Haiku cuts turns further.
   - **Estimated saving: about $3 per ticket (about 50%), on roughly 80% of tickets.** The tail is capped by a per-step budget (§7).
2. **Make `change:` rework and the task writeup cheap text calls on compact state** (rows 4, 6, 9-11).
   - Today each `change:` is a full Opus agent session that resends everything and may re-investigate. The pending dry-run "rewrite in plain English" on MES-5291 is a pure text edit.
   - **Estimated saving: about $1.5-3 per change request (90%+), plus about $2 per task writeup.** These are estimates: no rework call has been measured yet. Log tokens first.
3. **Stop collecting inputs twice, and cap each step.**
   - The plan session's output (inputs, ids, time window, plan) becomes `state.json`. The full investigation reads it and is told not to repeat step 1 except for gaps. This saves about $0.5-1.5 per ticket, roughly the reading cost the plan already paid ($0.98).
   - Separately, replace "remaining daily budget" as the per-call `--max-budget-usd` with a per-step cap (e.g. investigate $4, escalation $6, rework $1, classify $0.05). This removes the $10 tail and the "timeout charges the whole remaining budget" accounting hole.

Small fix that is still worth doing: **lean headless flags** for Haiku calls. It saves about $0.04 per classify and $0.05 per intake, which is about $0.7-1 a day and **zero quality risk**. It also shrinks the per-turn preamble on long sessions, but only where the tools can be listed explicitly. Note that `--strict-mcp-config` and `--bare` drop the claude.ai connectors, so they apply only to calls that need no MCP: classify and the text-only reworks. For MCP calls, use `--tools` to limit built-ins and `--disable-slash-commands` to drop the skill listing.

---

## 7. Routing design for this codebase

### 7.1 Step → tier

| Step (`settings.yaml` key) | Tier | Effort | Tools |
|---|---|---|---|
| `slack_intake` | Haiku (or no LLM) | — | Slack read only; `--disable-slash-commands` |
| `classify` | Haiku | — | `--tools ""` `--strict-mcp-config` `--disable-slash-commands` |
| `plan` (new key, split from `investigate`) | Sonnet | medium | Investigation read tools |
| `investigate` | Sonnet | high | Investigation read tools; subagents on Haiku via `CLAUDE_CODE_SUBAGENT_MODEL` (check that this env var works in your CLI version) |
| `investigate_deep` (new) | Opus | high | Same tools, **starting from `state.json` plus `findings.md`** |
| `rework_text` (new; picked when the note has no new-evidence words and asks about wording, length, tone or format) | Sonnet | low | No tools; input is the draft, `findings.md` and the note; output is the new draft |
| `rework` | Sonnet (Opus if the ticket escalated) | medium | Read tools plus state |
| `task_plan` | Sonnet | medium | Kind tools |
| `task_work` | Sonnet (Opus on escalation) | high | Kind tools |
| `task_rework` / writeup | Sonnet | low | Read in the state folder only |

**Model alternative to measure, from the claude-api guidance:** before building a cascade, compare **Opus at medium** with **Sonnet at high** on the same tickets. A single model keeps one cache namespace, and Opus medium already gave a usable plan for $0.98. Choose by **cost per finished ticket**: approved drafts, `change:` count and escalations. Do not choose by cost per call.

### 7.2 Escalation signal (Sonnet writes it in result.json)

```json
{"status": "done|partial|plan", "needs_deeper": true,
 "escalation": {"reason": "conflicting_evidence|distributed_or_race|architecture|repeated_failure|high_risk_prod|low_confidence_fix",
                "detail": "<one sentence>", "what_opus_should_check": ["<concrete item>"]}}
```

Set `needs_deeper` only when at least one of these holds:
- Evidence conflicts across systems (e.g. Datadog says delivered, carrier says rejected, UI shows failed) and two passes did not reconcile it.
- The suspected cause is a race, ordering, retry or idempotency issue across services or queues.
- The fix needs an architecture or contract change across more than one repo.
- A previous investigation of this ticket was `partial` twice or failed.
- Production impact is high: data loss, wrong customer data shown, billing, or many accounts.
- `needs_code_fix: true` with `confidence != "high"`.

The runner can also escalate on its own when:
- the investigation returns `partial` twice, or
- `needs_code_fix` is true and `unverified_claims > 0` on a bug. In that case the escalation is an Opus **verify pass** over `findings.md`, not a fresh investigation.

### 7.3 Stop conditions to add to prompts

- Stop when the root cause is **verified** in code and data and every claim in the draft is verified or listed as an open question. Do not keep searching for confirmations you already have.
- Stop after N tool calls without new evidence (e.g. 15). Write `partial` with what is missing.
- Plan: stop after inputs, QA THINKING and plan. Never query logs.
- Rework (text): change only the draft. Never call tools.
- If the plan exists in `state.json`, do not redo step 1. Read only the inputs listed under `missing`.
- Escalate (`needs_deeper`) instead of looping when §7.2 holds.

### 7.4 Compact state (`state/<KEY>/state_ctx.json`, written by every stage)

```json
{
  "ticket": {"key": "MES-1001", "summary": "", "type": "bug", "reporter": "", "links": [], "ids": {"company": "", "line": "", "message": []}, "time_window_utc": ["", ""]},
  "problem": "<what is claimed, 2-3 sentences>",
  "classification": {"type": "bug|question", "reason": "", "risk": "low|medium|high"},
  "inputs_read": [{"source": "jira-comment|attachment|slack|linked-ticket", "ref": "", "takeaway": ""}],
  "missing": ["<inputs still not seen>"],
  "plan": ["<check>"],
  "root_cause": {"statement": "", "status": "verified|inferred|unknown"},
  "changed_files": [{"repo": "", "path": "", "line": 0, "why": ""}],
  "tests_run": [{"name": "", "where": "local|preview|staging", "result": "pass|fail", "out_dir": ""}],
  "test_results": "<one-line summary>",
  "evidence": [{"claim": "", "kind": "datadog|code|screenshot", "link": "", "verified": true}],
  "remaining_risks": [""],
  "open_questions": [""],
  "confidence": "high|medium|low",
  "escalation": {"needs_deeper": false, "reason": null},
  "history": [{"stage": "plan|investigate|rework|escalate", "model": "", "cost_usd": 0}]
}
```

Where it replaces resending context:

| Stage | Today | With state |
|---|---|---|
| Full investigation after plan | Full brief, all comments and attachment list; step 1 redone | `state_ctx.json` plus the **new comments since the plan** (filter by `created`). Read attachments only if listed in `missing`. |
| Rework | Full brief, skill and tools | Text-only: draft plus findings plus note. Evidence rework: state plus note plus tools. |
| Opus escalation | (would be) a fresh investigation | State plus `findings.md` plus `escalation.what_opus_should_check` |
| Task writeup | Plan plus check notes, full tools | State plus check notes, no tools |
| Phase 3 Jira report (future) | — | `tests_run` and `test_results` come straight from state |

### 7.5 Budget-aware routing (code-enforced in `_ask_claude`)

| Band (share of `daily_cap_usd`) | Rule |
|---|---|
| under 50% | Normal routing. Opus is allowed only with an escalation reason (from result.json or a runner rule). |
| 50-75% | Use the cheapest suitable tier: Sonnet effort −1, text reworks always Sonnet low. **Opus only for `high_risk_prod` or `repeated_failure`.** |
| 75-90% | No new investigations (as today). **Still allow** text reworks (Sonnet low, about $0.1), classify and plan on Sonnet. Opus is blocked and the ticket is queued with a DM. |
| 90% and above | Blocked, except classify (so data-change detection and routing still run). |
| Always | Never skip validation: Phase 3 canary checks have no LLM and stay unaffected. Never downgrade a "verify claims" pass to skip verification. If the pass cannot run, the draft stays at `always_ask`. |

Per-call cap: `min(step_cap, remaining / workers)`. Step caps: classify $0.10, intake $0.15, plan $1, investigate $4, investigate_deep $7, rework_text $0.30, rework $1.5, task_plan $1, task_work $3.

On timeout, charge the step cap, not the whole remaining budget.

### 7.6 Per-call log line (`_costs.jsonl`)

```json
{"at": "", "date": "", "key": "", "step": "investigate", "model": "claude-sonnet-5-5", "effort": "high",
 "route_reason": "default|escalation:<reason>|budget_downgrade|text_only_rework", "escalated": false,
 "budget_band": "normal", "budget_decision": "allowed|downgraded|blocked_opus|queued", "spent_before_usd": 0, "call_cap_usd": 4.0,
 "input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
 "model_usage": {"<model>": {"in": 0, "out": 0, "cache_read": 0, "cache_write": 0, "cost_usd": 0}},
 "num_turns": 0, "duration_s": 0, "cost_usd": 0, "outcome": "ok|partial|error|needs_deeper", "attempt": 1}
```

`budget.spent_today` keeps working unchanged because it reads only `date` and `cost_usd`.

---

## 8. Cost per workflow (today vs proposed)

**Assumptions:**
- The plan check-in is on (the default).
- Today a full investigation averages $5.80, or $7 for a bug, which sits at the upper half of the measured range.
- One `change:` per ticket on average, today costing about $2.
- Sonnet uses the same or slightly more turns than Opus. Net about 50% per call.
- About 20% of bugs escalate.
- The **proposed figures are estimates** until token logging confirms them.

| Workflow | Today | Proposed | Notes |
|---|---|---|---|
| Normal QUESTION ticket | classify $0.05 + plan $0.98 + investigate $5.80 + 1 change $2 = **about $8.8** | classify $0.01 + plan (Sonnet) $0.45 + investigate (Sonnet, from state) $2.3 + text rework $0.1 = **about $2.9** | Dry-run question MES-5385 cost $10.31 alone, so today's tail is higher. |
| Normal BUG investigation | $0.05 + $0.98 + $7 + $2 = **about $10** | $0.01 + $0.45 + $3.0 + $0.1 = **about $3.6** (about $4.4 if the rework needs new evidence) | |
| BUG that needs a fix | **The agent does not implement code fixes.** The investigation flags `needs_code_fix`; a human writes the fix. Phase 3 then validates the MR on preview and staging over `watch_days`=3 **with no Claude calls ($0 LLM)**. Total = BUG investigation, **about $10**. | **about $3.6**, plus $0 for Phase 3 | If a task is used to check the fix (task_plan, task_work and possibly writeup): today about $1 + $4 + $2 = about $7 (estimated, unmeasured); proposed about $0.45 + $2 + $0.15 = about $2.6. |
| BUG that needs Opus | All Opus already: about $10. Tail ≤ remaining cap (seen $10.31 for one call; partial or retry can add $3-10). | Sonnet pass until `needs_deeper` about $1.5 + Opus from state (no re-collection) about $4.5 + plan and classify $0.5 = **about $6.5** | Saves about $3.5. Mainly removes the duplicated collection and caps the tail at $7 per escalation. |
| 3-day MR review-comment watch | **Not implemented.** Phase 3 watches pipelines and deploys only, with no LLM, so $0. | **Projected:** poll the GitLab API every 30 min during working hours (about 20 polls a day × 3 days = 60 polls, $0 because it is deterministic). Call Haiku **only when a new comment arrives** (assume 10 comments in 3 days): lean flags 10 × $0.006 = **$0.06**, or 10 × $0.05 = $0.50 with today's flags. Sonnet low drafts a reply for actionable comments only (assume 3 × $0.15 = $0.45). **Total about $0.5** (about $0.95 with today's flags). | If Haiku ran on every poll instead of on new comments only: 60 × $0.05 = $3. Gate it in code. |

**Daily view:** with 3 tickets a day plus intake every 2h, the cost goes from about $27 today down to about $10-11 under the proposed routing. Today's $27 is already over the $20 cap, so the third ticket waits for the next day.

---

## Next step before switching models

1. Log tokens, `num_turns` and `modelUsage` (§7.6) for a few days, so the preamble share and the rework cost are measured rather than inferred.
2. Replay 3-5 already-reviewed tickets (e.g. the dry-run set) on Sonnet high and on Opus medium, using the same prompt.
3. Compare draft quality against the approved Opus drafts, plus `confidence`, `unverified_claims` and cost.
4. Then flip the defaults.
