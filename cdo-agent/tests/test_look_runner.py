"""Direct asks in the review channel: `can you take a look on this - MES-1234`. They also run while stopped."""
from dataclasses import replace
from datetime import timedelta

from cdo_agent import runner
from cdo_agent.runner import run_once
from cdo_agent.state import StateStore, TicketState
from tests.test_runner import NOW, FakeClaude, FakeJira, FakeSlack
from tests.test_tasks_runner import (CanaryRun, TaskClaude, TaskSlack, _cfg, _ctx, _post_task, _reply,
                                     _seed_task_channel)

LINK = "https://chat.example.com/archives/C0REVIEW/p1001000000"


class PermSlack(TaskSlack):
    def permalink(self, channel, ts):
        return f"https://chat.example.com/archives/{channel}/p{ts.replace('.', '')}"


def _setup(cfg, tmp_path, text="can you take a look on this - MES-1234", paused=False):
    store, slack = StateStore(cfg.state_dir), PermSlack()
    _seed_task_channel(store)
    if paused:
        meta = store.read_meta(); meta["paused"] = True; store.write_meta(meta)
    _post_task(slack, text)
    return store, slack, replace(_cfg(cfg, tmp_path), checkins=("plan",))


def _mes_ctx(c, store, slack, claude, jira=None, now=NOW):
    ctx = _ctx(c, store, slack, claude, now=now)
    if jira is not None:
        ctx.jira = jira
    return ctx


def test_a_look_ask_with_a_key_starts_that_ticket_in_the_ask_thread(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    run_once(_ctx(c, store, slack, FakeClaude()))
    st = store.load("MES-1234")
    assert st.source == "ask" and st.asked is True
    assert st.ask_link == "https://chat.example.com/archives/C0REVIEW/p10010"
    assert st.source_link == ""                      # never fed to the investigation prompts as a source
    assert st.gate1["channel"] == "C0REVIEW" and st.gate1["ts"] == "1001.0"
    first = [p for p in slack.posts if p[2] == "1001.0"][0]
    assert first[1].endswith("On it: *MES-1234* (asked directly). I'll post my plan here.")


def test_ticket_from_an_ask_has_its_plan_draft_and_approve_all_in_the_ask_thread(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    claude, jira = FakeClaude(), FakeJira()
    for i in range(3):
        run_once(_mes_ctx(c, store, slack, claude, jira, now=NOW + timedelta(minutes=30 * i)))
    assert store.load("MES-1234").step == "plan_pending"
    assert all(p[2] == "1001.0" for p in slack.posts)          # nothing posted outside the ask thread
    assert any("Plan check-in" in p[1] for p in slack.posts)
    _reply(slack, "ok")
    run_once(_mes_ctx(c, store, slack, claude, jira, now=NOW + timedelta(hours=2)))
    st = store.load("MES-1234")
    assert st.step == "gate1_pending" and st.gate1["ts"] == "1001.0"
    assert any("Draft Jira comment" in p[1] for p in slack.posts)
    _reply(slack, "approve")
    run_once(_mes_ctx(c, store, slack, claude, jira, now=NOW + timedelta(hours=3)))
    assert store.load("MES-1234").step == "gate1_done"
    assert len(jira.comments) == 1 and jira.transitions and jira.assigned          # MES: as before


def test_a_look_ask_for_a_ticket_already_tracked_replies_with_its_step(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    store.save(TicketState("MES-1234", step="gate1_pending", source="manual", ticket_type="bug"))
    claude = FakeClaude()
    run_once(_ctx(c, store, slack, claude))
    assert store.load("MES-1234").source == "manual"
    reply = [p for p in slack.posts if p[2] == "1001.0"][0][1]
    assert "already" in reply and "MES-1234" in reply and "gate1_pending" in reply


def test_a_look_ask_with_several_keys_takes_the_first_and_mentions_the_rest(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path, "take a look: <https://x.atlassian.net/browse/AW-12|AW-12> and MES-5, MES-6")
    run_once(_ctx(c, store, slack, FakeClaude()))
    assert store.keys() == ["AW-12"]
    reply = [p for p in slack.posts if p[2] == "1001.0"][0][1]
    assert "On it: *AW-12*" in reply and "MES-5" in reply and "MES-6" in reply


def test_a_look_ask_without_a_key_is_a_task(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path, f"take a look: <{LINK}>")
    run_once(_ctx(c, store, slack, TaskClaude()))
    st = store.load("T-20261006-1")
    assert st.source == "task" and st.asked is True and st.task["ask"] == f"<{LINK}>"
    assert st.step == "task_plan_review"


def test_a_look_ask_for_a_data_change_is_skipped_with_one_sentence(cfg, tmp_path):
    for text in ("can you take a look on this - delete the messages of customer MES-1234",):
        store, slack, c = _setup(cfg, tmp_path, text)
        claude = FakeClaude()
        run_once(_ctx(c, store, slack, claude))
        assert store.keys() == [] and claude.calls == []
        reply = [p for p in slack.posts if p[2] == "1001.0"]
        assert len(reply) == 1 and "human" in reply[0][1]


def test_look_ask_messages_from_others_or_in_threads_never_count(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    slack.channel_messages = [{"ts": "1001.0", "user": "U2", "text": "take a look MES-1"},
                              {"ts": "1002.0", "user": "U1", "thread_ts": "900.0", "text": "take a look MES-2"},
                              {"ts": "1003.0", "user": "U1", "bot_id": "B", "text": "take a look MES-3"}]
    run_once(_ctx(c, store, slack, FakeClaude()))
    assert store.keys() == [] and slack.posts == []


def test_the_same_ask_message_read_twice_starts_one_ticket(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    ctx = _ctx(c, store, slack, FakeClaude())
    runner._new_ask(ctx, "MES-1234", "C0REVIEW", "1001.0")
    runner._new_ask(ctx, "MES-1234", "C0REVIEW", "1001.0")
    assert len([p for p in slack.posts if p[2] == "1001.0"]) == 1


# --- while stopped ---

def test_an_ask_runs_while_stopped_but_other_tickets_stay_frozen(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path, paused=True)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))
    store.save(TicketState("MES-2", step="watching", source="manual"))
    claude = FakeClaude()
    run_once(_ctx(c, store, slack, claude))
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=30)))
    assert store.read_meta()["paused"] is True
    assert store.load("MES-1234").step == "plan_pending"      # the ask moved
    assert store.load("MES-1").step == "classified" and store.load("MES-2").step == "watching"
    assert all(k == "MES-1234" for k in [c_["cwd"].name for c_ in claude.calls])


def test_a_task_runs_while_stopped(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path, "task: check group messaging", paused=True)
    claude = TaskClaude()
    run_once(_ctx(c, store, slack, claude))
    assert store.load("T-20261006-1").step == "task_plan_review"
    assert not any("after `resume CDO`" in p[1] for p in slack.posts)


def test_an_older_task_state_without_the_asked_flag_still_runs_while_stopped(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path, "status CDO", paused=True)
    st = TicketState("T-20261006-1", step="task_new", source="task", summary="x")
    st.task = {"ask": "test groups"}
    st.gate1 = {"channel": "C0REVIEW", "ts": "999.0", "last_seen_ts": "999.0"}
    store.save(st)
    run_once(_ctx(c, store, slack, TaskClaude()))
    assert store.load("T-20261006-1").step == "task_plan_review"


def test_a_stopped_ask_still_respects_the_budget_cap(cfg, tmp_path):
    from cdo_agent import budget
    store, slack, c = _setup(cfg, tmp_path, paused=True)
    budget.record(store.costs_path, key="x", step="investigate", model="opus", effort="high", cost_usd=19.5, now=NOW)
    claude = FakeClaude()
    run_once(_ctx(c, store, slack, claude))
    assert store.load("MES-1234").step == "new" and claude.calls == []


def test_stop_reply_says_direct_asks_still_run_and_status_marks_them(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path, "stop all")
    run_once(_ctx(c, store, slack, FakeClaude()))
    reply = [p for p in slack.posts if p[2] == "1001.0"][0][1]
    assert "still run" in reply and "take a look" in reply
    store.save(TicketState("MES-1234", step="plan_pending", source="ask", asked=True))
    store.save(TicketState("MES-7", step="plan_pending", source="manual"))
    slack.channel_messages = [{"ts": "1002.0", "user": "U1", "text": "status CDO"}]
    run_once(_ctx(c, store, slack, FakeClaude(), now=NOW + timedelta(minutes=30)))
    text = [p for p in slack.posts if p[2] == "1002.0"][0][1]
    line = {ln.split(":")[0].lstrip("• ").strip(): ln for ln in text.splitlines()[1:]}
    assert "asked" in line["MES-1234"] and "asked" not in line["MES-7"]


# --- other projects: comment only ---

def test_approve_on_a_non_mes_ticket_posts_the_comment_only(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path, "can you take a look on this - AW-1234")
    claude, jira = FakeClaude(), FakeJira()
    jira.issues["AW-1234"] = {"key": "AW-1234", "fields": {"summary": "s", "assignee": {"accountId": "other"},
                                                             "status": {"name": "To Do"}, "issuetype": {"name": "Bug"}}}
    for i in range(3):
        run_once(_mes_ctx(c, store, slack, claude, jira, now=NOW + timedelta(minutes=30 * i)))
    _reply(slack, "ok")
    run_once(_mes_ctx(c, store, slack, claude, jira, now=NOW + timedelta(hours=2)))
    _reply(slack, "approve")
    run_once(_mes_ctx(c, store, slack, claude, jira, now=NOW + timedelta(hours=3)))
    assert store.load("AW-1234").step == "gate1_done_comment_only"
    assert len(jira.comments) == 1 and jira.transitions == [] and jira.assigned == []
    last = slack.posts[-1][1]
    assert "Posted" in last and "comment only" in last and "AW-1234" in last


# --- review fixes: done tickets, key-shaped words, tracked tickets, approval, terminal step, prompt link ---

class MissingJira(FakeJira):
    def get_issue(self, key):
        raise RuntimeError("HTTP 404")


def _issue(status="To Do", project_key="MES-1234"):
    return {"key": project_key, "fields": {"summary": "s", "assignee": None, "status": {"name": status},
                                           "issuetype": {"name": "Bug"}}}


def _drive_to_approve(c, store, slack, claude, jira, key):
    for i in range(3):
        run_once(_mes_ctx(c, store, slack, claude, jira, now=NOW + timedelta(minutes=30 * i)))
    _reply(slack, "ok")
    run_once(_mes_ctx(c, store, slack, claude, jira, now=NOW + timedelta(hours=2)))
    _reply(slack, "approve")
    run_once(_mes_ctx(c, store, slack, claude, jira, now=NOW + timedelta(hours=3)))


def test_approving_a_look_ask_for_a_done_ticket_posts_the_comment_only(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    jira = FakeJira()
    jira.issues["MES-1234"] = _issue("Done")
    claude = FakeClaude()
    _drive_to_approve(c, store, slack, claude, jira, "MES-1234")
    st = store.load("MES-1234")
    assert st.comment_only is True and st.step == "gate1_done_comment_only"
    assert len(jira.comments) == 1 and jira.transitions == [] and jira.assigned == []
    assert any("Done" in p[1] and "comment" in p[1] for p in slack.posts if p[2] == "1001.0")


def test_a_key_shaped_word_that_is_not_a_ticket_becomes_a_task_and_says_so(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path, "can you take a look on this - GPT-4 answers look wrong")
    ctx = _ctx(c, store, slack, TaskClaude())
    ctx.jira = MissingJira()
    run_once(ctx)
    assert store.keys() == ["T-20261006-1"] and "GPT-4" not in store.keys()
    st = store.load("T-20261006-1")
    assert st.source == "task" and "GPT-4 answers look wrong" in st.task["ask"]
    texts = [p[1] for p in slack.posts if p[2] == "1001.0"]
    assert any("GPT-4" in t and "no Jira ticket" in t for t in texts)


def test_an_ask_for_a_tracked_ticket_before_the_gate_now_runs_even_while_stopped(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path, paused=True)
    store.save(TicketState("MES-1234", step="classified", source="jira", ticket_type="bug"))
    claude = FakeClaude()
    run_once(_ctx(c, store, slack, claude))
    st = store.load("MES-1234")
    assert st.asked is True and st.source == "jira"
    reply = [p for p in slack.posts if p[2] == "1001.0"][0][1]
    assert "even while stopped" in reply
    assert st.step == "plan_pending"                        # and it moved in the same stopped run


def test_an_ask_for_a_finished_ticket_says_how_to_restart_it(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    store.save(TicketState("MES-1234", step="gate1_done", source="jira", ticket_type="bug"))
    run_once(_ctx(c, store, slack, FakeClaude()))
    reply = [p for p in slack.posts if p[2] == "1001.0"][0][1]
    assert "gate1_done" in reply and "state/MES-1234" in reply
    assert store.load("MES-1234").asked is False


def test_an_ask_for_a_skipped_data_change_ticket_stays_skipped(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    store.save(TicketState("MES-1234", step="skipped_needs_human", source="jira", ticket_type="data_change"))
    run_once(_ctx(c, store, slack, FakeClaude()))
    reply = [p for p in slack.posts if p[2] == "1001.0"][0][1]
    assert "human" in reply and "state/MES-1234" not in reply
    assert store.load("MES-1234").step == "skipped_needs_human" and store.load("MES-1234").asked is False


def test_asked_and_comment_only_tickets_never_post_on_their_own(cfg, tmp_path):
    from dataclasses import replace as rep
    store, slack, c = _setup(cfg, tmp_path)
    c = rep(c, attention={**c.attention, "jira_comment": "just_tell_me"})
    jira, claude = FakeJira(), FakeClaude(confidence="high", unverified=0)
    for i in range(3):
        run_once(_mes_ctx(c, store, slack, claude, jira, now=NOW + timedelta(minutes=30 * i)))
    _reply(slack, "ok")
    run_once(_mes_ctx(c, store, slack, claude, jira, now=NOW + timedelta(hours=2)))
    assert store.load("MES-1234").step == "gate1_pending" and jira.comments == []


def test_a_comment_only_ticket_is_closed_in_status_and_not_watched(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path, "status CDO")
    st = TicketState("AW-9", step="gate1_done_comment_only", source="ask", asked=True, needs_code_fix=True)
    st.gate1 = {"channel": "C0REVIEW", "ts": "900.0", "last_seen_ts": "900.0"}
    store.save(st)
    run_once(_ctx(c, store, slack, FakeClaude()))
    text = [p for p in slack.posts if p[2] == "1001.0"][0][1]
    assert "AW-9" not in text
    run_once(_ctx(c, store, slack, FakeClaude(), now=NOW + timedelta(hours=1)))
    assert store.load("AW-9").step == "gate1_done_comment_only" and not store.load("AW-9").watch
