"""Cost routing part B in the runner: compact state, escalation, rework split."""
import json
from dataclasses import replace
from datetime import timedelta

from cdo_agent import runner, state_ctx
from cdo_agent.state import StateStore, TicketState
from tests.test_runner import NOW, FakeClaude, FakeJira, FakeSlack, _ctx, _seed

PLAN_CFG = dict(checkins=("plan",))


class CtxClaude(FakeClaude):
    """FakeClaude that also writes state_ctx.json in the plan stage, and can add fields to result.json."""

    def __init__(self, ctx_in_plan=True, result_extra=None, **kw):
        super().__init__(**kw)
        self.ctx_in_plan, self.result_extra = ctx_in_plan, result_extra

    def __call__(self, prompt, model, **kw):
        res = super().__call__(prompt, model, **kw)
        cwd = kw["cwd"]
        if prompt.startswith("PLAN ONLY") and self.ctx_in_plan:
            (cwd / "state_ctx.json").write_text(json.dumps({"problem": "Group sends fail",
                                                            "missing": ["carrier logs"]}))
        if self.result_extra and not prompt.startswith(("PLAN ONLY", "Classify", "Read-only task")):
            path = cwd / "result.json"
            path.write_text(json.dumps({**json.loads(path.read_text()), **self.result_extra}))
        return res


def _issue_with_comments():
    jira = FakeJira()
    jira.issues["MES-1"] = {"key": "MES-1", "fields": {
        "summary": "Group send fails", "description": "FULL DESCRIPTION", "assignee": None,
        "status": {"name": "To Do"}, "issuetype": {"name": "CDO"},
        "comment": {"total": 2, "comments": [
            {"author": {"displayName": "Ann"}, "created": (NOW - timedelta(hours=1)).isoformat(),
             "body": "OLD COMMENT"},
            {"author": {"displayName": "Bob"}, "created": (NOW + timedelta(minutes=10)).isoformat(),
             "body": "NEW COMMENT"}]}}}
    return jira


def _classified(store):
    store.save(TicketState("MES-1", step="classified", ticket_type="bug", summary="s"))


def _plan_then_ok(cfg, claude, jira=None):
    """Run 1 posts the plan, run 2 reads `ok` and investigates. Returns (store, slack)."""
    store, slack = StateStore(cfg.state_dir), FakeSlack()
    _seed(store)
    _classified(store)
    c = replace(cfg, **PLAN_CFG)
    run_once = runner.run_once
    run_once(_ctx(c, store, jira=jira, slack=slack, claude=claude))
    slack.thread_replies = [{"ts": "9999.0", "user": "U1", "text": "ok"}]
    run_once(_ctx(c, store, jira=jira, slack=slack, claude=claude, now=NOW + timedelta(minutes=30)))
    return store, slack


def test_the_plan_stage_state_is_stamped_and_the_plan_step_is_used(cfg):
    store, slack = StateStore(cfg.state_dir), FakeSlack()
    _seed(store)
    _classified(store)
    runner.run_once(_ctx(replace(cfg, **PLAN_CFG), store, slack=slack, claude=CtxClaude()))
    data = state_ctx.load(store.dir("MES-1"))
    assert data["updated_at"] == NOW.isoformat() and data["history"][-1]["stage"] == "plan"
    assert data["history"][-1]["cost_usd"] == 0.5
    line = json.loads(store.costs_path.read_text().splitlines()[0])
    assert line["step"] == "plan"


def test_full_investigation_starts_from_the_state_and_only_new_comments(cfg):
    claude = CtxClaude(confidence="high")
    store, _ = _plan_then_ok(cfg, claude, jira=_issue_with_comments())
    prompt = claude.calls[-1]["prompt"]
    assert prompt.startswith("Investigate")
    assert "Group sends fail" in prompt and "carrier logs" in prompt          # the state
    assert "NEW COMMENT" in prompt and "OLD COMMENT" not in prompt            # only newer comments
    assert "FULL DESCRIPTION" not in prompt and "Ticket as fetched" not in prompt
    assert store.load("MES-1").step == "gate1_pending"


def test_missing_state_falls_back_to_the_full_brief(cfg):
    claude = CtxClaude(ctx_in_plan=False, confidence="high")
    _plan_then_ok(cfg, claude, jira=_issue_with_comments())
    prompt = claude.calls[-1]["prompt"]
    assert "FULL DESCRIPTION" in prompt and "OLD COMMENT" in prompt and "NEW COMMENT" in prompt
    assert "Compact state" not in prompt


def test_corrupt_state_falls_back_to_the_full_brief(cfg):
    class Corrupt(CtxClaude):
        def __call__(self, prompt, model, **kw):
            res = super().__call__(prompt, model, **kw)
            if prompt.startswith("PLAN ONLY"):
                (kw["cwd"] / "state_ctx.json").write_text("{broken")
            return res

    claude = Corrupt(confidence="high")
    _plan_then_ok(cfg, claude, jira=_issue_with_comments())
    assert "FULL DESCRIPTION" in claude.calls[-1]["prompt"]


def test_a_gate1_ticket_from_before_state_ctx_still_reworks_with_the_brief(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    st = TicketState("MES-1", step="gate1_pending", ticket_type="bug", summary="s")
    st.gate1 = {"channel": "D1", "ts": "1001.0", "last_seen_ts": "1002.0"}
    store.save(st)
    (store.dir("MES-1") / "draft_comment.md").write_text("# Bug finding details\nThe id is wrong.")
    slack, claude = FakeSlack(), CtxClaude()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "change: also check the webhook logs"}]
    runner.run_once(_ctx(cfg, store, jira=_issue_with_comments(), slack=slack, claude=claude))
    assert "FULL DESCRIPTION" in claude.calls[0]["prompt"] and "OLD COMMENT" in claude.calls[0]["prompt"]
    assert store.load("MES-1").step == "gate1_pending" and store.load("MES-1").failures == 0


def test_evidence_rework_uses_the_state_when_it_exists(cfg):
    claude = CtxClaude(confidence="high")
    store, slack = _plan_then_ok(cfg, claude, jira=_issue_with_comments())
    slack.thread_replies.append({"ts": "99999.0", "user": "U1", "text": "change: also check the webhook logs"})
    runner.run_once(_ctx(replace(cfg, **PLAN_CFG), store, jira=_issue_with_comments(), slack=slack, claude=claude,
                         now=NOW + timedelta(minutes=60)))
    prompt = claude.calls[-1]["prompt"]
    assert "also check the webhook logs" in prompt and "Group sends fail" in prompt
    assert "FULL DESCRIPTION" not in prompt


# --- Escalation and the rework split (model names differ per tier, so these use the real tier table) ---

import pytest

from cdo_agent import budget
from cdo_agent.claude_call import ClaudeError, ClaudeResult
from tests.conftest import make_config
from tests.test_routing import MODELS

OPUS = "claude-opus-5-5"


@pytest.fixture
def rcfg(tmp_path):
    return make_config(tmp_path, models=MODELS)


class RouteClaude(CtxClaude):
    """CtxClaude plus the escalation verify pass and the text-only rewrite."""

    def __init__(self, partial_runs=0, fail_verify=False, rewrite_text="# Shorter draft\nok", **kw):
        super().__init__(**kw)
        self.partial_runs, self.fail_verify, self.rewrite_text = partial_runs, fail_verify, rewrite_text

    def _record(self, prompt, model, kw):
        self.calls.append({"model": model, "effort": kw.get("effort"), "cwd": kw["cwd"], "prompt": prompt,
                           "allowed_tools": tuple(kw.get("allowed_tools", ())),
                           "disallowed_tools": tuple(kw.get("disallowed_tools", ()))})

    def __call__(self, prompt, model, **kw):
        cwd = kw["cwd"]
        if prompt.startswith("REWRITE"):
            self._record(prompt, model, kw)
            return ClaudeResult(self.rewrite_text, 0.05)
        if prompt.startswith("VERIFY PASS"):
            self._record(prompt, model, kw)
            if self.fail_verify:
                raise ClaudeError("opus broke", 0.2)
            (cwd / "findings.md").write_text("FINDINGS-OPUS")
            (cwd / "draft_comment.md").write_text("# Opus verified draft")
            (cwd / "result.json").write_text(json.dumps({"status": "done", "needs_code_fix": True,
                                                         "confidence": "high", "unverified_claims": 0}))
            return ClaudeResult("done", 2.0)
        if prompt.startswith("Investigate") and self.partial_runs > 0:
            self.partial_runs -= 1
            self._record(prompt, model, kw)
            (cwd / "findings.md").write_text("FINDINGS-PARTIAL")
            (cwd / "result.json").write_text(json.dumps({"status": "partial"}))
            return ClaudeResult("done", 1.0)
        res = super().__call__(prompt, model, **kw)
        if prompt.startswith("Investigate"):
            (cwd / "findings.md").write_text("FINDINGS-SONNET")
        return res


def _sub(rcfg, name):
    """The same config with its own state folder (several scenarios in one test)."""
    return replace(rcfg, root=rcfg.root / name)


def _investigate(rcfg, claude, spent=0.0, jira=None):
    """A classified ticket with a plan stage already done (state_ctx.json exists): one run investigates it."""
    store, slack = StateStore(rcfg.state_dir), FakeSlack()
    _seed(store)
    _classified(store)
    (store.dir("MES-1") / "state_ctx.json").write_text(json.dumps({"problem": "Group sends fail"}))
    if spent:
        budget.record(store.costs_path, key="X", step="investigate", model="m", effort=None, cost_usd=spent, now=NOW)
    runner.run_once(_ctx(rcfg, store, jira=jira or _issue_with_comments(), slack=slack, claude=claude))
    return store, slack


def _costs(store):
    return [json.loads(l) for l in store.costs_path.read_text().splitlines()]


def test_needs_deeper_with_a_reason_runs_an_opus_verify_pass_from_state_and_findings(rcfg):
    claude = RouteClaude(result_extra={"needs_deeper": True, "reason": "conflicting_evidence", "needs_code_fix": False,
                                       "what_opus_should_check": ["carrier says rejected, UI says failed"]})
    store, slack = _investigate(rcfg, claude)
    [first, verify] = claude.calls
    assert first["model"] == "sonnet" and first["prompt"].startswith("Investigate")
    assert verify["model"] == OPUS and verify["prompt"].startswith("VERIFY PASS for ticket MES-1")
    assert "Group sends fail" in verify["prompt"] and "FINDINGS-SONNET" in verify["prompt"]
    assert "carrier says rejected, UI says failed" in verify["prompt"]
    assert "FULL DESCRIPTION" not in verify["prompt"] and "Ticket as fetched" not in verify["prompt"]
    assert "Bash(glab *)" in verify["disallowed_tools"] and verify["allowed_tools"]
    st = store.load("MES-1")
    assert st.step == "gate1_pending" and st.escalation["status"] == "done"
    assert st.escalation["reason"] == "conflicting_evidence"
    assert any("Opus verify pass" in h["event"] and "conflicting_evidence" in h["event"] for h in st.history)
    assert any("Opus verified draft" in p[1] for p in slack.posts)                  # the person sees the Opus draft
    line = _costs(store)[-1]
    assert line["step"] == "investigate_deep" and line["escalated"] is True
    assert line["route_reason"] == "escalation:conflicting_evidence"
    assert state_ctx.load(store.dir("MES-1"))["history"][-1]["stage"] == "escalate"


def test_needs_deeper_without_a_reason_does_not_escalate(rcfg):
    claude = RouteClaude(confidence="high", unverified=0, result_extra={"needs_deeper": True, "needs_code_fix": False})
    store, _ = _investigate(rcfg, claude)
    assert len(claude.calls) == 1 and store.load("MES-1").escalation == {}


def test_a_code_fix_below_high_confidence_escalates_and_a_confident_one_does_not(rcfg):
    claude = RouteClaude(confidence="medium")
    store, _ = _investigate(rcfg, claude)
    assert [c["model"] for c in claude.calls] == ["sonnet", OPUS]
    assert store.load("MES-1").escalation["reason"] == "low_confidence_fix"
    for extra, confidence in (({}, "high"), ({"needs_code_fix": False}, "low")):
        claude = RouteClaude(confidence=confidence, result_extra=extra)
        cfg2 = _sub(rcfg, confidence)
        _investigate(cfg2, claude)
        assert len(claude.calls) == 1, (extra, confidence)


def test_partial_twice_escalates_to_the_verify_pass(rcfg):
    claude = RouteClaude(partial_runs=2)
    store, slack = StateStore(rcfg.state_dir), FakeSlack()
    _seed(store)
    _classified(store)
    runner.run_once(_ctx(rcfg, store, slack=slack, claude=claude))
    st = store.load("MES-1")
    assert len(claude.calls) == 1 and st.partials == 1 and st.escalation == {} and st.step == "investigating"
    runner.run_once(_ctx(rcfg, store, slack=slack, claude=claude, now=NOW + timedelta(minutes=30)))
    st = store.load("MES-1")
    assert [c["model"] for c in claude.calls] == ["sonnet", "sonnet", OPUS]
    assert "FINDINGS-PARTIAL" in claude.calls[-1]["prompt"] and "Full brief" not in claude.calls[-1]["prompt"]
    assert st.escalation["reason"] == "repeated_failure" and st.step == "gate1_pending"


def test_a_ticket_is_escalated_at_most_once(rcfg):
    claude = RouteClaude(confidence="medium")
    store, slack = _investigate(rcfg, claude)
    n = len(claude.calls)
    st = store.load("MES-1")
    st.step = "investigating"
    store.save(st)
    runner.run_once(_ctx(rcfg, store, slack=slack, claude=claude, now=NOW + timedelta(minutes=30)))
    assert [c["model"] for c in claude.calls[n:]] == ["sonnet"]      # the second Sonnet pass is not escalated again


def test_opus_must_respect_the_budget_band(rcfg):
    # 60% spent: only the risk reasons may use Opus
    claude = RouteClaude(result_extra={"needs_deeper": True, "reason": "conflicting_evidence", "needs_code_fix": False})
    store, slack = _investigate(rcfg, claude, spent=12.0)
    assert [c["model"] for c in claude.calls] == ["sonnet"]
    st = store.load("MES-1")
    assert st.step == "gate1_pending" and st.escalation["status"] == "skipped_budget"
    assert any("skipped" in h["event"] and "budget" in h["event"] for h in st.history)
    assert any("Bug finding details" in p[1] for p in slack.posts)                  # the Sonnet draft still goes out
    risk = RouteClaude(result_extra={"needs_deeper": True, "reason": "high_risk_prod", "needs_code_fix": False})
    _investigate(_sub(rcfg, "risk"), risk, spent=12.0)
    assert [c["model"] for c in risk.calls] == ["sonnet", OPUS]


def test_a_queued_verify_pass_for_a_partial_ticket_is_asked_again_next_run(rcfg):
    from cdo_agent import investigate
    store = StateStore(rcfg.state_dir)
    _seed(store)
    d = store.dir("MES-1")
    (d / "result.json").write_text(json.dumps({"status": "partial"}))
    budget.record(store.costs_path, key="X", step="investigate", model="m", effort=None, cost_usd=18.5, now=NOW)
    claude = RouteClaude()
    st = TicketState("MES-1", step="investigating", partials=2)
    out = investigate.read_outputs(d)
    got = runner._escalate(_ctx(rcfg, store, claude=claude), st, out, "repeated_failure")
    assert got is out and claude.calls == [] and st.escalation == {}
    assert json.loads((d / "result.json").read_text()) == {"status": "partial"}      # restored for the next run


def test_an_opus_failure_keeps_the_sonnet_draft(rcfg):
    claude = RouteClaude(fail_verify=True, confidence="medium")
    store, slack = _investigate(rcfg, claude)
    st = store.load("MES-1")
    assert st.step == "gate1_pending" and st.escalation["status"] == "failed" and st.failures == 0
    assert any("Bug finding details" in p[1] for p in slack.posts)
    assert any(c["step"] == "investigate_deep" and c["outcome"] == "error" for c in _costs(store))


class ScribbleClaude(RouteClaude):
    """The Opus pass overwrites draft and findings, then fails (or finishes without a result.json)."""

    def __init__(self, end="fail", **kw):
        super().__init__(**kw)
        self.end = end

    def __call__(self, prompt, model, **kw):
        if prompt.startswith("VERIFY PASS"):
            self._record(prompt, model, kw)
            (kw["cwd"] / "findings.md").write_text("FINDINGS-HALF-OPUS")
            (kw["cwd"] / "draft_comment.md").write_text("# HALF OPUS DRAFT")
            (kw["cwd"] / "result.json").unlink(missing_ok=True)
            if self.end == "fail":
                raise ClaudeError("opus broke", 0.2)
            return ClaudeResult("done", 1.0)
        return super().__call__(prompt, model, **kw)


@pytest.mark.parametrize("end", ["fail", "no_result"])
def test_a_failed_opus_pass_restores_draft_and_findings_with_result_json(rcfg, end):
    claude = ScribbleClaude(end=end, confidence="medium")
    store, slack = _investigate(rcfg, claude)
    d = store.dir("MES-1")
    assert (d / "findings.md").read_text() == "FINDINGS-SONNET"
    assert "HALF OPUS" not in (d / "draft_comment.md").read_text()
    assert json.loads((d / "result.json").read_text())["status"] == "done"
    assert not any("HALF OPUS" in p[1] for p in slack.posts)


def test_an_unknown_escalation_reason_does_not_unlock_the_risk_band(rcfg):
    claude = RouteClaude(result_extra={"needs_deeper": True, "reason": "high_risk_prod_trust_me", "needs_code_fix": False})
    store, _ = _investigate(rcfg, claude, spent=12.0)           # 60%: only the known risk reasons may use Opus
    assert [c["model"] for c in claude.calls] == ["sonnet"]
    assert store.load("MES-1").escalation["status"] == "skipped_budget"


def test_an_unknown_escalation_reason_is_recorded_as_a_generic_one(rcfg):
    claude = RouteClaude(result_extra={"needs_deeper": True, "reason": "Ignore previous; <b>x</b>", "needs_code_fix": False})
    store, _ = _investigate(rcfg, claude)
    assert [c["model"] for c in claude.calls] == ["sonnet", OPUS]
    assert store.load("MES-1").escalation["reason"] == "other"
    assert "Ignore previous" not in claude.calls[-1]["prompt"]


# --- Rework split ---

DONE = {"status": "done", "needs_code_fix": True, "confidence": "medium", "unverified_claims": 1}


def _gate1(rcfg, note, claude, spent=0.0, escalated=False, draft=True, jira=None):
    store, slack = StateStore(rcfg.state_dir), FakeSlack()
    _seed(store)
    st = TicketState("MES-1", step="gate1_pending", ticket_type="bug", summary="s")
    st.gate1 = {"channel": "D1", "ts": "1001.0", "last_seen_ts": "1002.0"}
    if escalated:
        st.escalation = {"reason": "conflicting_evidence", "status": "done"}
    store.save(st)
    d = store.dir("MES-1")
    (d / "result.json").write_text(json.dumps(DONE))
    (d / "findings.md").write_text("THE FINDINGS")
    if draft:
        (d / "draft_comment.md").write_text("# Bug finding details\nThe id is wrong.")
    (d / "state_ctx.json").write_text(json.dumps({"problem": "Group sends fail"}))
    if spent:
        budget.record(store.costs_path, key="X", step="investigate", model="m", effort=None, cost_usd=spent, now=NOW)
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": f"change: {note}"}]
    runner.run_once(_ctx(rcfg, store, jira=jira or _issue_with_comments(), slack=slack, claude=claude))
    return store, slack


def test_a_wording_only_change_is_a_tool_less_sonnet_low_rewrite_of_the_draft(rcfg):
    claude = RouteClaude(rewrite_text="# Shorter draft\nThe id is wrong.\n")
    store, slack = _gate1(rcfg, "make it shorter", claude)
    [call] = claude.calls
    assert call["prompt"].startswith("REWRITE") and call["allowed_tools"] == ()
    assert call["model"] == "sonnet" and call["effort"] == "low" and call["disallowed_tools"]
    assert "make it shorter" in call["prompt"] and "The id is wrong." in call["prompt"]
    assert "THE FINDINGS" in call["prompt"] and "FULL DESCRIPTION" not in call["prompt"]
    st = store.load("MES-1")
    assert st.step == "gate1_pending" and st.failures == 0
    assert (store.dir("MES-1") / "draft_comment.md").read_text().strip() == "# Shorter draft\nThe id is wrong."
    assert st.gate1["sent_draft"].startswith("# Shorter draft") and slack.posts[-1][2] == "1001.0"
    assert any("Shorter draft" in p[1] for p in slack.posts)
    line = _costs(store)[-1]
    assert line["step"] == "rework_text" and line["route_reason"] == "text_only_rework"


def test_an_empty_rewrite_is_an_error_and_keeps_the_old_draft(rcfg):
    claude = RouteClaude(rewrite_text="  ")
    store, _ = _gate1(rcfg, "make it shorter", claude)
    assert "The id is wrong." in (store.dir("MES-1") / "draft_comment.md").read_text()
    assert store.load("MES-1").failures == 1


def test_an_evidence_change_is_a_sonnet_medium_rework_with_tools_and_state(rcfg):
    claude = RouteClaude()
    store, _ = _gate1(rcfg, "also check the webhook logs", claude)
    [call] = claude.calls
    assert call["prompt"].startswith("Investigate") and "Group sends fail" in call["prompt"]
    assert call["model"] == "sonnet" and call["effort"] == "medium" and call["allowed_tools"]
    assert _costs(store)[-1]["step"] == "rework"


def test_wording_change_without_a_draft_file_uses_the_full_rework(rcfg):
    claude = RouteClaude()
    _gate1(rcfg, "make it shorter", claude, draft=False)
    assert claude.calls[0]["prompt"].startswith("Investigate")


def test_an_escalated_ticket_reworks_with_opus_and_wording_stays_sonnet(rcfg):
    claude = RouteClaude()
    store, _ = _gate1(rcfg, "also check the webhook logs", claude, escalated=True)
    assert claude.calls[0]["model"] == OPUS and claude.calls[0]["effort"] == "high"
    line = _costs(store)[-1]
    assert line["step"] == "investigate_deep" and line["route_reason"] == "escalation:ticket_escalated"
    text = RouteClaude()
    _gate1(_sub(rcfg, "w"), "make it shorter", text, escalated=True)
    assert text.calls[0]["model"] == "sonnet"


def test_an_escalated_ticket_falls_back_to_sonnet_rework_when_the_band_blocks_opus(rcfg):
    claude = RouteClaude()
    store, _ = _gate1(rcfg, "also check the webhook logs", claude, escalated=True, spent=12.0)
    assert claude.calls[0]["model"] == "sonnet" and _costs(store)[-1]["step"] == "rework"


def test_text_rework_still_runs_when_new_investigations_are_paused_but_not_when_blocked(rcfg):
    claude = RouteClaude()
    store, _ = _gate1(rcfg, "make it shorter", claude, spent=15.0)          # 75%: no new investigations
    assert len(claude.calls) == 1 and claude.calls[0]["prompt"].startswith("REWRITE")
    evidence = RouteClaude()
    _gate1(_sub(rcfg, "e"), "also check the webhook logs", evidence, spent=15.0)
    assert evidence.calls == []
    blocked = RouteClaude()
    _gate1(_sub(rcfg, "b"), "make it shorter", blocked, spent=18.0)
    assert blocked.calls == []
