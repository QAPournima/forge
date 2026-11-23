"""One scheduled run: find new tickets, move each ticket one step forward, then exit.

    .venv/bin/python -m cdo_agent.runner              # normal run (launchd)
    .venv/bin/python -m cdo_agent.runner --dry-run    # state-dry-run/, DMs only, no Jira writes
    .venv/bin/python -m cdo_agent.runner --add MES-1  # add an existing ticket, then exit
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from decimal import Decimal
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from cdo_agent import (attachments, budget, classify, control, daily_status, gate1, gitlab, idle, intake, investigate,
                       localrun, notes, phase2, phase3, reply_intent, routing, slack_intake, state_ctx, tasks, validation)
from cdo_agent.adf import md_to_adf
from cdo_agent.classify import data_change_request
from cdo_agent.claude_call import ClaudeError, ClaudeResult, run_claude
from cdo_agent.config import Config, ConfigError, load_config
from cdo_agent.jira import JiraClient, assignee_id, comments_since, issue_brief
from cdo_agent.slack import SlackClient
from cdo_agent.state import AlreadyRunning, StateStore, TicketState

ROOT = Path(__file__).resolve().parents[1]
KEY_RE = re.compile(r"^[A-Z][A-Z0-9]+-\d+$")
SKILL = ROOT / "skills" / "investigate-ticket" / "SKILL.md"


@dataclass
class Ctx:
    cfg: Config
    store: StateStore
    jira: object
    slack: object
    claude: Callable
    now: datetime
    dry_run: bool
    slack_user_id: str = ""
    jira_account_id: str = ""
    log: list = field(default_factory=list)
    budget_share: int = 1  # how many investigations share what's left of today's budget right now
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)  # Slack posts, log, cost file
    gitlab_api: Callable = field(default=gitlab.glab_api, repr=False)
    run_proc: Callable = field(default=subprocess.run, repr=False)
    task_slot: str = ""  # the one task doing Claude or canary work in this run
    local_spawn: Callable = field(default=localrun.spawn, repr=False)  # Phase 2: start the app for the local check
    local_probe: Callable = field(default=localrun.probe, repr=False)  # Phase 2: is the app answering yet

    def say(self, msg: str) -> None:
        with self.lock:
            self.log.append(msg)
            print(f"{self.now.isoformat(timespec='seconds')} {msg}", flush=True)

    def reassigned(self, st: TicketState, thread: tuple[str, str], what: str = "post anything"
                   ) -> tuple[bool, str | None]:
        """The stop rule for every Jira write and every check run: if the ticket now belongs to someone else,
        stop (step needs_you) and tell the person. Returns (stopped, current assignee)."""
        owner = assignee_id(self.jira.get_issue(st.key))
        if owner not in (None, self.jira_account_id):
            st.step = "needs_you"
            self.dm(f"{st.key} is now assigned to someone else, so I did not {what}.", thread)
            return True, owner
        return False, owner

    def url(self, key: str) -> str:
        return f"{self.cfg.jira_base_url}/browse/{key}"

    def dm(self, text: str, thread: tuple[str, str] | None = None) -> tuple[str, str]:
        with self.lock:
            return self._dm(text, thread)

    def _dm(self, text: str, thread: tuple[str, str] | None = None) -> tuple[str, str]:
        if self.dry_run:
            text = f"[DRY RUN] {text}"
        text = gate1.AGENT_MARK + text
        if thread:
            return self.slack.post_dm(thread[0], text, thread_ts=thread[1])
        # A personal review channel if set (the bot must be a member), otherwise a DM to the person.
        return self.slack.post_dm(self.cfg.review_channel_id or self.slack_user_id, text)


def _band(ctx: Ctx) -> str:
    return budget.band(budget.spent_today(ctx.store.costs_path, ctx.now.date()), ctx.cfg.daily_cap_usd)


def _ask_claude(ctx: Ctx, step: str, key: str, prompt: str, cwd: Path, *, deny: tuple[str, ...], tools=(),
                add_dirs=(), effort=None, st: TicketState | None = None, escalation_reason: str | None = None,
                ticket_escalated: bool = False, if_blocked: str | None = None,
                timeout_s: int | None = None) -> ClaudeResult:
    """if_blocked: what to do when an Opus step is not allowed now. None = route() falls back to Sonnet for the same
    work; "queue" = wait (BudgetQueued); another step name = use that step instead."""
    if not deny:
        raise ValueError(f"{step}: every Claude call needs a deny list")
    with ctx.lock:
        spent = budget.spent_today(ctx.store.costs_path, ctx.now.date())
    rt = routing.route(step, spent=spent, cap=ctx.cfg.daily_cap_usd, cfg=ctx.cfg,
                       escalation_reason=escalation_reason, ticket_escalated=ticket_escalated)
    if rt.budget_decision == "blocked_opus" and if_blocked and if_blocked != "queue":
        rt = routing.route(if_blocked, spent=spent, cap=ctx.cfg.daily_cap_usd, cfg=ctx.cfg)
    elif rt.budget_decision == "blocked_opus" and if_blocked == "queue":
        rt = replace(rt, call_cap=0.0, reason="queued", budget_decision="queued", step=step)
    model, step = rt.model, rt.step
    effort = effort or rt.effort
    # Parallel investigations split what's left, so together they can't pass the daily cap. The call is also
    # capped by its step; a timeout or crash with unknown cost charges that cap, not everything left.
    remaining = max(ctx.cfg.daily_cap_usd - spent, 0.0) / max(ctx.budget_share, 1)
    call_cap = min(rt.call_cap, remaining)
    logged = {"route_reason": rt.reason, "escalated": rt.escalated, "budget_band": rt.budget_band,
              "budget_decision": rt.budget_decision, "spent_before_usd": spent, "call_cap_usd": round(call_cap, 4)}
    if rt.budget_decision == "queued":
        with ctx.lock:
            budget.record(ctx.store.costs_path, key=key, step=step, model=model, effort=effort, cost_usd=0.0,
                          now=ctx.now, extra={**logged, "outcome": "queued"})
        raise routing.BudgetQueued(f"{key}: {step} waits, budget band {rt.budget_band}")
    try:
        longer = {"timeout_s": timeout_s} if timeout_s else {}   # only the Phase 2 fix session asks for more time
        res = ctx.claude(prompt, model, effort=effort, allowed_tools=tools, disallowed_tools=deny,
                         add_dirs=add_dirs, cwd=cwd, max_budget_usd=call_cap, **longer)
    except ClaudeError as e:
        with ctx.lock:
            budget.record(ctx.store.costs_path, key=key, step=step, model=model, effort=effort,
                          cost_usd=e.cost_usd, now=ctx.now, extra={**logged, **e.usage, "outcome": "error"})
        raise
    with ctx.lock:
        budget.record(ctx.store.costs_path, key=key, step=step, model=model, effort=effort,
                      cost_usd=res.cost_usd, now=ctx.now, extra={**logged, **res.usage, "outcome": "ok"})
    if res.denied_tools:  # a hint only: the session tried these and was refused
        note = f"denied tools: {', '.join(res.denied_tools)}"
        ctx.say(f"{key}: {step} {note}")
        if st is not None:
            st.log(note, ctx.now)
    return res


def _add(ctx: Ctx, key: str, source: str, link: str = "", issue_type: str = "") -> None:
    if not ctx.store.exists(key):
        st = TicketState(key, source=source, source_link=link, issue_type=issue_type)
        st.log(f"found via {source}", ctx.now)
        ctx.store.save(st)
        ctx.say(f"{key}: new ticket (via {source})")


def _skip_data_change(ctx: Ctx, st: TicketState, why: str) -> None:
    why = classify.short_reason(why)
    st.ticket_type = "data_change"
    st.reason = f"asks for a customer data change ({why}); a human must handle it"
    st.log(f"data change request ({why}): skipped, needs a human", ctx.now)
    st.step = "skipped_needs_human"
    ctx.dm(f":no_entry: *{st.key}* asks for a customer data change ({why}). Only a human handles that, "
           f"so I've skipped it. {ctx.url(st.key)}")


def _data_change_in_reply(ctx: Ctx, st: TicketState, note: str, thread: tuple[str, str]) -> bool:
    """A `change:` reply that asks for a data change is never reworked: human-only, ticket left to the person."""
    phrase = data_change_request(note)
    if not phrase:
        return False
    st.log(f"change reply asks for a data change ({phrase}): not reworked, needs a human", ctx.now)
    st.step = "skipped_needs_human"
    ctx.dm("Data changes are human-only, so I did not rework this. I'm leaving the ticket to you.", thread)
    return True


def step_new(ctx: Ctx, st: TicketState) -> None:
    issue = ctx.jira.get_issue(st.key)
    st.summary = (issue.get("fields") or {}).get("summary", "")
    brief = issue_brief(issue)
    phrase = data_change_request(brief)
    if phrase:
        _skip_data_change(ctx, st, phrase)
        return
    if _band(ctx) == "blocked":
        ctx.say(f"{st.key}: budget used up, classify later")
        return
    text = _ask_claude(ctx, "classify", st.key, classify.build_prompt(brief), ctx.store.dir(st.key),
                       deny=(*investigate.denied_tools(ctx.cfg.connectors), "Bash", "Edit", "Write"), st=st).text
    st.ticket_type, st.reason = classify.parse(text)
    st.log(f"classified {st.ticket_type}: {st.reason}", ctx.now)
    if st.ticket_type == "data_change":
        _skip_data_change(ctx, st, st.reason or "classified as data_change")
    elif st.ticket_type in ("operational", "unsure"):
        ctx.dm(f":raised_hand: *{st.key}* needs a human ({st.ticket_type}): {st.reason}\n{ctx.url(st.key)}")
        st.step = "skipped_needs_human"
    else:
        st.step = "classified"
        _pickup_note(ctx, st)


def _pickup_note(ctx: Ctx, st: TicketState) -> None:
    """One line in the review channel (never Jira) when a ticket goes to investigation. Classifying and planning are
    always separate runs, so the plan message is never the same-run notice. A look ask already got "On it" in its thread."""
    if st.pickup_noted or st.source == "ask":
        return
    then = ("I'll post my plan here on the next run." if _wants_plan_checkin(ctx, st)
            else "I'll post my draft here once I've investigated.")
    try:
        ctx.dm(f":eyes: *{st.key}* — {st.summary} picked up ({st.ticket_type}). {then}")
        st.pickup_noted = True
    except Exception as e:  # noqa: BLE001 -- a courtesy note: never fail the classification for it
        ctx.say(f"{st.key}: could not send the picked up note: {e}")


def _escalated(st: TicketState) -> bool:
    return st.escalation.get("status") == "done"


def _text_rework_possible(ctx: Ctx, st: TicketState, note: str) -> bool:
    """A wording-only note with a draft to rewrite (and the result it belongs to) needs no tools and no ticket."""
    d = ctx.store.dir(st.key)
    return routing.wording_only(note) and (d / "draft_comment.md").is_file() and (d / "result.json").is_file()


def _rework_waits(ctx: Ctx, st: TicketState, note: str) -> bool:
    """A `change:` reply can't be reworked now: only the text-only rework still runs when new investigations pause."""
    band = _band(ctx)
    waits = band == "blocked" if _text_rework_possible(ctx, st, note) else band in ("no_new_investigations", "blocked")
    if waits:
        ctx.say(f"{st.key}: change requested but budget band is {band}; retry next run")
    return waits


def _text_rework(ctx: Ctx, st: TicketState, note: str):
    d = ctx.store.dir(st.key)
    (d / "answers.md").unlink(missing_ok=True)
    findings = (d / "findings.md").read_text() if (d / "findings.md").is_file() else ""
    prompt = investigate.rewrite_prompt(st.key, (d / "draft_comment.md").read_text(), findings, note)
    res = _ask_claude(ctx, "rework_text", st.key, prompt, d, tools=(), deny=investigate.denied_tools(ctx.cfg.connectors),
                      st=st)
    draft, answers = investigate.split_rewrite(res.text)
    if not draft:
        raise RuntimeError("the text rework came back empty; the draft is unchanged")
    (d / "draft_comment.md").write_text(draft + "\n")
    if answers:
        (d / "answers.md").write_text(answers + "\n")
    state_ctx.stamp(d, "rework_text", ctx.cfg.model_for("rework_text")[0], res.cost_usd, ctx.now)
    out = investigate.read_outputs(d)
    if out is None:
        raise RuntimeError("the text rework found no result.json and draft_comment.md")
    return out


def _run_investigation(ctx: Ctx, st: TicketState, note: str | None = None, plan_only: bool = False):
    if note and not plan_only and _text_rework_possible(ctx, st, note):
        return _text_rework(ctx, st, note)
    stage = "plan" if plan_only else "rework" if note else "investigate"
    step, extra = stage, {}
    if stage == "rework" and _escalated(st):  # an escalated ticket keeps Opus for its reworks, budget permitting
        step, extra = "investigate_deep", {"ticket_escalated": True, "if_blocked": "rework"}
    d = ctx.store.dir(st.key)
    (d / "result.json").unlink(missing_ok=True)
    (d / "answers.md").unlink(missing_ok=True)   # only this rework's answers get posted
    issue = ctx.jira.get_issue(st.key)
    try:
        files = attachments.fetch_attachments(ctx.jira, issue, d / "attachments")
    except Exception as e:  # noqa: BLE001 -- screenshots help, but must never block the investigation
        ctx.say(f"{st.key}: could not download attachments ({type(e).__name__}: {e}); investigating without them")
        files = []
    known = None if plan_only else state_ctx.load(d)   # the compact state; missing or corrupt = full brief
    if known is None:
        prompt = investigate.build_prompt(st.key, issue_brief(issue, max_comments=None, attachments=files), SKILL, d,
                                          note, slack_link=st.source_link, plan_only=plan_only)
    else:
        prompt = investigate.build_prompt(st.key, "", SKILL, d, note, slack_link=st.source_link,
                                          state_ctx=state_ctx.render(known),
                                          new_comments=comments_since(issue, state_ctx.updated_at(d, known)))
    res = _ask_claude(ctx, step, st.key, prompt, d, tools=investigate.tools_for(d, ctx.cfg.connectors),
                      deny=investigate.denied_tools(ctx.cfg.connectors), add_dirs=investigate.add_dirs(ctx.cfg),
                      st=st, **extra)
    state_ctx.stamp(d, stage, ctx.cfg.model_for(step)[0], res.cost_usd, ctx.now)
    if plan_only:
        plan = investigate.read_plan(d)
        if plan is None:
            raise RuntimeError("plan phase ended without plan.md and result.json")
        return plan
    out = investigate.read_outputs(d)
    if out is None:
        raise RuntimeError("investigation ended without result.json and draft_comment.md")
    return out


def _escalation_reason(st: TicketState, out) -> str | None:
    """Why this investigation should go to an Opus verify pass, or None. A ticket is escalated once at most."""
    if st.escalation:
        return None
    if out.needs_deeper and out.escalation_reason:  # model output: only known reasons count, anything else is generic
        return out.escalation_reason if out.escalation_reason in routing.KNOWN_REASONS else "other"
    if out.partial:
        return "repeated_failure" if st.partials >= 2 else None
    if out.needs_code_fix and out.confidence != "high":
        return "low_confidence_fix"
    return None


def _log_once(ctx: Ctx, st: TicketState, event: str) -> None:
    if not st.history or st.history[-1]["event"] != event:
        st.log(event, ctx.now)


def _escalate(ctx: Ctx, st: TicketState, out, reason: str):
    """The Opus verify pass: state plus findings, not the full ticket. Any failure keeps the cheaper pass's output."""
    d = ctx.store.dir(st.key)
    known = state_ctx.load(d)
    result = d / "result.json"
    saved = {n: (d / n).read_text() for n in ("result.json", "draft_comment.md", "findings.md") if (d / n).is_file()}
    st.escalation = {"reason": reason, "at": ctx.now.isoformat(timespec="seconds"), "status": "running"}
    _log_once(ctx, st, f"escalating to the Opus verify pass ({reason})")
    prompt = investigate.verify_prompt(st.key, state_ctx.render(known) if known else "", out.findings, out.check_items,
                                       reason, SKILL, d, st.source_link)
    result.unlink(missing_ok=True)

    def keep_old(status: str, event: str):
        for n in ("result.json", "draft_comment.md", "findings.md"):
            if n in saved:
                (d / n).write_text(saved[n])
            else:
                (d / n).unlink(missing_ok=True)
        st.escalation = {} if status == "retry" else {**st.escalation, "status": status}
        _log_once(ctx, st, event)
        return out

    try:
        res = _ask_claude(ctx, "investigate_deep", st.key, prompt, d, tools=investigate.tools_for(d, ctx.cfg.connectors),
                          deny=investigate.denied_tools(ctx.cfg.connectors), add_dirs=investigate.add_dirs(ctx.cfg),
                          st=st, escalation_reason=reason, if_blocked="queue")
    except routing.BudgetQueued:
        # a finished investigation goes out as it is; a partial one waits and asks again next run
        return keep_old("retry" if out.partial else "skipped_budget",
                        "Opus verify pass skipped: the budget band does not allow it now")
    except ClaudeError as e:
        return keep_old("failed", f"Opus verify pass failed: {e}")
    state_ctx.stamp(d, "escalate", ctx.cfg.model_for("investigate_deep")[0], res.cost_usd, ctx.now,
                    escalation={"needs_deeper": True, "reason": reason})
    new = investigate.read_outputs(d)
    if new is None:
        return keep_old("no_result", "Opus verify pass wrote no result; keeping the first pass")
    st.escalation.update(status="done", cost_usd=round(res.cost_usd, 4))
    st.log(f"Opus verify pass done ({reason})", ctx.now)
    return new


def _wants_plan_checkin(ctx: Ctx, st: TicketState) -> bool:
    return "plan" in ctx.cfg.checkins and not st.plan_ok


def step_investigate(ctx: Ctx, st: TicketState) -> None:
    if _band(ctx) in ("no_new_investigations", "blocked"):
        ctx.say(f"{st.key}: budget band {_band(ctx)}, investigation waits")
        return
    if _wants_plan_checkin(ctx, st):
        plan = _run_investigation(ctx, st, plan_only=True)
        text = gate1.plan_text(st.key, ctx.url(st.key), st.summary, plan)
        if st.gate1.get("ts"):  # a direct ask: the plan goes in the ask message's thread
            asked = (st.gate1["channel"], st.gate1["ts"])
            thread = (asked[0], ctx.dm(text, asked)[1])
            st.gate1 = {"channel": asked[0], "ts": asked[1], "last_seen_ts": thread[1], "shown_ts": thread[1]}
        else:
            thread = ctx.dm(text)
            st.gate1 = {"channel": thread[0], "ts": thread[1], "last_seen_ts": thread[1], "shown_ts": thread[1]}
        st.step = "plan_pending"
        st.log("plan check-in sent", ctx.now)
        return
    st.step = "investigating"
    out = _run_investigation(ctx, st)
    if out.partial:
        st.partials += 1
    reason = _escalation_reason(st, out)
    if reason:
        out = _escalate(ctx, st, out, reason)
    if out.partial:
        st.log("investigation partial, continues next run", ctx.now)
        return
    st.needs_code_fix, st.repo = out.needs_code_fix, out.repo
    header = gate1.summary_text(st.key, ctx.url(st.key), st.summary, st.ticket_type or "", out.needs_code_fix)
    if st.gate1.get("ts"):  # the plan check-in already opened this ticket's thread
        thread = (st.gate1["channel"], st.gate1["ts"])
        ctx.dm(header, thread)
    else:
        thread = ctx.dm(header)
    draft_ts = _post_draft(ctx, out.draft, thread)
    # Replies sent while the investigation ran stay unread (a change: is acted on next run); only an approve
    # after the draft counts. Without a plan check-in there was no reply to keep, so the draft is the baseline.
    used = st.gate1.get("last_seen_ts") if st.gate1.get("ts") == thread[1] else None
    st.gate1 = {"channel": thread[0], "ts": thread[1], "last_seen_ts": used or draft_ts, "shown_ts": draft_ts,
                "sent_draft": out.draft}
    st.step = "gate1_pending"
    st.log("gate 1 draft sent", ctx.now)
    mode = ctx.cfg.attention.get("jira_comment", "always_ask")
    always_ask = _comment_only(ctx, st) or st.asked  # asked-for and other-team tickets never post without approve
    goes_alone = not always_ask and ((mode == "ask_when_unsure" and out.sure)
                                     or (mode == "just_tell_me" and out.confidence != "low"))
    if goes_alone:
        st.log(f"posting on its own ({mode}, confidence {out.confidence})", ctx.now)
        _publish(ctx, st, thread, approved_text=f"auto: {mode}", approved_ts=draft_ts,
                 note=f"Posted on its own (setting: {mode.replace('_', ' ')}; confidence {out.confidence}).")
    elif mode != "always_ask" and not always_ask:
        ctx.dm(f"I'm asking because I'm not sure enough to post on my own (confidence {out.confidence}, "
               f"{out.unverified_claims} unverified claim(s), {len(out.open_questions)} open question(s)).", thread)


@dataclass(frozen=True)
class Waiting:
    """What a step that waits for the person's reply tells them: the hint for a reply it can't use, and the note
    for an acknowledgement. `plan`: `ok` means go ahead (a plan); otherwise `ok` only acknowledges."""
    plan: bool
    hint: str
    what: str  # what did not happen, for the acknowledgement note
    replies: str  # what the person can still reply while it watches
    jira: bool = True  # says "nothing was posted to Jira" when it goes quiet after an acknowledgement
    noun: str = ""     # what goes quiet ("this fix"); with `nothing` it replaces the default wording
    nothing: str = ""  # what did not happen, e.g. " Nothing was pushed."
    questions: bool = False  # a draft thread: `question:` and free-text questions are answered in the thread


def _hours(n: float) -> str:
    return f"{n:g} working hour" + ("" if n == 1 else "s")


def _go_dormant(ctx: Ctx, st: TicketState, thread: tuple[str, str], w: Waiting, kind: str) -> None:
    """Stop polling a quiet thread: one line in it, then the step is `dormant` until `wake <KEY>`."""
    g = st.gate1
    this, nothing = ("this one", " Nothing was posted to Jira.") if w.jira else ("this task", "")
    if w.noun:
        this, nothing = w.noun, w.nothing
    if kind == "ack":
        reason = "acknowledged by the person; no new reply for the watch time"
        text = (f"Thanks — nothing new here for {_hours(ctx.cfg.ack_watch_hours)}, so I'm closing {this} as done."
                f"{nothing} If you need me on it again, post `wake {st.key}` in the review channel and I'll "
                f"resume from where we left off.")
    else:
        reason = f"no reply for {_hours(ctx.cfg.idle_hours)}"
        text = (f"No update from you here for the last {_hours(ctx.cfg.idle_hours)}, so I'm marking {this} as done "
                f"for now.{nothing} Whenever you want to pick it up again, post `wake {st.key}` "
                f"(or `can you take a look on this - {st.key}`) in the review channel and I'll resume from where "
                f"we left off.")
    ctx.dm(text, thread)
    g.update(dormant_from=st.step, dormant_kind=kind, dormant_at=ctx.now.isoformat(), reason_before=st.reason)
    st.reason = f"dormant ({kind}): {reason}"
    st.step = "dormant"
    st.log(f"dormant ({kind}): {reason}; `wake {st.key}` picks it up", ctx.now)


def _quiet(ctx: Ctx, g: dict) -> str | None:
    """"idle" or "ack" when the thread has been quiet for longer than its limit (working hours), else None."""
    last, kind = idle.last_activity(g)
    if last is None:
        return None
    since = datetime.fromtimestamp(last, tz=ctx.now.tzinfo)
    hours = idle.working_hours_between(since, ctx.now, ctx.cfg.weekdays, ctx.cfg.start_hour, ctx.cfg.end_hour)
    return kind if hours >= (ctx.cfg.ack_watch_hours if kind == "ack" else ctx.cfg.idle_hours) else None


def _acknowledged(ctx: Ctx, st: TicketState, replies: list[dict], thread: tuple[str, str], w: Waiting) -> bool:
    """The person said it is fine (text or their own thumbs-up) and nothing else since: one note, the clock for
    the watch starts, nothing is approved. True when there was a new acknowledgement."""
    g, uid = st.gate1, ctx.slack_user_id
    # An ack from before a wake or a hint is old news: only what came after counts.
    floor = max(g["last_seen_ts"], g.get("woke_ts") or "0", g.get("shown_ts") or "0", key=float)
    after = max(floor, g.get("ack_ts") or "0", key=float)
    text = gate1.newest_ack(replies, uid, after, ok_ack=not w.plan)
    reacted = gate1.reaction_ack(replies, uid, max(floor, g.get("hinted_ts") or "0", key=float),
                                 g.get("ack_ts") or "0")
    ts = max((t for t in (text and text["ts"], reacted) if t), key=float, default=None)
    if ts is None:
        return False
    _record_ack(ctx, st, thread, w, ts, text if text and text["ts"] == ts else None, text)
    return True


def _record_ack(ctx: Ctx, st: TicketState, thread: tuple[str, str], w: Waiting, ts: str, shown: dict | None,
                text: dict | None = None) -> None:
    """Note an acknowledgement once and start the watch clock. `shown`: the reply to quote in the log (None: a
    reaction); `text`: the acknowledging reply, which never gets a hint."""
    g = st.gate1
    if not g.get("ack_ts"):  # the note goes out once, before any state changes, so a failed post is retried
        ctx.dm(f"Noted — {w.what}. I'll keep watching this thread for {_hours(ctx.cfg.ack_watch_hours)} in case you "
               f"reply {w.replies} or a question, then stop.", thread)
        st.log("acknowledged: " + (f'"{shown["text"].strip()}"' if shown else "a reaction"), ctx.now)
    g["ack_ts"], g["ack_at"] = ts, f"{ctx.now.timestamp():.6f}"
    if text:
        g["hinted_ts"] = max(g.get("hinted_ts") or "0", text["ts"], key=float)  # never a hint for the ack itself


INTENT_TIMEOUT_S = 120
INTENT_MAX_REPLIES = 3  # newest replies read per run, at most (a long ramble thread must not run up calls)


def _reply_intent(ctx: Ctx, key: str, text: str, context: str) -> str:
    """change | question | ack | other. Any failure, bad JSON or timeout is "other" (today's hint). A budget wait
    raises BudgetQueued: not a failure, the caller tries again next run. Never approve or skip."""
    try:
        res = _ask_claude(ctx, reply_intent.STEP, key, reply_intent.build_prompt(text, context),
                          ctx.store.dir(key), deny=("Bash", "Edit", "Write", "Read", "Glob", "Grep", "WebFetch",
                                                    "WebSearch", "Task"), timeout_s=INTENT_TIMEOUT_S)
    except routing.BudgetQueued:
        raise
    except Exception as e:  # noqa: BLE001 -- fail closed
        ctx.say(f"{key}: reply intent failed ({str(e)[:120]}); treating it as other")
        return "other"
    return reply_intent.parse(res.text)


def _answered(w: "Waiting", g: dict) -> str | None:
    """Draft threads take `question:` replies; this is the ts of the newest one answered (None: not a draft thread)."""
    return (g.get("answered_ts") or "0") if w.questions else None


def _by_intent(ctx: Ctx, st: TicketState, replies: list[dict], thread: tuple[str, str], w: Waiting,
               *, can_ack: bool = True):
    """The person's newest reply that parse_reply and is_ack don't take, read by Haiku. Returns a `change`
    Decision (intent change or question), "ack" (noted like any acknowledgement), or None (other, failure, nothing
    new, or the budget makes it wait). Each reply is classified once: intent_ts moves past it, whatever the answer.
    Replies that only got the old hint (hinted_ts) are still new here; no new hint goes out for them."""
    g, uid = st.gate1, ctx.slack_user_id
    if ctx.dry_run:
        return None
    after = max(g.get("last_seen_ts") or g.get("ts") or "0", g.get("intent_ts") or "0", g.get("woke_ts") or "0", key=float)
    new = gate1.unrecognised_replies(replies, uid, after_ts=after, plan=w.plan, answered_ts=_answered(w, g))
    if not new:
        return None
    context = (f"{'a plan check-in' if w.plan else 'a draft or report for review'} waiting for the person; "
               f"they can reply {w.replies}, or skip. {w.what}.")
    for r in sorted(new, key=lambda r: float(r["ts"]), reverse=True)[:INTENT_MAX_REPLIES]:
        text = (r.get("text") or "").strip()
        if gate1.is_ack(text, ok_ack=not w.plan):
            continue
        try:
            intent = _reply_intent(ctx, st.key, text, context)
        except routing.BudgetQueued as e:
            ctx.say(f"{st.key}: reading the reply waits ({e}); tried again next run")
            return None  # intent_ts untouched
        if intent == "ack" and not can_ack:
            intent = "other"
        if intent == "question" and w.questions:   # a draft thread: answered in the thread, not put in the draft
            st.log(f"reply read as question: {text[:100]!r}", ctx.now)
            return gate1.Decision("question", text, r["ts"], text)   # intent_ts moves once it is answered
        if intent in ("change", "question"):
            g["intent_ts"] = max(g.get("intent_ts") or "0", r["ts"], key=float)
            g["hinted_ts"] = max(g.get("hinted_ts") or "0", r["ts"], key=float)
            st.log(f"reply read as {intent}: {text[:100]!r}", ctx.now)
            return gate1.Decision("change", reply_intent.note_for(intent, text), r["ts"], text)
        if intent == "ack":
            g["intent_ts"] = max(g.get("intent_ts") or "0", r["ts"], key=float)
            st.log(f"reply read as an acknowledgement: {text[:100]!r}", ctx.now)
            _record_ack(ctx, st, thread, w, r["ts"], r, r)
            return "ack"
    g["intent_ts"] = max(g.get("intent_ts") or "0", new[-1]["ts"], key=float)
    return None


@contextmanager
def _using(st: TicketState, ts: str):
    """The reply at `ts` is used up by the work in this block (the post at the end moves only shown_ts, so replies
    sent meanwhile are read next run). If the work raises, the reply is put back and the next run acts on it again."""
    g = st.gate1
    previous = g.get("last_seen_ts")
    g["last_seen_ts"] = max(previous or "0", ts, key=float)
    try:
        yield
    except Exception:
        g["last_seen_ts"] = previous
        raise


def _early_approve_note(ctx: Ctx, st: TicketState, replies: list[dict], thread: tuple[str, str], w: Waiting) -> None:
    """An approve (or plan `ok`) sent while the agent was still working, before the post now waiting: not used, and
    the person is told once, so they don't think it went ahead."""
    g = st.gate1
    early = gate1.early_approve(replies, ctx.slack_user_id, g["last_seen_ts"], g.get("shown_ts"), plan=w.plan)
    if early is None or float(early["ts"]) <= float(g.get("early_told_ts") or "0"):
        return
    word = "`ok`" if w.plan else "`approve`"
    ctx.dm(f"Your {word} came before my latest post above, so I didn't use it. Reply {word} again if that post "
           "looks right.", thread)
    g["early_told_ts"] = early["ts"]


def _poll_thread(ctx: Ctx, st: TicketState, thread: tuple[str, str], w: Waiting) -> gate1.Decision | None:
    """Read a thread that waits for the person: their newest approve / change: / skip (or `ok` on a plan), else None.
    No decision: an acknowledgement is noted (never approves anything); another reply gets one hint; a thread quiet
    for too long goes dormant. The one read here is also the last read before it goes dormant."""
    g, uid = st.gate1, ctx.slack_user_id
    replies = ctx.slack.replies(*thread)
    decision = gate1.latest_decision(replies, uid, after_ts=g["last_seen_ts"], plan=w.plan, shown_ts=g.get("shown_ts"),
                                     answered_ts=_answered(w, g))
    if decision is None:
        _early_approve_note(ctx, st, replies, thread, w)
    if decision is not None:
        g.pop("ack_ts", None), g.pop("ack_at", None)
        return gate1.with_followups(decision, replies, uid, g["last_seen_ts"], plan=w.plan,
                                    answered_ts=_answered(w, g))
    if _acknowledged(ctx, st, replies, thread, w):
        return None
    read = _by_intent(ctx, st, replies, thread, w)
    if isinstance(read, gate1.Decision):
        g.pop("ack_ts", None), g.pop("ack_at", None)
        return read
    if read == "ack":
        return None
    hinted = max(g.get("hinted_ts") or "0", g["last_seen_ts"], key=float)
    unknown = gate1.unrecognised_replies(replies, uid, after_ts=hinted, plan=w.plan, answered_ts=_answered(w, g))
    if unknown:
        ctx.dm(w.hint, thread)
        g["hinted_ts"] = unknown[-1]["ts"]
        g.pop("ack_ts", None), g.pop("ack_at", None)
        return None
    kind = _quiet(ctx, g)
    if kind:
        _go_dormant(ctx, st, thread, w, kind)
    return None


WAKE_CHOICES = {
    "plan_pending": "`ok` to go ahead with the plan, `change: <what to change>` to adjust it, or `skip` to leave the ticket to you",
    "gate1_pending": "`approve` to post it, `change: <what to change>` to rework the draft, `info: <details>` to give me "
                     "facts, `question: <your question>` to ask me something, or `skip` / `cancel` to leave the ticket to you",
    "fix_plan_pending": "`ok` to write the fix, `change: <what to change>` to adjust the plan, or `skip` to leave the fix to you",
    "fix_failed": "`change: <what to change>` to try again, or `skip` to leave the fix to you",
    "mr_review_pending": "`approve` to push and open the draft MR, `change: <what to change>` to rework the fix, or `skip` to leave it to you",
    "canary_review_pending": "`approve` to open the draft canary MR, `change: <what to change>` to rework it, or `skip` for no canary MR",
}


def _wake(ctx: Ctx, st: TicketState, ts: str, note: str = "") -> None:
    """Put a dormant ticket back on the step it was on and say so in its thread. Its replies from before count as
    before (last_seen_ts is untouched), so an approve is still used exactly once. `ts` starts the quiet clock again."""
    g = st.gate1
    step = g.get("dormant_from") or "gate1_pending"
    choices = WAKE_CHOICES.get(step) or {"task_plan_review": PLAN_CHOICES, "task_drafted": DRAFT_CHOICES,
                                         "task_oneoff_review": ONEOFF_CHOICES}.get(step, "`change:` or `skip`")
    ctx.dm(f"Picked this up again — reply here with {choices}.{note}", (g["channel"], g["ts"]))
    st.step = step
    st.reason = g.get("reason_before", st.reason)
    g["woke_ts"] = ts
    for k in ("ack_ts", "ack_at", "dormant_from", "dormant_kind", "dormant_at", "reason_before"):
        g.pop(k, None)
    st.log(f"woken by the person: back to {step}", ctx.now)


PLAN_WAIT = Waiting(
    plan=True, what="I haven't started the investigation", replies="`ok`, `change:`",
    hint="I didn't act on that. Reply in this thread with `ok` to go ahead with the plan, "
         "`change: <what to change>` to adjust it, or `skip` to leave the ticket to you.")
DRAFT_WAIT = Waiting(plan=False, hint=gate1.HINT, what="I didn't post anything to Jira",
                     replies="`approve`, `change:`", questions=True)
# Phase 2 (fix and MR) waiting steps. Only the fix plan takes `ok`; the reviews take only `approve`.
_FIX_NOTHING = " Nothing was pushed."
FIX_PLAN_WAIT = Waiting(
    plan=True, jira=False, noun="this fix", nothing=" No code was changed.", what="I haven't changed any code",
    replies="`ok`, `change:`",
    hint="I didn't act on that. Reply in this thread with `ok` to write the fix, `change: <what to change>` to adjust "
         "the plan, or `skip` to leave the fix to you.")
FIX_FAILED_WAIT = Waiting(
    plan=False, jira=False, noun="this fix", nothing=_FIX_NOTHING, what="I haven't pushed anything",
    replies="`change:`",
    hint="I didn't act on that. Reply in this thread with `change: <what to change>` to try again, or `skip` to leave "
         "the fix to you.")
MR_REVIEW_WAIT = Waiting(
    plan=False, jira=False, noun="this fix", nothing=_FIX_NOTHING, what="I haven't pushed anything",
    replies="`approve`, `change:`",
    hint="I didn't act on that. Reply in this thread with `approve` to push and open the draft MR, "
         "`change: <what to change>` to rework the fix, or `skip` to leave it to you.")
CANARY_WAIT = Waiting(
    plan=False, jira=False, noun="this canary change", nothing=_FIX_NOTHING, what="I haven't pushed anything",
    replies="`approve`, `change:`",
    hint="I didn't act on that. Reply in this thread with `approve` to open the draft canary MR, "
         "`change: <what to change>` to rework it, or `skip` for no canary MR.")


def step_plan(ctx: Ctx, st: TicketState) -> None:
    g = st.gate1
    thread = (g["channel"], g["ts"])
    decision = _poll_thread(ctx, st, thread, PLAN_WAIT)
    if decision is None:
        return
    st.log(f'user replied to the plan "{decision.text}"', ctx.now)
    g["last_seen_ts"] = decision.ts
    if decision.action == "skip":
        st.step = "skipped_by_user"
        ctx.dm("OK, leaving this ticket to you.", thread)
        return
    if decision.action == "change":
        if _data_change_in_reply(ctx, st, decision.note, thread):
            return
        if _band(ctx) in ("no_new_investigations", "blocked"):
            ctx.say(f"{st.key}: plan change requested but budget band is {_band(ctx)}; retry next run")
            return
        plan = _run_investigation(ctx, st, note=decision.note, plan_only=True)
        _, ts = ctx.dm(f"Updated plan:\n{plan}\nReply `ok` to go ahead.", thread)
        g["shown_ts"] = ts  # last_seen_ts stays on the change: replies sent meanwhile are read next run
        return
    st.plan_ok = True
    st.step = "classified"
    ctx.dm("Thanks, going ahead with the investigation.", thread)
    step_investigate(ctx, st)


REWORK_TITLE = "Updated draft Jira comment (with your change)"


def _post_draft(ctx: Ctx, draft: str, thread: tuple[str, str], title: str = "Draft Jira comment") -> str:
    """Post the draft into the thread; returns the last message ts (an approve counts only after it)."""
    ts = thread[1]
    for msg in gate1.draft_messages(draft, title=title):
        _, ts = ctx.dm(msg, thread)
    return ts


def step_gate1(ctx: Ctx, st: TicketState) -> None:
    g = st.gate1
    thread = (g["channel"], g["ts"])
    decision = _poll_thread(ctx, st, thread, DRAFT_WAIT)
    if decision is None:
        return
    st.log(f'user replied "{decision.text}"', ctx.now)
    if decision.action == "skip":
        st.step = "skipped_by_user"
        ctx.dm("OK, leaving this ticket to you.", thread)
        return
    if decision.action == "question":
        _answer_question(ctx, st, thread, decision)
        return
    if decision.action == "change":
        if _data_change_in_reply(ctx, st, decision.note, thread):
            return
        if _rework_waits(ctx, st, decision.note):
            return
        try:
            out = _run_investigation(ctx, st, note=decision.note)
        except routing.BudgetQueued:
            raise
        except Exception as e:
            _rework_failed_note(ctx, st, thread, e)
            raise
        g.pop("rework_failed_noted", None)
        if out.partial:
            return
        draft_ts = _post_draft(ctx, out.draft, thread, title=REWORK_TITLE)  # so it doesn't look like a repeat
        g["last_seen_ts"] = max(g["last_seen_ts"], decision.ts, key=float)  # replies sent meanwhile: next run
        g["shown_ts"] = draft_ts
        g["sent_draft"] = out.draft
        st.needs_code_fix, st.repo = out.needs_code_fix, out.repo or st.repo
        _post_answers(ctx, st, thread)
        return
    previous = g.get("last_seen_ts")
    g["last_seen_ts"] = decision.ts  # this approve is used up here; Phase 3 must never read it again
    try:
        _publish(ctx, st, thread, approved_text=decision.text, approved_ts=decision.ts)
    except Exception:
        g["last_seen_ts"] = previous  # not finished: the next run retries this approve (comment_id stops a 2nd post)
        raise


def _rework_failed_note(ctx: Ctx, st: TicketState, thread: tuple[str, str], error: Exception) -> None:
    """One short note per failure streak (the flag is cleared when a rework works); the retry logic is unchanged."""
    g = st.gate1
    if g.get("rework_failed_noted"):
        return
    try:
        ctx.dm(f":warning: The rework failed ({str(error)[:120]}); I'll try again on the next run.", thread)
        g["rework_failed_noted"] = True
    except Exception as e:  # noqa: BLE001 -- the note must never hide the real failure
        ctx.say(f"{st.key}: could not post the rework failure note: {e}")


def _post_answers(ctx: Ctx, st: TicketState, thread: tuple[str, str]) -> None:
    """The rework wrote answers to the person's questions to the bot (answers.md): post them, then delete the file."""
    f = ctx.store.dir(st.key) / "answers.md"
    if not f.is_file():
        return
    text = f.read_text().strip()
    f.unlink()
    if text:
        ctx.dm(f"*Answers to your questions:*\n{gate1.to_slack(text)}", thread)


ANSWER_TOOLS = ("Read", "Glob", "Grep")


def _answer_question(ctx: Ctx, st: TicketState, thread: tuple[str, str], decision: gate1.Decision) -> None:
    """Answer a question in the draft thread with a read-only session. The draft is never touched, the thread keeps
    waiting on it. The reply is marked answered only after the answer is posted (a failure is retried)."""
    g = st.gate1
    d = ctx.store.dir(st.key)
    read = lambda n: (d / n).read_text() if (d / n).is_file() else ""  # noqa: E731
    files = sorted(p.name for p in (d / "attachments").iterdir() if p.is_file()) if (d / "attachments").is_dir() else []
    prompt = investigate.answer_prompt(st.key, decision.note, read("draft_comment.md"), read("findings.md"),
                                       read("plan.md"), files, d)
    deny = (*investigate.denied_tools(ctx.cfg.connectors), "Bash", "Edit", "Write")
    res = _ask_claude(ctx, "answer", st.key, prompt, d, tools=ANSWER_TOOLS, deny=deny, st=st)
    answer = res.text.strip()
    if not answer:
        raise RuntimeError("the answer came back empty")
    draft_before = read("draft_comment.md")
    ctx.dm(f"*Answer:* {gate1.to_slack(answer)}\n{gate1.ANSWER_REMINDER}", thread)
    if read("draft_comment.md") != draft_before:   # the session is read-only; never let a changed draft stand
        (d / "draft_comment.md").write_text(draft_before)
    g["answered_ts"] = max(g.get("answered_ts") or "0", decision.ts, key=float)
    g["intent_ts"] = max(g.get("intent_ts") or "0", decision.ts, key=float)
    g["hinted_ts"] = max(g.get("hinted_ts") or "0", decision.ts, key=float)
    st.log(f"answered a question in the thread: {decision.note[:100]!r}", ctx.now)


def _comment_only(ctx: Ctx, st: TicketState) -> bool:
    """Tickets outside our own Jira project (asked for directly) get the comment only."""
    return st.comment_only or st.key.split("-")[0] != ctx.cfg.jira_project


def _publish(ctx: Ctx, st: TicketState, thread: tuple[str, str], *, approved_text: str, approved_ts: str,
             note: str = "") -> None:
    """Post the exact draft the person was shown (or would have been shown), once. Used by approve and by the
    automatic settings, so every path has the same owner check, draft check and dry-run stop."""
    g = st.gate1
    comment_only = _comment_only(ctx, st)
    if comment_only:  # another team's ticket: the person approved the comment; it is not theirs to move or assign
        owner = None
    else:
        stopped, owner = ctx.reassigned(st, thread)
        if stopped:
            return
    draft_file = ctx.store.dir(st.key) / "draft_comment.md"
    current = draft_file.read_text()
    sent = g.get("sent_draft")
    if sent is None:  # state written before sent_draft existed
        sent = g["sent_draft"] = current
    if current != sent:
        st.log("draft changed, resent", ctx.now)
        ctx.dm("The draft changed after I sent it to you, so I did not post anything. "
               "Here is the current draft; reply approve again to post it.", thread)
        draft_ts = _post_draft(ctx, current, thread)
        g["sent_draft"] = current
        g["shown_ts"] = draft_ts
        return
    g.update({"approved_text": approved_text, "approved_ts": approved_ts, "approved_at": ctx.now.isoformat()})
    if ctx.dry_run:
        st.step = "gate1_done_dry_run"
        ctx.dm(f"{note + ' ' if note else ''}Approved, but nothing was posted to Jira.", thread)
        return
    if not g.get("comment_id"):
        g["comment_id"] = ctx.jira.add_comment(st.key, md_to_adf(g["sent_draft"]))
        ctx.store.save(st)  # never post twice, even if a later call fails
    link = f"{ctx.url(st.key)}?focusedCommentId={g['comment_id']}"
    if comment_only:
        st.step = "gate1_done_comment_only"
        ctx.dm(f"{note + ' ' if note else ''}Posted (comment only: I did not move or assign this "
               f"{st.key.split('-')[0]} ticket): {link}", thread)
        return
    moved = ctx.jira.transition_to(st.key, ctx.cfg.in_progress_status)
    if owner is None:
        ctx.jira.assign(st.key, ctx.jira_account_id)
    st.step = "gate1_done"
    warn = "" if moved else f"\nI could not move it to {ctx.cfg.in_progress_status}; please move it by hand."
    ctx.dm(f"{note + ' ' if note else ''}Posted: {ctx.url(st.key)}?focusedCommentId={g['comment_id']}{warn}", thread)


def _start_watch(st: TicketState, now: datetime, check: str | None = None, repo: str | None = None) -> None:
    """A fresh watch. Earlier runs and posts are kept as history; replies sent before now never count."""
    old = st.watch or {}
    st.watch = {"since": now.isoformat(), "check": check, "repo": repo, "mr": None, "told": [],
                "runs": old.get("runs") or {}, "failed": False}
    if old.get("posted"):
        st.watch["posted"] = old["posted"]
    st.gate1["last_seen_ts"] = f"{now.timestamp():.6f}"
    st.step = "watching"
    st.log(f"watching for the fix MR (check: {check or 'not set'})", now)


def step_enter_watch(ctx: Ctx, st: TicketState) -> None:
    if ctx.cfg.validation.auto_watch and st.needs_code_fix and not st.watch:
        _start_watch(st, ctx.now)


# --- Ad-hoc tasks: `task:` in the review channel. One task does Claude or canary work per run. ---

PLAN_CHOICES = "`approve` to go ahead with the plan, `change: <what to change>` to adjust it, or `skip` to drop the task"
DRAFT_CHOICES = "`change: <what to change>` to rework the draft, or `approve` / `skip` to close the task"


def _task_thread(st: TicketState) -> tuple[str, str]:
    return st.gate1["channel"], st.gate1["ts"]


def _task_waits(ctx: Ctx, st: TicketState) -> bool:
    """True when this task can't do Claude or canary work now: another task has this run, or the budget is low."""
    if ctx.task_slot and ctx.task_slot != st.key:
        return True
    if _band(ctx) in ("no_new_investigations", "blocked"):
        ctx.say(f"{st.key}: budget band {_band(ctx)}, task waits")
        return True
    ctx.task_slot = st.key
    return False


def _task_reply(ctx: Ctx, st: TicketState, choices: str, *, plan: bool, what: str, replies: str):
    """The person's newest approve / change: / skip in the task thread, or None (one hint per unknown reply; an
    acknowledgement is noted; a quiet thread goes dormant: then st.step is "dormant")."""
    w = Waiting(plan=plan, what=what, replies=replies, jira=False,
                hint=f"I didn't act on that. Reply in this thread with {choices}.")
    d = _poll_thread(ctx, st, _task_thread(st), w)
    if d is not None:
        st.log(f'user replied "{d.text}"', ctx.now)
    return d


def _task_data_change(ctx: Ctx, st: TicketState, text: str, where: str) -> bool:
    """A data change in the source or a `change:` reply: the task stops and is left to the person."""
    phrase = data_change_request(text)
    if not phrase:
        return False
    st.step, st.reason = "task_skipped", f"asks for a customer data change ({phrase}); a human must handle it"
    st.log(f"data change request in the {where} ({phrase}): skipped, needs a human", ctx.now)
    ctx.dm(f":no_entry: The {where} asks for a customer data change ({phrase}). Data changes are human-only, "
           f"so I stopped here and I'm leaving the task to you.", _task_thread(st))
    return True


def _plan_task(ctx: Ctx, st: TicketState, note: str | None = None) -> tasks.TaskPlan | None:
    d = ctx.store.dir(st.key)
    (d / "result.json").unlink(missing_ok=True)
    prompt = tasks.plan_prompt(st.key, st.task["ask"], st.source_link, d, ctx.cfg.validation.canary_root, note)
    _ask_claude(ctx, "task_plan", st.key, prompt, d, tools=tasks.task_tools("mixed", d, ctx.cfg.connectors),
                deny=investigate.denied_tools(ctx.cfg.connectors), add_dirs=tasks.add_dirs(ctx.cfg), st=st)
    plan = tasks.read_plan(d, ctx.cfg.validation.canary_root)
    if plan is None:
        raise RuntimeError("task planning ended without plan.md and result.json")
    if _task_data_change(ctx, st, f"{plan.source_text}\n{plan.summary}", "source message"):
        return None
    st.summary = plan.summary or st.summary
    st.task.update(kind=plan.kind, checks=list(plan.checks), oneoff=plan.oneoff, mrs=list(plan.mrs))
    return plan


RESHOW_NOTE = "My last post here failed, so here it is again. Replies sent before this message are not used.\n"


def _show_plan(ctx: Ctx, st: TicketState, plan: tasks.TaskPlan, intro: str = "") -> None:
    """Post the plan, then move the reply baseline past it. Until the post works the plan is marked unshown,
    so no approve can act on it (an approve can only act on what the person has seen)."""
    st.task["unshown"] = "plan"
    _, ts = ctx.dm(intro + tasks.neutralise(tasks.plan_text(st.key, st.summary, plan)), _task_thread(st))
    st.gate1["shown_ts"] = ts
    st.task.pop("unshown", None)


def _reshow(ctx: Ctx, st: TicketState) -> bool:
    """A plan, draft or one-off check whose post failed is posted again before any reply is read. The baseline
    moves past the new post, so a reply sent while it was not visible is never used. True when it re-posted."""
    what = st.task.get("unshown")
    if not what:
        return False
    d = ctx.store.dir(st.key)
    if what == "plan":
        plan = tasks.read_plan(d, ctx.cfg.validation.canary_root)
        if plan is None:
            raise RuntimeError("the plan to show again is missing (plan.md / result.json)")
        _show_plan(ctx, st, plan, RESHOW_NOTE + "Updated plan:\n")
    elif what == "draft":
        res = tasks.read_result(d)
        if res is None or res.status != "done":
            raise RuntimeError("the draft reply to show again is missing (draft_reply.md / result.json)")
        _post_task_draft(ctx, st, res.draft, RESHOW_NOTE)
    else:
        _post_oneoff(ctx, st, RESHOW_NOTE)
    st.gate1["last_seen_ts"] = st.gate1["shown_ts"]  # as the note says: replies sent before the re-post are not used
    st.log(f"{what} shown again after a failed post", ctx.now)
    return True


def step_task_new(ctx: Ctx, st: TicketState) -> None:
    if _task_waits(ctx, st):
        return
    plan = _plan_task(ctx, st)
    if plan is None:
        return
    _show_plan(ctx, st, plan)
    st.step = "task_plan_review"
    st.log("plan sent", ctx.now)


def step_task_plan_review(ctx: Ctx, st: TicketState) -> None:
    if _reshow(ctx, st):
        return
    d = _task_reply(ctx, st, PLAN_CHOICES, plan=True, what="I haven't started the task", replies="`approve`, `change:`")
    if d is None:
        return
    g, thread = st.gate1, _task_thread(st)
    if d.action == "skip":
        g["last_seen_ts"], st.step = d.ts, "task_closed"
        ctx.dm("OK, dropping this task.", thread)
        return
    if d.action == "change":
        if _task_data_change(ctx, st, d.note, "change reply"):
            g["last_seen_ts"] = d.ts
            return
        if _task_waits(ctx, st):
            return  # the reply is read again next run
        plan = _plan_task(ctx, st, note=d.note)
        if plan is None:  # the new plan's source asks for a data change: _task_data_change said so and stopped
            g["last_seen_ts"] = d.ts
            return
        g["last_seen_ts"] = d.ts
        _show_plan(ctx, st, plan, "Updated plan:\n")  # a failed post leaves the plan unshown: no approve runs it
        return
    if _task_waits(ctx, st):
        return  # the approve stays unread until this task can start
    g["last_seen_ts"] = d.ts
    st.task["plan_approved"] = d.text
    st.step = "task_working"
    ctx.dm("Thanks, starting.", thread)
    step_task_working(ctx, st)


def _run_task_check(ctx: Ctx, st: TicketState, spec: str, folder: str, label: str = "") -> str:
    """Run one canary check on staging (test accounts only) and return its note for the work call."""
    v = ctx.cfg.validation
    out = ctx.store.dir(st.key) / "checks" / folder / ctx.now.strftime("%Y%m%d-%H%M%S")
    run = validation.run_check(spec, canary_root=v.canary_root, stage="staging", base_url=ctx.cfg.task_staging_url,
                               out_dir=out, mr_url="", build="", timeout_s=v.check_timeout_minutes * 60,
                               run=ctx.run_proc)
    return tasks.check_note(label or spec, run, out)


def _fetch_mrs(ctx: Ctx, st: TicketState) -> None:
    """Read the plan's MRs through glab (GET only) into the task folder; the work call reads the files."""
    files = st.task.setdefault("mr_files", {})
    for url in st.task.get("mrs", []):
        parsed = gitlab.parse_mr_url(url)
        if url in files or parsed is None:
            continue
        path = ctx.store.dir(st.key) / "gitlab" / f"{parsed[0].replace('/', '_')}-{parsed[1]}.md"
        path.parent.mkdir(exist_ok=True)
        try:
            path.write_text(gitlab.mr_brief(ctx.gitlab_api, *parsed))
        except gitlab.GitlabError as e:
            path.write_text(f"Could not read {url}: {e}")
        files[url] = str(path)


def _task_inputs(st: TicketState) -> str:
    parts = list(st.task.get("check_notes", {}).values())
    parts += [f"MR {url}: read {path}" for url, path in st.task.get("mr_files", {}).items()]
    if st.task.get("oneoff_note"):
        parts.append(st.task["oneoff_note"])
    return "\n\n".join(parts)


def step_task_working(ctx: Ctx, st: TicketState) -> None:
    if _reshow(ctx, st):
        return
    if _task_waits(ctx, st):
        return
    notes = st.task.setdefault("check_notes", {})
    todo = [c for c in st.task.get("checks", []) if c not in notes]
    if todo:
        ctx.dm("Running on staging: " + ", ".join(f"`{c}`" for c in todo), _task_thread(st))
    for spec in todo:
        notes[spec] = _run_task_check(ctx, st, spec, re.sub(r"[^A-Za-z0-9_.-]", "_", spec))
        ctx.store.save(st)  # a later failure never reruns a check that already ran
    _fetch_mrs(ctx, st)
    _task_work(ctx, st, oneoff_allowed=bool(st.task.get("oneoff")) and not st.task.get("oneoff_done"))


def _task_text(ctx: Ctx, st: TicketState, note: str | None) -> None:
    """A tool-less Sonnet call (step task_rework): a wording-only change to the draft reply (`note`), or the write-up
    after the checks (no note). The answer is the new draft; it is written where the work call would write it."""
    d = ctx.store.dir(st.key)
    read = lambda name: (d / name).read_text() if (d / name).is_file() else ""  # noqa: E731
    if note:
        prompt = tasks.rewrite_prompt(st.key, st.task["ask"], read("draft_reply.md"), note, read("findings.md"))
    else:
        prompt = tasks.writeup_prompt(st.key, st.task["ask"], read("plan.md"), read("findings.md"), _task_inputs(st))
    res = _ask_claude(ctx, "task_rework", st.key, prompt, d, tools=(), deny=investigate.denied_tools(ctx.cfg.connectors),
                      st=st)
    draft = res.text.strip()
    if not draft:
        raise RuntimeError("the task text call came back empty")
    (d / "draft_reply.md").write_text(draft + "\n")
    (d / "result.json").write_text(json.dumps({"status": "done", "confidence": "medium"}))


def _task_work(ctx: Ctx, st: TicketState, *, note: str | None = None, oneoff_allowed: bool = False,
               writeup_only: bool = False) -> None:
    d, thread = ctx.store.dir(st.key), _task_thread(st)
    (d / "result.json").unlink(missing_ok=True)
    # No tools needed: the write-up after the checks, and a wording-only change to a draft reply (not to a one-off script).
    text_rework = bool(note) and not oneoff_allowed and (d / "draft_reply.md").is_file() and routing.wording_only(note)
    if writeup_only or text_rework:
        _task_text(ctx, st, note if text_rework else None)
    else:
        plan = (d / "plan.md").read_text() if (d / "plan.md").is_file() else ""
        kind = st.task.get("kind") or "mixed"
        prompt = tasks.work_prompt(st.key, st.task["ask"], st.source_link, plan, kind, d, _task_inputs(st),
                                   ctx.cfg.validation.canary_root, note=note, oneoff_allowed=oneoff_allowed,
                                   writeup_only=writeup_only)
        _ask_claude(ctx, "task_rework" if note else "task_work", st.key, prompt, d,
                    tools=tasks.task_tools(kind, d, ctx.cfg.connectors),
                    deny=investigate.denied_tools(ctx.cfg.connectors), add_dirs=tasks.add_dirs(ctx.cfg), st=st)
    res = tasks.read_result(d)
    if res is None:
        raise RuntimeError("task work ended without result.json and draft_reply.md (or oneoff/check.py)")
    if res.status == "needs_oneoff":
        if not oneoff_allowed:
            raise RuntimeError("task work wrote a one-off check it was not allowed to write")
        _post_oneoff(ctx, st)
        return
    _post_task_draft(ctx, st, res.draft)


def _post_task_draft(ctx: Ctx, st: TicketState, draft: str, intro: str = "") -> None:
    """Post the draft, then move the reply baseline past it, then change step. Until every part is posted the
    draft is marked unshown, so no reply counts against it."""
    thread = _task_thread(st)
    st.task["unshown"] = "draft"
    where = f" where the ask came from ({st.source_link})" if st.source_link else " where the ask came from"
    ctx.dm(f"{intro}:white_check_mark: *{st.key}* — {tasks.neutralise(st.summary)}\nHere is the draft reply. I posted nothing "
           f"outside this thread: post it yourself{where}. Reply {DRAFT_CHOICES}.", thread)
    ts = thread[1]
    for msg in gate1.draft_messages(tasks.neutralise(draft), title="Draft reply"):
        _, ts = ctx.dm(msg, thread)
    st.gate1["shown_ts"] = ts
    st.task.pop("unshown", None)
    st.task["drafted_at"] = ctx.now.isoformat()
    st.step = "task_drafted"
    st.log("draft reply sent", ctx.now)


def step_task_drafted(ctx: Ctx, st: TicketState) -> None:
    if _reshow(ctx, st):
        return
    d = _task_reply(ctx, st, DRAFT_CHOICES, plan=False, what="I posted nothing outside this thread",
                    replies="`change:`")
    if st.step == "dormant":
        return
    if d is None:
        since = st.task.get("drafted_at") or st.task.get("created") or ctx.now.isoformat()
        days = ctx.cfg.task_followup_days
        if ctx.now - datetime.fromisoformat(since) > timedelta(days=days):
            ctx.dm(f"Closing this task: no reply in {days:g} days.", _task_thread(st))
            st.step = "task_closed"
            st.log("closed: no reply to the draft", ctx.now)
        return
    if d.action in ("approve", "skip"):
        st.gate1["last_seen_ts"], st.step = d.ts, "task_closed"
        ctx.dm("Closed. I posted nothing outside this thread.", _task_thread(st))
        return
    if _task_data_change(ctx, st, d.note, "change reply"):
        st.gate1["last_seen_ts"] = d.ts
        return
    if _task_waits(ctx, st):
        return
    with _using(st, d.ts):
        _task_work(ctx, st, note=d.note)  # posts the new draft; replies sent while it worked are read next run


ONEOFF_CHOICES = ("`approve` to run the one-off check on staging, `change: <what to change>` to rework it, "
                  "or `skip` to go on without it")


def _post_oneoff(ctx: Ctx, st: TicketState, intro: str = "") -> None:
    """Show the one-off check in the thread. Only an approve given after this post (for this exact script) runs it:
    until every part is posted the script is marked unshown, and the baseline moves only after the post."""
    script = ctx.store.dir(st.key) / "oneoff" / "check.py"
    sha = tasks.sha256(script)
    st.task["oneoff_sha"] = sha
    st.task.pop("oneoff_approved", None)
    st.task["unshown"] = "oneoff"
    thread = _task_thread(st)
    if intro:
        ctx.dm(intro.rstrip("\n"), thread)
    ts = st.gate1["last_seen_ts"]
    for msg in tasks.script_messages(tasks.neutralise(script.read_text()), sha):
        _, ts = ctx.dm(msg, thread)
    st.gate1["shown_ts"] = ts
    st.task.pop("unshown", None)
    st.step = "task_oneoff_review"
    st.log(f"one-off check {sha[:12]} sent for approval", ctx.now)


def step_task_oneoff_review(ctx: Ctx, st: TicketState) -> None:
    if _reshow(ctx, st):
        return
    d = _task_reply(ctx, st, ONEOFF_CHOICES, plan=False, what="I haven't run anything",
                    replies="`approve`, `change:`")
    if d is None:
        return
    g = st.gate1
    if d.action == "skip":
        g["last_seen_ts"] = d.ts
        st.task.update(oneoff_done="skipped", oneoff_note="The person skipped the one-off check, so it did not run.")
        st.step = "task_writeup"
        step_task_writeup(ctx, st)
        return
    if d.action == "change":
        if _task_data_change(ctx, st, d.note, "change reply"):
            g["last_seen_ts"] = d.ts
            return
        if _task_waits(ctx, st):
            return
        with _using(st, d.ts):
            _task_work(ctx, st, note=d.note, oneoff_allowed=True)  # posts the reworked script (or a draft)
        return
    g["last_seen_ts"] = d.ts
    st.task["oneoff_approved"] = {"text": d.text, "ts": d.ts, "sha": st.task["oneoff_sha"]}
    st.log(f'one-off check {st.task["oneoff_sha"][:12]} approved: "{d.text}"', ctx.now)
    st.step = "task_run_oneoff"
    step_task_run_oneoff(ctx, st)


def step_task_run_oneoff(ctx: Ctx, st: TicketState) -> None:
    if _reshow(ctx, st):
        return
    if _task_waits(ctx, st):
        return
    approved, thread = st.task.get("oneoff_approved") or {}, _task_thread(st)
    try:
        spec = validation.stage_oneoff(ctx.store.dir(st.key) / "oneoff" / "check.py", approved.get("sha", ""),
                                       canary_root=ctx.cfg.validation.canary_root, task_id=st.key)
    except (ValueError, OSError):
        _post_oneoff(ctx, st, "The one-off check is not the one you approved, so I did not run it. Here is the "
                              "current script; reply `approve` to run it.")
        return
    ctx.dm(f"Running the one-off check `{approved['sha'][:12]}` on staging.", thread)
    st.task.setdefault("check_notes", {})["one-off check"] = _run_task_check(
        ctx, st, spec, "oneoff", label=f"one-off check {approved['sha'][:12]}")
    st.task["oneoff_done"] = "ran"
    st.step = "task_writeup"
    ctx.store.save(st)  # a failing write-up never reruns the check
    step_task_writeup(ctx, st)


def step_task_writeup(ctx: Ctx, st: TicketState) -> None:
    if _reshow(ctx, st):
        return
    if _task_waits(ctx, st):
        return
    _task_work(ctx, st, writeup_only=True)


TASK_STEPS = {"task_new": step_task_new, "task_plan_review": step_task_plan_review,
              "task_working": step_task_working, "task_drafted": step_task_drafted,
              "task_oneoff_review": step_task_oneoff_review, "task_run_oneoff": step_task_run_oneoff,
              "task_writeup": step_task_writeup}


STEPS = {"new": step_new, "classified": step_investigate, "investigating": step_investigate,
         "plan_pending": step_plan, "gate1_pending": step_gate1,
         "gate1_done": phase2.step_entered, "gate1_done_dry_run": phase2.step_entered}
STEPS.update(phase2.STEPS)
STEPS.update(phase3.STEPS)
STEPS.update(TASK_STEPS)


PRE_GATE1_STEPS = ("new", "classified", "investigating", "plan_pending", "gate1_pending")
REWATCH_STEPS = ("validated", "needs_you")  # finished watches: --watch starts a fresh one


def _slack_intake(ctx: Ctx, meta: dict, cdo_on: bool) -> None:
    """Read the team channels: with the bot's own token where it can (free), the claude.ai connector (one Haiku
    call) only for channels the bot is not in. Support channels: messages that tag the person, always. CDO channels
    (and the CDO group tag): only when cdo_on. The windows move only when every channel was read; the CDO window
    stays put while `stop CDO` is on, so `resume CDO` reads what was posted meanwhile."""
    since = datetime.fromisoformat(meta.get("last_slack_read_at") or meta["last_run_at"])
    cdo_since = datetime.fromisoformat(meta["last_cdo_slack_read_at"]) if meta.get("last_cdo_slack_read_at") else since
    reads = [(ctx.cfg.support_channels, since, None)]
    if cdo_on:
        reads.append((ctx.cfg.cdo_channels, cdo_since, ctx.cfg.cdo_usergroup_id))
    items, total, fell_back = [], 0, 0
    for channels, start, group in reads:
        if not channels:
            continue
        got, fallback = slack_intake.read_direct(ctx.slack, channels, start, ctx.slack_user_id, group)
        if fallback:
            more = _connector_read(ctx, meta, fallback, start, group)
            if more is None:
                return
            got += more
        items += got
        total, fell_back = total + len(channels), fell_back + len(fallback)
    mode = "connector" if total and fell_back == total else "mixed" if fell_back else "direct"
    for item in items:
        _slack_item(ctx, item, cdo_on)
    meta["last_slack_read_at"] = ctx.now.isoformat()
    meta["last_cdo_slack_read_at"] = (cdo_since.isoformat() if meta.get("cdo_paused") and not cdo_on
                                      else ctx.now.isoformat())
    meta["slack_read_mode"] = mode
    meta["slack_read_failures"] = 0
    meta.pop("slack_retry_at", None)


def _connector_read(ctx: Ctx, meta: dict, channels, since: datetime, group: str | None) -> list[dict] | None:
    """The Haiku read through the claude.ai Slack connector; None (after the backoff note) when it failed."""
    slack_prefix = ctx.cfg.connectors["slack"]
    prompt = slack_intake.build_prompt(channels, since, ctx.slack_user_id, group, slack_prefix)
    res = _ask_claude(ctx, "slack_intake", "_slack", prompt, ctx.store.state_dir,
                      tools=slack_intake.tools(slack_prefix), deny=investigate.denied_tools(ctx.cfg.connectors))
    items = slack_intake.parse_items(res.text)
    # Move the window only after a complete read; otherwise the same window is read again, but not before the retry time.
    if items is None:
        why = ("connector unavailable" if slack_intake.connector_down(res.text)
               else "reply had no JSON array")
        _slack_read_failed(ctx, meta, res.text, why)
        return None
    if res.denied_tools:
        _slack_read_failed(ctx, meta, res.text, "tools were denied, the read may be incomplete")
        return None
    return items


def _slack_item(ctx: Ctx, item: dict, cdo_on: bool) -> None:
    """One message that tags the person: a ticket of ours is added; anything else becomes a note.
    Support tickets: only when assigned to the person. Any other type counts as CDO: only when cdo_on,
    and unassigned or the person's."""
    if slack_intake.is_release_message(item):
        return
    key = slack_intake.ticket_key(item, ctx.cfg.jira_project)
    if key is None:
        return _untracked_note(ctx, item)
    if ctx.store.exists(key):
        return
    try:
        f = ctx.jira.get_issue(key).get("fields") or {}
    except Exception as e:
        ctx.say(f"slack intake: could not read {key}, skipping: {e}")
        return
    if (f.get("status") or {}).get("name") in ctx.cfg.done_statuses:
        return
    issue_type = (f.get("issuetype") or {}).get("name") or ""
    owner = (f.get("assignee") or {}).get("accountId")
    if issue_type == ctx.cfg.support_issue_type:
        if owner != ctx.jira_account_id:
            return
    elif not cdo_on or owner not in (None, ctx.jira_account_id):
        return
    _add(ctx, key, "slack", item.get("permalink") or "", issue_type)


def _untracked_note(ctx: Ctx, item: dict) -> None:
    """A tagged message without a ticket of ours: a note in the review channel. She can reply `look` in its thread
    (see _poll_notes); data-change requests are human only, so those are not offered and not kept."""
    summary = item.get("summary", "")
    human_only = bool(data_change_request(summary))
    tag = " (data change: human only)" if human_only else ""
    ending = ("This is a customer data change, so it is human only." if human_only else
              "Reply `look` in this thread and I'll investigate it (comment only, after your approve).")
    thread = ctx.dm(f"Untracked request in <#{item['channel']}>: {summary}{tag}\n"
                    f"{item.get('permalink', '')}\nCreate a ticket if it needs one. {ending}")
    if not human_only and thread:
        notes.add(ctx.store, {"channel": thread[0], "ts": thread[1], "link": item.get("permalink") or "",
                              "summary": summary, "jira_key": item.get("jira_key"), "posted_ts": thread[1]})


def _slack_read_failed(ctx: Ctx, meta: dict, reply: str, why: str) -> None:
    """Keep the window start, wait one interval before the next try, keep the reply, and tell the person
    once (on the second failure in a row)."""
    n = meta["slack_read_failures"] = int(meta.get("slack_read_failures", 0)) + 1
    retry = ctx.now + timedelta(hours=ctx.cfg.slack_interval_hours)
    meta["slack_retry_at"] = retry.isoformat()
    out = ctx.store.state_dir / "_slack"
    out.mkdir(exist_ok=True)
    (out / "last_failed_reply.txt").write_text(f"{ctx.now.isoformat()}\nreason: {why}\n\n{reply}\n")
    ctx.say(f"slack intake: {why} ({n}x in a row); keeping this window, will retry after {retry:%H:%M}")
    if n == 2:
        try:
            ctx.dm(f":warning: The Slack channel read failed twice (the Slack connector is not available). I'll try "
                   f"again after {retry:%H:%M}. Until it works, asks that tag you in team channels are not picked "
                   f"up. Please check the Slack connector in claude.ai settings.")
        except Exception as e:  # noqa: BLE001 -- a note only
            ctx.say(f"could not send the Slack read failure note: {e}")


_FRESH_INVESTIGATION = ("classified", "investigating")


def _task_needs_you(ctx: Ctx, st: TicketState, error: Exception, failed_step: str) -> None:
    """A task that failed too often: say so in its own thread, and remember the step so `retry` can resume it."""
    st.task["failed_step"] = failed_step
    st.step = "needs_you"
    try:
        _, ts = ctx.dm(f":warning: *{st.key}* failed {st.failures} runs in a row: {str(error)[:300]}\n"
                       f"State: {ctx.store.dir(st.key) / 'state.json'}\nReply `retry` in this thread to try again "
                       f"from the step that failed.", _task_thread(st))
        st.task["needs_you_ts"] = ts
    except Exception as dm_error:
        st.task["needs_you_ts"] = st.gate1.get("last_seen_ts", "0")
        ctx.say(f"{st.key}: could not send the failure message: {dm_error}")


def _task_retry(ctx: Ctx, st: TicketState) -> None:
    """A task in needs_you: a `retry` reply in its thread, after the warning, puts it back where it failed."""
    if not st.task.get("failed_step"):
        return
    after = st.task.get("needs_you_ts") or st.gate1.get("last_seen_ts", "0")
    try:
        replies = ctx.slack.replies(*_task_thread(st))
    except Exception as e:  # noqa: BLE001 -- read again next run
        ctx.say(f"{st.key}: could not read the thread: {e}")
        return
    mine = [r for r in replies if r.get("user") and r.get("user") == ctx.slack_user_id and not r.get("bot_id")
            and not (r.get("text") or "").startswith(gate1.AGENT_MARK) and float(r.get("ts", 0)) > float(after)
            and re.match(r"^\W*retry\b", r.get("text") or "", re.IGNORECASE)]
    if not mine:
        return
    step = st.task.pop("failed_step")
    ts = max((r["ts"] for r in mine), key=float)
    st.gate1["hinted_ts"] = ts  # the retry text is not an unknown reply
    st.failures, st.step = 0, step
    st.log(f"retry requested: back to {step}", ctx.now)
    ctx.dm(f"Retrying from `{step}`.", _task_thread(st))


def _advance_one(ctx: Ctx, key: str) -> None:
    try:
        st = ctx.store.load(key)
    except Exception as e:  # e.g. a corrupt state.json: leave it as is, keep going
        ctx.say(f"{key}: could not read state, skipping: {e}")
        return
    if st.source == "task" and st.step == "needs_you":
        try:
            _task_retry(ctx, st)
        except Exception as e:  # noqa: BLE001 -- the task stays in needs_you; tried again next run
            ctx.say(f"{key}: retry check failed: {e}")
        ctx.store.save(st)
        return
    if st.step not in STEPS:
        return
    before = st.step
    try:
        STEPS[st.step](ctx, st)
        st.failures = 0
    except routing.BudgetQueued as e:  # not a failure: nothing was called or spent, the next run tries again
        ctx.say(f"{key}: {e}")
        event = f"waits for budget ({e})"
        if not st.history or st.history[-1]["event"] != event:  # once, not every run
            st.log(event, ctx.now)
    except Exception as e:  # one ticket's failure must not stop the others
        st.failures += 1
        st.log(f"error: {e}", ctx.now)
        ctx.say(f"{key}: error ({st.failures}x): {e}")
        if st.failures >= ctx.cfg.max_failures:
            if st.source == "task":
                _task_needs_you(ctx, st, e, st.step if st.step in TASK_STEPS else before)
            else:
                st.step = "needs_you"
                try:
                    ctx.dm(f":warning: *{key}* failed {st.failures} runs in a row: {str(e)[:300]}\n"
                           f"State: {ctx.store.dir(key) / 'state.json'}")
                except Exception as dm_error:
                    ctx.say(f"{key}: could not send the failure DM: {dm_error}")
    ctx.store.save(st)


def _step_of(ctx: Ctx, key: str) -> str:
    try:
        st = ctx.store.load(key)
        return st.step if st else ""
    except Exception:  # noqa: BLE001 -- _advance_one reports it
        return ""


def _runs_while_stopped(ctx: Ctx, key: str) -> bool:
    """Direct asks (`task:` and look asks) keep advancing after `stop all` (and CDO ones after `stop CDO`); only
    their own steps, never Phase 3."""
    try:
        st = ctx.store.load(key)
    except Exception:  # noqa: BLE001 -- _advance_one reports it
        return False
    if st is None or not (st.asked or st.source in ("ask", "task")):  # states from before `asked` existed
        return False
    if st.source == "task":
        return st.step in TASK_STEPS or st.step == "needs_you"
    return st.step in PRE_GATE1_STEPS


def _is_support(ctx: Ctx, st: TicketState) -> bool:
    """Is this a Support ticket? Decided by the Jira issue type kept in the state. An unknown type (a state from
    before issue_type existed, or a manual add) is looked up once and remembered; if that fails it counts as CDO,
    the safer side: it freezes with `stop CDO` instead of slipping past it."""
    if not st.issue_type:
        try:
            st.issue_type = ((ctx.jira.get_issue(st.key).get("fields") or {}).get("issuetype") or {}).get("name") or ""
        except Exception as e:  # noqa: BLE001 -- unknown stays CDO; looked up again next run
            ctx.say(f"{st.key}: could not read its issue type, treating it as CDO: {e}")
            return False
        if st.issue_type:
            ctx.store.save(st)
    return st.issue_type == ctx.cfg.support_issue_type


def _held_by_cdo_stop(ctx: Ctx, key: str) -> bool:
    """While only CDO is stopped: does this ticket wait? CDO tickets do (except the person's direct asks, as with
    `stop all`); Support tickets and ad-hoc tasks keep advancing."""
    try:
        st = ctx.store.load(key)
    except Exception:  # noqa: BLE001 -- _advance_one reports it
        return False
    if st is None or st.source == "task" or st.step not in STEPS or _is_support(ctx, st):
        return False
    return not _runs_while_stopped(ctx, key)


def _advance_all(ctx: Ctx, asked_only: bool = False, cdo_stopped: bool = False) -> None:
    """Move every ticket one step. Quick steps run one after another; fresh investigations (the slow,
    expensive part) run up to cfg.max_parallel at a time and share what's left of today's budget.
    asked_only (`stop all`): only the person's direct asks. cdo_stopped (`stop CDO`): everything but CDO tickets."""
    keys = sorted(ctx.store.keys(), key=tasks.sort_key)  # tickets, then tasks oldest first
    if asked_only:
        keys = [k for k in keys if _runs_while_stopped(ctx, k)]
    elif cdo_stopped:
        keys = [k for k in keys if not _held_by_cdo_stop(ctx, k)]
    heavy = [k for k in keys if _step_of(ctx, k) in _FRESH_INVESTIGATION]
    for key in keys:
        if key not in heavy:
            _advance_one(ctx, key)
    workers = min(ctx.cfg.max_parallel, len(heavy))
    if workers <= 1:
        for key in heavy:
            _advance_one(ctx, key)
        return
    ctx.budget_share = workers
    try:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="investigate") as pool:
            list(pool.map(lambda k: _advance_one(ctx, k), heavy))
    finally:
        ctx.budget_share = 1


def _lookup_ids(ctx: Ctx, meta: dict) -> None:
    try:
        if not meta.get("slack_user_id"):
            meta["slack_user_id"] = ctx.slack.lookup_user_id(ctx.cfg.email)
        if not meta.get("jira_account_id"):
            meta["jira_account_id"] = ctx.jira.myself()["accountId"]
    finally:
        ctx.slack_user_id = meta.get("slack_user_id") or ""
        ctx.jira_account_id = meta.get("jira_account_id") or ""


def _intake(ctx: Ctx, meta: dict) -> None:
    if _band(ctx) == "blocked" and meta.get("budget_note_date") != ctx.now.date().isoformat():
        try:
            ctx.dm(f":money_with_wings: Today's Claude budget (${ctx.cfg.daily_cap_usd:.0f}) is over 90% used. "
                   "No new Claude calls until tomorrow; replies to drafts still work.")
            meta["budget_note_date"] = ctx.now.date().isoformat()
        except Exception as e:  # a note only: never stop intake for it; retried next run
            ctx.say(f"could not send the budget note: {e}")
    since = datetime.fromisoformat(meta["last_run_at"])
    in_rotation = ctx.slack_user_id in ctx.slack.usergroup_members(ctx.cfg.cdo_usergroup_id)
    cdo_on = in_rotation and not meta.get("cdo_paused")  # CDO work needs the group and the CDO switch
    found = intake.collect_jira_typed(ctx.jira, ctx.cfg, since, cdo_on, ctx.jira_account_id)
    for key in sorted(found):
        _add(ctx, key, "jira", issue_type=found[key])
    if slack_intake.due(meta, ctx.now, ctx.cfg.slack_interval_hours,
                        ctx.cfg.slack_direct_interval_hours) and _band(ctx) != "blocked":
        try:
            _slack_intake(ctx, meta, cdo_on)
        except Exception as e:
            ctx.say(f"slack intake failed, retrying next run: {e}")


def _record_run_health(ctx: Ctx, meta: dict, error: Exception | None) -> None:
    if error is None:
        meta["run_failures"] = 0
        return
    n = meta["run_failures"] = int(meta.get("run_failures", 0)) + 1
    ctx.say(f"intake failed ({n}x in a row), tickets in progress still advance: {error}")
    if n == ctx.cfg.max_failures and ctx.slack_user_id:  # DM once per streak
        try:
            ctx.dm(f":warning: agent intake failing: {str(error)[:300]}")
        except Exception as dm_error:
            ctx.say(f"could not send the intake failure DM: {dm_error}")


def _since(iso: str | None) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%a %d %b %H:%M")
    except (TypeError, ValueError):
        return "an unknown time"


def _status_text(ctx: Ctx, meta: dict) -> str:
    stopped = meta.get("paused") or meta.get("cdo_paused")
    lines = [f"{':double_vertical_bar:' if stopped else ':arrow_forward:'} {control.switches_text(meta)}"
             f" · today's spend ${budget.spent_today(ctx.store.costs_path, ctx.now.date()):.2f}"
             f" of ${ctx.cfg.daily_cap_usd:.0f}"]
    tickets = [st for k in ctx.store.keys() if (st := ctx.store.load(k))]
    open_ = [st for st in tickets if st.step not in ("dormant", "gate1_done", "gate1_done_dry_run",
                                                       "gate1_done_comment_only", "skipped_by_user",
                                                       "skipped_needs_human", "validated", "mr_open", "mr_dry_run_done",
                                                       "canary_mr_open", "done", *tasks.CLOSED_STEPS)]
    lines += [f"• {st.key}: {st.step}" + (f" — {st.summary}" if st.source == "task" else "")
              + (" (asked)" if st.asked or st.source in ("ask", "task") else "")
              for st in open_] or ["• no tickets or tasks in progress"]
    dormant = [st for st in tickets if st.step == "dormant"]
    if dormant:
        lines.append("Not watched any more (`wake <KEY>` picks one up again):")
        lines += [f"• {st.key} — since {_since(st.gate1.get('dormant_at'))} "
                  f"({'acknowledged' if st.gate1.get('dormant_kind') == 'ack' else 'idle'})" for st in dormant]
    return "\n".join(lines)


def _new_task(ctx: Ctx, ask: str, channel: str, ts: str) -> None:
    """A `task:` message from the person: a new task whose thread is that message. No Claude call here."""
    keys = ctx.store.keys()
    for k in keys:  # the same message read twice (a crash before meta was saved) is still one task
        if tasks.is_task(k) and (old := ctx.store.load(k)) and old.gate1.get("ts") == ts:
            return
    st = TicketState(tasks.new_id(keys, ctx.now.date()), source="task", source_link=tasks.slack_link(ask),
                     summary=tasks.short(ask), asked=True)
    st.task = {"ask": ask, "created": ctx.now.isoformat()}
    st.gate1 = {"channel": channel, "ts": ts, "last_seen_ts": ts}
    st.log("task posted", ctx.now)
    thread = (channel, ts)
    phrase = data_change_request(ask)
    if phrase:
        phrase = classify.short_reason(phrase)
        st.step, st.reason = "task_skipped", f"asks for a customer data change ({phrase}); a human must handle it"
        st.log(f"data change request ({phrase}): skipped, needs a human", ctx.now)
        ctx.dm(f":no_entry: *{st.key}* asks for a customer data change ({phrase}). Only a human handles that, "
               f"so I've skipped it.", thread)
    else:
        st.step = "task_new"
        ctx.dm(f"Got it: *{st.key}*. I'll post my plan here before doing anything.", thread)
    ctx.store.save(st)


def _permalink(ctx: Ctx, channel: str, ts: str) -> str:
    try:
        return ctx.slack.permalink(channel, ts)
    except Exception:  # noqa: BLE001 -- a link is only a nicety (also: older fakes/clients have none)
        return ""


def _new_ask(ctx: Ctx, content: str, channel: str, ts: str) -> None:
    """A look ask (`can you take a look on this - ...`): a Jira key in it starts that ticket in the ask's thread,
    otherwise it is a task. Replies at once; no Claude call here."""
    keys = control.find_keys(content)
    if not keys:
        _new_task(ctx, content, channel, ts)
        return
    key, thread = keys[0], (channel, ts)
    try:
        old = ctx.store.load(key)
    except Exception:  # noqa: BLE001 -- a corrupt state.json still counts as tracked (below)
        old = None
    if old is not None and old.gate1.get("ts") == ts:  # the same message read twice
        return
    phrase = data_change_request(content)
    if phrase:
        ctx.dm(f":no_entry: That asks for a customer data change ({phrase}); only a human handles that, "
               f"so I'm leaving it to you.", thread)
        return
    if ctx.store.exists(key):
        _ask_for_tracked(ctx, key, old, thread)
        return
    try:
        fields = ctx.jira.get_issue(key).get("fields") or {}
    except Exception:  # noqa: BLE001 -- not a ticket (e.g. "GPT-4"): the whole message is a task instead
        _new_task(ctx, content, channel, ts)
        ctx.dm(f"I found no Jira ticket {key}, so I took this as a task instead.", thread)
        return
    done = (fields.get("status") or {}).get("name") in ctx.cfg.done_statuses
    st = TicketState(key, source="ask", ask_link=_permalink(ctx, channel, ts), asked=True, comment_only=done)
    st.gate1 = {"channel": channel, "ts": ts, "last_seen_ts": ts}
    st.log("asked directly in the review channel" + (" (ticket is done: comment only)" if done else ""), ctx.now)
    ctx.store.save(st)
    more = f" I only took the first key; send {', '.join(keys[1:])} as separate asks." if keys[1:] else ""
    note = (f" It is already {fields['status']['name']}, so approve posts the comment only (no move, no assign)."
            if done else "")
    ctx.dm(f"On it: *{key}* (asked directly). I'll post my plan here.{note}{more}", thread)


def _poll_notes(ctx: Ctx) -> None:
    """Read the thread of every stored note (Slack only, no Claude call): `look` from the person starts the
    investigation, another reply gets one hint, and a note nobody answers is closed after idle_hours."""
    if not ctx.slack_user_id:
        return
    kept = []
    for note in notes.load(ctx.store):
        try:
            if _poll_note(ctx, note):
                continue
        except Exception as e:  # noqa: BLE001 -- one failed read or post must not stop the rest; retried next run
            ctx.say(f"notes: could not handle the note {note.get('ts')}: {e}")
        kept.append(note)
    notes.save(ctx.store, kept)


def _poll_note(ctx: Ctx, note: dict) -> bool:
    """True when the note is finished (look started or note closed) and can be dropped."""
    thread = (note["channel"], note["ts"])
    mine = notes.owner_replies(ctx.slack.replies(*thread), ctx.slack_user_id, note["ts"])
    if any(notes.is_look(r.get("text", "")) for r in mine):
        content = note.get("jira_key") or f"{note.get('summary', '')} {note.get('link', '')}".strip()
        _new_ask(ctx, content, *thread)  # the same path as a top-level look ask; its replies stay in this thread
        return True
    new = [r for r in mine if float(r["ts"]) > float(note.get("hinted_ts") or 0)]
    if new:
        ctx.dm(notes.HINT, thread)
        note["hinted_ts"] = new[-1]["ts"]
        mine = new
    last = max(float(note.get("posted_ts") or note["ts"]), float(mine[-1]["ts"]) if mine else 0)
    since = datetime.fromtimestamp(last, tz=ctx.now.tzinfo)
    hours = idle.working_hours_between(since, ctx.now, ctx.cfg.weekdays, ctx.cfg.start_hour, ctx.cfg.end_hour)
    if hours < ctx.cfg.idle_hours:
        return False
    source = note.get("jira_key") or note.get("link") or note.get("summary", "")
    ctx.dm(f"No reply here for the last {_hours(ctx.cfg.idle_hours)}, so I'm closing this note. If you want me to "
           f"look into it later, post `can you take a look on this - {source}` in the review channel.", thread)
    return True


def _ask_for_tracked(ctx: Ctx, key: str, old: TicketState | None, thread: tuple[str, str]) -> None:
    """A look ask for a ticket we already track: before gate 1 it becomes an asked ticket; otherwise say why not."""
    if old is None:
        ctx.dm(f"*{key}* is already on my list (its state file is unreadable), so I did not start it again.", thread)
    elif old.step == "dormant":  # stopped watching it: asking again picks it up
        was = old.gate1.get("dormant_from")
        _wake(ctx, old, thread[1])
        old.asked = old.asked or was in PRE_GATE1_STEPS
        ctx.store.save(old)
        ctx.dm(f"*{key}* was asleep. I picked it up again in its own thread.", thread)
    elif old.step in PRE_GATE1_STEPS:
        old.asked = True
        old.log("asked directly in the review channel: now runs even while stopped", ctx.now)
        ctx.store.save(old)
        ctx.dm(f"*{key}* is already on my list (step: {old.step}). It now runs even while stopped.", thread)
    elif old.ticket_type == "data_change":
        ctx.dm(f"*{key}* was skipped as a customer data change. Only a human handles that, so it stays skipped.", thread)
    else:
        ctx.dm(f"*{key}* is already on my list (step: {old.step}), so I did not start it again. To run it again, "
               f"remove state/{key} from the agent's folder and ask again.", thread)


def _check_control(ctx: Ctx, meta: dict) -> None:
    """Apply `stop CDO` / `resume CDO` / `status CDO` posted by the person in the review channel."""
    channel = ctx.cfg.review_channel_id
    if not channel or not ctx.slack_user_id:
        return
    since = meta.get("control_read_ts")
    if since is None:  # first time: only commands posted from now on count
        meta["control_read_ts"] = f"{ctx.now.timestamp():.6f}"
        return
    try:
        messages = ctx.slack.history(channel, since)
    except Exception as e:  # noqa: BLE001 -- a failed read must not stop the run; retried next run
        ctx.say(f"control: could not read {channel}: {e}")
        return
    items = [(ts, "cmd", cmd) for cmd, ts in control.my_commands(messages, ctx.slack_user_id, since)]
    items += [(ts, "task", ask) for ask, ts in control.my_tasks(messages, ctx.slack_user_id, since)]
    items += [(ts, "look", content) for content, ts in control.my_looks(messages, ctx.slack_user_id, since)]
    items += [(ts, "wake", key) for key, ts in control.my_wakes(messages, ctx.slack_user_id, since)]
    items += [(ts, "cleanup", key) for key, ts in control.my_cleanups(messages, ctx.slack_user_id, since)]
    hints = meta.setdefault("hints", {})
    if not ctx.dry_run:  # a dry run reads the same channel from its own older mark: hints come from the live run only
        items += [(ts, "hint", text) for text, ts in control.my_unrecognised(messages, ctx.slack_user_id, since)
                  if ts not in hints]
    for ts, kind, value in sorted(items, key=lambda i: float(i[0])):
        try:
            if kind == "hint":
                _hint(ctx, meta, channel, ts, value)
            elif kind == "task":
                _new_task(ctx, value, channel, ts)
            elif kind == "look":
                _new_ask(ctx, value, channel, ts)
            elif kind == "wake":
                _wake_command(ctx, meta, channel, ts, value)
            elif kind == "cleanup":
                _cleanup_command(ctx, channel, ts, value)
            else:
                _control_reply(ctx, meta, channel, ts, value)
        except Exception as e:  # noqa: BLE001 -- one failed post must not stop the run; this message is retried next run
            ctx.say(f"control: could not handle the message {ts} in {channel}: {e}")
            before = Decimal(ts) - Decimal("0.000001")
            meta["control_read_ts"] = max(f"{before:.6f}", since, key=float)
            return
    newest = max((m.get("ts", "0") for m in messages), key=float, default=since)
    meta["control_read_ts"] = max(newest, since, key=float)
    _poll_hints(ctx, meta)


HINT_TEXT = ("No command found, so I haven't started anything. Did you mean a task? Reply `task` here and I'll "
             "start on this message (plan first, nothing posted outside this thread). Reply `skip` and I'll leave it.")
HINT_DAYS = 3


def _hint(ctx: Ctx, meta: dict, channel: str, ts: str, text: str) -> None:
    """One hint in the thread of a top-level message that is no command; remembered so it never gets a second."""
    posted_ts = ctx.dm(HINT_TEXT, (channel, ts))[1]
    meta["hints"][ts] = {"channel": channel, "text": text, "posted": ctx.now.isoformat(), "posted_ts": posted_ts}


def _poll_hints(ctx: Ctx, meta: dict) -> None:
    """Read the thread of every pending hint (Slack only): `task` starts a task from the message, `skip` drops it,
    another reply is ignored, and a hint nobody answers is dropped after HINT_DAYS days. Also while stopped."""
    hints = meta.get("hints") or {}
    for ts, hint in list(hints.items()):
        try:
            if ctx.now - datetime.fromisoformat(hint["posted"]) > timedelta(days=HINT_DAYS):
                del hints[ts]
                continue
            after = hint.get("posted_ts") or ts
            for r in notes.owner_replies(ctx.slack.replies(hint["channel"], ts), ctx.slack_user_id, after):
                answer = control.hint_answer(r.get("text", ""))
                if answer == "task":
                    _new_task(ctx, hint["text"], hint["channel"], ts)
                elif answer == "skip":
                    ctx.dm("OK, leaving this one.", (hint["channel"], ts))
                else:
                    continue
                del hints[ts]
                break
        except Exception as e:  # noqa: BLE001 -- one failed read or post must not stop the run; retried next run
            ctx.say(f"hints: could not handle the hint on {ts}: {e}")


def _wake_command(ctx: Ctx, meta: dict, channel: str, ts: str, key: str) -> None:
    """`wake <KEY>`: a dormant ticket goes back on its step (also while stopped); anything else gets a one-line answer."""
    try:
        st = ctx.store.load(key)
    except Exception:  # noqa: BLE001 -- a corrupt state.json: say so, leave it
        ctx.dm(f"I can't read the state of *{key}*, so I did not wake it.", (channel, ts))
        return
    if st is None:
        ctx.dm(f"I don't have *{key}* on my list.", (channel, ts))
    elif st.step != "dormant":
        ctx.dm(f"*{key}* isn't asleep (step: {st.step}).", (channel, ts))
    else:
        direct = st.asked or st.source in ("ask", "task")
        if direct:
            resume = None
        elif meta.get("paused"):
            resume = "resume all"
        elif meta.get("cdo_paused") and st.source != "task" and not _is_support(ctx, st):
            resume = "resume CDO"
        else:
            resume = None
        _wake(ctx, st, ts, f" I'm stopped, so I'll read it after `{resume}`." if resume else "")
        ctx.store.save(st)
        ctx.dm(f"*{key}* is awake again; I posted in its thread.", (channel, ts))


# A fix that still waits for the person (or is being written) is cleaned up only after `skip`.
_ACTIVE_FIX_STEPS = (*phase2.ACTIVE_STEPS, "dormant")


def _cleanup_command(ctx: Ctx, channel: str, ts: str, key: str) -> None:
    """`cleanup <KEY>`: remove that ticket's Phase 2 worktrees now (not the main checkout, not the remote branch)."""
    reply = (channel, ts)
    try:
        st = ctx.store.load(key)
    except Exception:  # noqa: BLE001 -- a corrupt state.json: say so, leave it
        ctx.dm(f"I can't read the state of *{key}*, so I did not clean up.", reply)
        return
    if st is None:
        ctx.dm(f"I don't have *{key}* on my list.", reply)
    elif not (st.fix.get("worktree") or (st.fix.get("canary") or {}).get("worktree")):
        ctx.dm(f"*{key}* has no fix worktree.", reply)
    elif st.step in _ACTIVE_FIX_STEPS:
        ctx.dm(f"*{key}* is still waiting for you (step: {st.step}). Reply `skip` in its thread first, then `cleanup {key}`.", reply)
    else:
        try:
            removed = phase2.cleanup(ctx, st)
        except Exception as e:  # noqa: BLE001 -- GitopsError or a filesystem error: tell, keep going
            ctx.dm(f"I could not clean up *{key}*: {str(e)[:300]}", reply)
            return
        st.log("cleanup: worktrees removed by the person's command", ctx.now)
        ctx.store.save(st)
        ctx.dm(f"Removed {len(removed)} worktree(s) of *{key}*: " + (", ".join(f"`{p}`" for p in removed) or "none left")
               + ". The main checkout and the remote branch are untouched.", reply)


def _control_reply(ctx: Ctx, meta: dict, channel: str, ts: str, cmd: str) -> None:
    if cmd == "stop_all":
        meta["paused"] = True
        ctx.dm("Stopped everything, Support too. No new tickets, no other work and no posts until you say "
               "`resume all`; drafts already waiting keep your replies for later. Direct asks "
               "(`can you take a look on this - ...`, `task: ...`) still run.", (channel, ts))
    elif cmd == "resume_all":
        meta["paused"] = False
        ctx.dm(f"Resumed. Picking up from where it stopped. {control.switches_text(meta)}. "
               "`resume CDO` turns CDO work on if it is stopped.", (channel, ts))
    elif cmd == "stop_cdo":
        meta["cdo_paused"] = True
        ctx.dm("CDO work stopped: no new CDO tickets, no CDO channels, and CDO tickets in progress wait until you "
               "say `resume CDO`. Support work keeps running (`stop all` stops that too). Direct asks still run. "
               + control.switches_text(meta) + ".", (channel, ts))
    elif cmd == "resume_cdo":
        meta["cdo_paused"] = False
        note = (" Everything is still stopped by `stop all`; say `resume all` to start."
                if meta.get("paused") else "")
        ctx.dm(f"CDO work resumed. Picking up from where it stopped. {control.switches_text(meta)}.{note}",
               (channel, ts))
    else:
        ctx.dm(_status_text(ctx, meta), (channel, ts))


def run_once(ctx: Ctx) -> list[str]:
    meta = ctx.store.read_meta()
    error = None
    try:
        _lookup_ids(ctx, meta)
    except Exception as e:
        error = e
    _check_control(ctx, meta)
    if meta.get("paused") and "last_run_at" in meta:
        ctx.store.write_meta(meta)
        if ctx.slack_user_id and ctx.jira_account_id:
            _poll_notes(ctx)  # `look` replies are direct asks too
            _advance_all(ctx, asked_only=True)  # direct asks only; the rest stays frozen
        ctx.say("Stopped by `stop all`; only direct asks run until `resume all`.")
        return ctx.log
    if "last_run_at" not in meta:
        meta["last_run_at"] = meta["last_slack_read_at"] = ctx.now.isoformat()
        _record_run_health(ctx, meta, error)
        ctx.store.write_meta(meta)
        ctx.say("First run: starting from now. Add an existing ticket with --add KEY.")
        return ctx.log
    if error is None:
        try:
            _intake(ctx, meta)
        except Exception as e:  # gate replies and tickets in progress must keep working
            error = e
    _record_run_health(ctx, meta, error)
    if ctx.slack_user_id and ctx.jira_account_id:
        try:
            daily_status.maybe_post(ctx, meta)
        except Exception as e:  # a report only
            ctx.say(f"daily status failed: {e}")
        _poll_notes(ctx)
        _advance_all(ctx, cdo_stopped=bool(meta.get("cdo_paused")))
    else:
        ctx.say("Slack or Jira id unknown; tickets wait for the next run")
    if error is None:  # otherwise the next run searches Jira from the same point again
        meta["last_run_at"] = ctx.now.isoformat()
    ctx.store.write_meta(meta)
    return ctx.log


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="messaging-cdo-agent: one run")
    parser.add_argument("--dry-run", action="store_true", help="use state-dry-run/, DM only, never write to Jira")
    parser.add_argument("--phase2", action="store_true",
                        help="turn Phase 2 (code fixes) on for this one run only; settings.yaml is not changed")
    parser.add_argument("--add", metavar="KEY", help="add an existing ticket, then exit")
    parser.add_argument("--watch", metavar="KEY", help="validate this ticket's fix on preview and staging")
    parser.add_argument("--check", metavar="SPEC", help="frontend:<path.py> or backend:<module> (with --watch)")
    parser.add_argument("--repo", metavar="NAME", help="project name from settings validation.projects (with --watch)")
    args = parser.parse_args(argv)
    if args.watch is None and (args.check is not None or args.repo is not None):
        print("Error: --check and --repo only work together with --watch KEY.", file=sys.stderr)
        return 2
    try:
        cfg = load_config(ROOT)
    except ConfigError as e:
        print(f"Config error: {e}", file=sys.stderr)
        return 2
    if args.phase2:
        cfg = replace(cfg, phase2=replace(cfg.phase2, enabled=True))   # in memory only, this process
        print("Phase 2 on for this run only (--phase2); settings.yaml is not changed.")
    key = args.add.strip().upper() if args.add is not None else None
    if key is not None and not KEY_RE.match(key):
        print(f"Error: {args.add!r} is not a Jira key like MES-123.", file=sys.stderr)
        return 2
    store = StateStore(cfg.root / ("state-dry-run" if args.dry_run else "state"))
    try:
        with store.lock():
            now = datetime.now().astimezone()
            if args.watch is not None:
                wkey = args.watch.strip().upper()
                if not KEY_RE.match(wkey):
                    print(f"Error: {args.watch!r} is not a Jira key like MES-123.", file=sys.stderr)
                    return 2
                try:
                    validation.parse_check(args.check or "")
                except ValueError as e:
                    print(f"Error: {e}", file=sys.stderr)
                    return 2
                if args.repo is not None and args.repo not in cfg.validation.projects:
                    known = ", ".join(sorted(cfg.validation.projects)) or "none configured"
                    print(f"Error: unknown --repo {args.repo!r}; validation.projects has: {known}.", file=sys.stderr)
                    return 2
                existing = store.load(wkey)
                st = existing or TicketState(wkey, source="manual")
                if st.watch and st.step in REWATCH_STEPS:
                    _start_watch(st, now, check=args.check.strip(), repo=args.repo or st.watch.get("repo"))
                    store.save(st)
                    print(f"{wkey} is watched again; the next run looks for its MR.")
                    return 0
                if st.watch:
                    st.watch["check"] = args.check.strip()
                    if args.repo is not None:
                        st.watch["repo"] = args.repo
                    st.log(f"watch check changed to {st.watch['check']} (repo: {st.watch.get('repo') or 'not set'})", now)
                    store.save(st)
                    print(f"{wkey}: check updated")
                    return 0
                if existing is not None and (st.step in PRE_GATE1_STEPS or st.step == "dormant"
                                             or st.step in phase2.ACTIVE_STEPS):
                    print(f"Error: {wkey} is still in {st.step}; finish or skip it first.", file=sys.stderr)
                    return 2
                _start_watch(st, now, check=args.check.strip(), repo=args.repo)
                store.save(st)
                print(f"{wkey} is watched; the next run looks for its MR.")
                return 0
            if args.add is not None:
                st = TicketState(key, source="manual")
                if store.load(st.key) is None:
                    st.log("added by hand", now)
                    store.save(st)
                print(f"{st.key} is queued; the next run picks it up.")
                return 0
            ctx = Ctx(cfg=cfg, store=store,
                      jira=JiraClient(cfg.jira_base_url, cfg.atlassian_email, cfg.atlassian_api_token),
                      slack=SlackClient(cfg.slack_bot_token), claude=run_claude, now=now, dry_run=args.dry_run)
            run_once(ctx)
    except AlreadyRunning:
        print("Another run is in progress; exiting.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
