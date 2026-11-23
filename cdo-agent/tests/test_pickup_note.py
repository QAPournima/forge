"""The one-line "picked up" note when a ticket is classified for investigation (review channel only, never Jira)."""
from dataclasses import replace
from datetime import timedelta

from cdo_agent.gate1 import AGENT_MARK
from cdo_agent.runner import run_once
from cdo_agent.state import StateStore, TicketState
from tests.test_runner import NOW, FakeClaude, FakeJira, FakeSlack, _ctx, _seed


def _new(cfg, classify='{"type": "bug", "reason": "r"}', source="jira"):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-2", step="new", source=source))
    return store, FakeSlack(), FakeJira(), FakeClaude(classify=classify)


def test_a_bug_gets_one_picked_up_line_when_it_is_classified(cfg):
    c = replace(cfg, checkins=("plan",))
    store, slack, jira, claude = _new(c)
    run_once(_ctx(c, store, jira, slack, claude))
    assert [p[1] for p in slack.posts] == [AGENT_MARK + ":eyes: *MES-2* — MES-2 summary picked up (bug). "
                                           "I'll post my plan here on the next run."]
    assert slack.posts[0][2] is None and jira.comments == [] and store.load("MES-2").pickup_noted is True


def test_without_a_plan_check_in_the_note_promises_the_draft(cfg):
    store, slack, jira, claude = _new(cfg)
    run_once(_ctx(cfg, store, jira, slack, claude))
    assert "I'll post my draft here once I've investigated." in slack.posts[0][1]


def test_the_plan_is_not_preceded_by_a_second_note_and_the_note_is_once_per_ticket(cfg):
    c = replace(cfg, checkins=("plan",))
    store, slack, jira, claude = _new(c)
    run_once(_ctx(c, store, jira, slack, claude))
    run_once(_ctx(c, store, jira, slack, claude, now=NOW + timedelta(minutes=30)))     # the plan goes out
    st = store.load("MES-2")
    assert st.step == "plan_pending"
    assert sum("picked up" in p[1] for p in slack.posts) == 1 and "Plan check-in" in slack.posts[1][1]
    st.step = "new"                                                                       # classified again (a retry)
    store.save(st)
    run_once(_ctx(c, store, jira, slack, claude, now=NOW + timedelta(hours=1)))
    assert sum("picked up" in p[1] for p in slack.posts) == 1


def test_no_pickup_note_for_tickets_that_are_not_worked_on_or_were_asked_in_a_thread(cfg):
    for kind in ("operational", "unsure", "data_change"):
        store, slack, jira, claude = _new(cfg, classify='{"type": "%s", "reason": "r"}' % kind)
        run_once(_ctx(cfg, store, jira, slack, claude))
        assert store.load("MES-2").step == "skipped_needs_human" and not any("picked up" in p[1] for p in slack.posts)
    store, slack, jira, claude = _new(cfg, source="ask")
    run_once(_ctx(cfg, store, jira, slack, claude))
    assert store.load("MES-2").step == "classified" and slack.posts == []


def test_a_failed_note_does_not_fail_the_classification(cfg):
    store, slack, jira, claude = _new(cfg)
    slack.post_dm = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("slack down"))
    ctx = _ctx(cfg, store, jira, slack, claude)
    run_once(ctx)
    st = store.load("MES-2")
    assert st.step == "classified" and st.failures == 0 and st.pickup_noted is False
    assert any("could not send the picked up note" in m for m in ctx.log)
