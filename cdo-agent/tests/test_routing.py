import json

import pytest

from cdo_agent import runner
from cdo_agent.routing import BudgetQueued, route
from cdo_agent.state import StateStore
from tests.conftest import make_config
from tests.test_runner import NOW, FakeClaude, _ctx, _seed

MODELS = {"slack_intake": {"model": "haiku"}, "classify": {"model": "haiku"},
          "plan": {"model": "sonnet", "effort": "medium"}, "investigate": {"model": "sonnet", "effort": "high"},
          "investigate_deep": {"model": "claude-opus-5-5", "effort": "high"},
          "rework_text": {"model": "sonnet", "effort": "low"}, "rework": {"model": "sonnet", "effort": "medium"},
          "task_plan": {"model": "sonnet", "effort": "medium"}, "task_work": {"model": "sonnet", "effort": "high"},
          "task_rework": {"model": "sonnet", "effort": "low"}}
CAP = 20.0


@pytest.fixture
def rcfg(tmp_path):
    return make_config(tmp_path, models=MODELS)


def r(rcfg, step, spent=0.0, **kw):
    return route(step, spent=spent, cap=CAP, cfg=rcfg, **kw)


def test_normal_band_uses_the_configured_tier_and_step_cap(rcfg):
    x = r(rcfg, "investigate")
    assert (x.model, x.effort, x.call_cap) == ("sonnet", "high", 4.0)
    assert (x.reason, x.budget_band, x.budget_decision, x.step, x.escalated) == \
        ("default", "normal", "allowed", "investigate", False)
    x = r(rcfg, "classify")
    assert (x.model, x.effort, x.call_cap) == ("haiku", None, 0.10)


def test_call_cap_is_limited_by_what_is_left(rcfg):
    assert r(rcfg, "investigate", spent=9.0).call_cap == 4.0
    assert route("investigate", spent=0.5, cap=1.0, cfg=rcfg).call_cap == 0.5


def test_opus_needs_an_escalation_reason(rcfg):
    x = r(rcfg, "investigate_deep")
    assert (x.model, x.effort, x.step) == ("sonnet", "high", "investigate")      # downgraded to the Sonnet step
    assert (x.budget_decision, x.reason, x.escalated, x.call_cap) == ("blocked_opus", "blocked_opus", False, 4.0)
    x = r(rcfg, "investigate_deep", escalation_reason="low_confidence")
    assert (x.model, x.effort, x.call_cap, x.step) == ("claude-opus-5-5", "high", 7.0, "investigate_deep")
    assert (x.reason, x.escalated, x.budget_decision) == ("escalation:low_confidence", True, "allowed")
    x = r(rcfg, "investigate_deep", ticket_escalated=True)
    assert x.model == "claude-opus-5-5" and x.reason == "escalation:ticket_escalated" and x.escalated


def test_lower_effort_band_drops_sonnet_effort_and_limits_opus(rcfg):
    x = r(rcfg, "investigate", spent=10.0)
    assert (x.effort, x.budget_band, x.budget_decision, x.reason) == ("medium", "lower_effort", "downgraded",
                                                                       "budget_downgrade")
    assert r(rcfg, "classify", spent=10.0).budget_decision == "allowed"
    x = r(rcfg, "rework_text", spent=10.0)
    assert (x.effort, x.reason, x.budget_decision) == ("low", "text_only_rework", "allowed")
    x = r(rcfg, "investigate_deep", spent=10.0, escalation_reason="low_confidence")   # not a risk reason
    assert (x.model, x.step, x.budget_decision) == ("sonnet", "investigate", "blocked_opus")
    assert x.effort == "medium"
    for why in ("high_risk_prod", "repeated_failure"):
        x = r(rcfg, "investigate_deep", spent=10.0, escalation_reason=why)
        assert (x.model, x.effort, x.budget_decision, x.reason) == ("claude-opus-5-5", "high", "allowed",
                                                                     f"escalation:{why}")


def test_no_new_investigations_band_keeps_classify_plan_and_text_rework(rcfg):
    for step in ("classify", "slack_intake", "plan", "rework_text"):
        x = r(rcfg, step, spent=15.0)
        assert x.budget_decision in ("allowed", "downgraded") and x.budget_band == "no_new_investigations", step
    for step in ("investigate", "investigate_deep", "rework", "task_plan", "task_work", "task_rework"):
        assert r(rcfg, step, spent=15.0, escalation_reason="high_risk_prod").budget_decision == "queued", step


def test_blocked_band_allows_only_classify(rcfg):
    assert r(rcfg, "classify", spent=18.0).budget_decision == "allowed"
    for step in ("slack_intake", "plan", "rework_text", "investigate", "investigate_deep"):
        x = r(rcfg, step, spent=18.0)
        assert x.budget_decision == "queued" and x.budget_band == "blocked", step


def test_old_settings_without_new_steps_still_route(tmp_path):
    cfg = make_config(tmp_path)    # only classify, slack_intake, investigate, rework
    x = r(cfg, "investigate_deep", escalation_reason="low_confidence")
    assert x.model == "opus"       # falls back to the investigate model


def test_ask_claude_logs_route_fields_and_passes_the_cap(tmp_path):
    cfg = make_config(tmp_path, models=MODELS)
    store = StateStore(cfg.state_dir)
    _seed(store)
    spy = FakeClaude()
    ctx = _ctx(cfg, store, claude=spy)
    runner._ask_claude(ctx, "investigate_deep", "MES-1", "p", store.dir("MES-1"), deny=("Bash",))
    assert spy.calls[0]["model"] == "sonnet"                                    # no reason, so downgraded
    line = json.loads(store.costs_path.read_text().splitlines()[0])
    assert (line["step"], line["budget_decision"], line["route_reason"]) == ("investigate", "blocked_opus",
                                                                              "blocked_opus")
    runner._ask_claude(ctx, "investigate_deep", "MES-1", "p", store.dir("MES-1"), deny=("Bash",),
                       escalation_reason="low_confidence")
    assert spy.calls[1]["model"] == "claude-opus-5-5"
    line = json.loads(store.costs_path.read_text().splitlines()[1])
    assert line["escalated"] is True and line["call_cap_usd"] == 7.0 and line["route_reason"] == "escalation:low_confidence"


def test_ask_claude_queues_without_calling_claude(tmp_path):
    cfg = make_config(tmp_path, models=MODELS)
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.costs_path.write_text(json.dumps({"date": NOW.date().isoformat(), "cost_usd": 16.0}) + "\n")
    spy = FakeClaude()
    with pytest.raises(BudgetQueued):
        runner._ask_claude(_ctx(cfg, store, claude=spy), "investigate", "MES-1", "p", store.dir("MES-1"),
                           deny=("Bash",))
    assert spy.calls == []
    line = json.loads(store.costs_path.read_text().splitlines()[-1])
    assert line["budget_decision"] == "queued" and line["outcome"] == "queued" and line["cost_usd"] == 0


def test_wording_only_notes_are_text_rework():
    from cdo_agent.routing import wording_only
    for note in ("make it shorter", "Shorter please", "use a friendlier tone", "rephrase the second paragraph",
                 "plain English, fewer bullets", "fix the typo in the title", "remove the last paragraph",
                 "more concise and use bullets"):
        assert wording_only(note), note


def test_notes_with_new_evidence_or_content_are_not_wording_only():
    from cdo_agent.routing import wording_only
    for note in ("add the Datadog link", "shorter, and check the webhook logs", "also look at the carrier callbacks",
                 "why did it fail for line 123?", "include the trace id", "verify the root cause",
                 "make it better", "", "this is wrong, re-investigate", "mention the MR and keep it short"):
        assert not wording_only(note), note


def test_ask_claude_if_blocked_queue_or_fallback_step(tmp_path):
    cfg = make_config(tmp_path, models=MODELS)
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.costs_path.write_text(json.dumps({"date": NOW.date().isoformat(), "cost_usd": 12.0}) + "\n")  # 60%
    spy = FakeClaude()
    ctx = _ctx(cfg, store, claude=spy)
    with pytest.raises(BudgetQueued):     # Opus not allowed for this reason in this band: do not run Sonnet instead
        runner._ask_claude(ctx, "investigate_deep", "MES-1", "p", store.dir("MES-1"), deny=("Bash",),
                           escalation_reason="conflicting_evidence", if_blocked="queue")
    assert spy.calls == []
    runner._ask_claude(ctx, "investigate_deep", "MES-1", "p", store.dir("MES-1"), deny=("Bash",),
                       ticket_escalated=True, if_blocked="rework")
    assert spy.calls[0]["model"] == "sonnet" and spy.calls[0]["effort"] == "low"    # rework (medium) lowered once
    line = json.loads(store.costs_path.read_text().splitlines()[-1])
    assert line["step"] == "rework"


# --- Phase 2 fix steps ---

FIX_MODELS = {**MODELS, "fix_plan": {"model": "sonnet", "effort": "medium"}, "fix": {"model": "sonnet", "effort": "high"},
              "fix_deep": {"model": "claude-opus-5-5", "effort": "high"},
              "fix_rework": {"model": "sonnet", "effort": "medium"},
              "canary_promote": {"model": "sonnet", "effort": "medium"}}


@pytest.fixture
def fcfg(tmp_path):
    return make_config(tmp_path, models=FIX_MODELS,
                       step_caps_usd={"fix_plan": 1, "fix": 6, "fix_deep": 7, "fix_rework": 2, "canary_promote": 2})


@pytest.mark.parametrize("step", ["fix_plan", "fix", "fix_deep", "fix_rework", "canary_promote"])
def test_fix_steps_queue_from_the_75_percent_band_and_are_not_low_cost(fcfg, step):
    assert step not in __import__("cdo_agent.routing", fromlist=["x"]).LOW_COST_STEPS
    x = r(fcfg, step, spent=15.0, escalation_reason="high_risk_prod")   # 75% of 20
    assert (x.budget_decision, x.call_cap) == ("queued", 0.0)
    assert r(fcfg, step, spent=0.0).budget_decision != "queued"


def test_fix_caps_and_the_lower_effort_band(fcfg):
    assert r(fcfg, "fix").call_cap == 6.0 and r(fcfg, "fix").effort == "high"
    mid = r(fcfg, "fix", spent=10.0)                          # 50%: effort one level down
    assert (mid.effort, mid.budget_decision) == ("medium", "downgraded")
    assert r(fcfg, "fix", spent=19.0 - 1.0).budget_decision == "queued"


def test_fix_deep_is_opus_only_for_a_listed_risk_else_falls_back_to_fix(fcfg):
    x = r(fcfg, "fix_deep", escalation_reason="high_risk_prod")
    assert (x.model, x.step, x.escalated, x.call_cap) == ("claude-opus-5-5", "fix_deep", True, 7.0)
    y = r(fcfg, "fix_deep")                                   # no reason: Sonnet fix
    assert (y.model, y.step, y.budget_decision) == ("sonnet", "fix", "blocked_opus")
    z = r(fcfg, "fix_deep", spent=12.0, escalation_reason="architecture")   # 60% band: only risk reasons keep Opus
    assert z.step == "fix"
    assert r(fcfg, "fix_deep", spent=12.0, escalation_reason="high_risk_prod").model == "claude-opus-5-5"
