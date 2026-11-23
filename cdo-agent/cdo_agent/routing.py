"""Pick model, effort and call cap for one Claude call from the step, today's spend and any escalation.

The rules are the budget table in docs/cost-analysis-2026-10-07.md (7.5). Phase 3 validation makes no
Claude call, so nothing here can stop it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from cdo_agent import budget
from cdo_agent.claude_call import ClaudeError

# Opus steps and the Sonnet step each one falls back to without an escalation reason.
OPUS_STEPS = {"investigate_deep": "investigate", "fix_deep": "fix"}
# In the 50-75% band Opus is only for these reasons.
RISK_REASONS = ("high_risk_prod", "repeated_failure")
# Every reason a call may carry. Reasons from model output are checked against this (anything else becomes "other").
KNOWN_REASONS = ("conflicting_evidence", "distributed_or_race", "architecture", "repeated_failure", "high_risk_prod",
                 "low_confidence_fix", "ticket_escalated")
# Steps that may still run between 75% and 90% of the daily cap (new investigations wait).
LOW_COST_STEPS = ("classify", "slack_intake", "plan", "rework_text", "reply_intent", "answer")


class BudgetQueued(ClaudeError):
    """The budget band does not allow this step today; nothing was called or spent."""

    def __init__(self, msg: str):
        super().__init__(msg, 0.0)


@dataclass(frozen=True)
class Route:
    model: str
    effort: str | None
    call_cap: float
    reason: str            # default | escalation:<why> | budget_downgrade | text_only_rework | blocked_opus | queued
    budget_band: str       # normal | lower_effort | no_new_investigations | blocked
    budget_decision: str   # allowed | downgraded | blocked_opus | queued
    step: str              # the step actually used (differs from the asked one when Opus was blocked)
    escalated: bool = False


def _cap(cfg, step: str, spent: float, cap: float) -> float:
    left = max(cap - spent, 0.0)
    step_cap = cfg.step_cap(step)
    return left if step_cap is None else min(step_cap, left)


def route(step: str, *, spent: float, cap: float, cfg, escalation_reason: str | None = None,
          ticket_escalated: bool = False) -> Route:
    band = budget.band(spent, cap)
    why = escalation_reason or ("ticket_escalated" if ticket_escalated else None)
    used, decision, reason, escalated = step, "allowed", "default", False

    if band == "blocked" and step != "classify":
        allowed = False
    elif band == "no_new_investigations" and step not in LOW_COST_STEPS:
        allowed = False
    else:
        allowed = True
    if not allowed:
        model, effort = cfg.model_for(step)
        return Route(model, effort, 0.0, "queued", band, "queued", step)

    if step in OPUS_STEPS:
        ok = why is not None and (band == "normal" or why in RISK_REASONS)
        if ok:
            reason, escalated = f"escalation:{why}", True
        else:
            used, decision, reason = OPUS_STEPS[step], "blocked_opus", "blocked_opus"
    model, effort = cfg.model_for(used)
    if step == "rework_text":
        reason = "text_only_rework"
    if band != "normal" and effort and not escalated:   # Sonnet effort -1 once half the day is spent
        lowered = budget.lower(effort)
        if lowered != effort:
            effort = lowered
            if decision == "allowed":
                decision, reason = "downgraded", "budget_downgrade"
    return Route(model, effort, _cap(cfg, used, spent, cap), reason, band, decision, used, escalated)


# A `change:` note is wording-only when it asks about wording, length, tone or format and brings no new
# evidence or content to look for. Anything unclear is not wording-only (the full rework is the safe side).
_WORDING = re.compile(r"\b(shorter|shorten|short|concise|brief|tighten|trim|wording|reword|rephrase|rewrite|tone|"
                      r"polite|formal|friendly|friendlier|plain english|simpler|simplify|clearer|format|formatting|"
                      r"bullets?|heading|headings|title|typo|typos|spelling|grammar|capitali[sz]e|remove|drop|cut|"
                      r"omit|reorder|merge)\b", re.IGNORECASE)
_NEW_CONTENT = re.compile(r"\b(check|look|verify|investigate|search|find|query|datadog|logs?|traces?|spans?|code|repo|"
                          r"ticket|jira|slack|mr|pipeline|screenshots?|attachments?|why|root cause|reproduce|test|"
                          r"compare|confirm|evidence|links?|permalinks?|ids?|lines?|add|include|mention|explain|also|"
                          r"details?|sections?|examples?|wrong|incorrect|re-?investigate)\b", re.IGNORECASE)


def wording_only(note: str) -> bool:
    """True when the note only changes wording, length, tone or format of the draft."""
    return bool(_WORDING.search(note or "")) and not _NEW_CONTENT.search(note or "")
