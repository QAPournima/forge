"""Threads that wait for the person's reply: idle and acknowledged ones stop being polled; `wake <KEY>` brings them back."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from cdo_agent.gate1 import AGENT_MARK, HINT
from cdo_agent.runner import run_once
from cdo_agent.state import StateStore, TicketState
from tests.test_runner import FakeClaude, FakeJira, FakeSlack, _control_ctx, _ctx, _seed, _seed_control

TUE_0900 = datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc)   # a Tuesday; the schedule is Mon-Fri 08-19


def ts(dt):
    return f"{dt.timestamp():.6f}"


class CountSlack(FakeSlack):
    def __init__(self):
        super().__init__()
        self.reads = 0

    def replies(self, channel, thread_ts):
        self.reads += 1
        return super().replies(channel, thread_ts)


def icfg(cfg, **over):
    return replace(cfg, **{"idle_hours": 3, "ack_watch_hours": 3, **over})


def pending(store, last_seen, step="gate1_pending", **g):
    st = TicketState("MES-1", step=step, ticket_type="bug", summary="s", reason="bug: wrong id")
    st.gate1 = {"channel": "D1", "ts": ts(last_seen - timedelta(minutes=1)), "last_seen_ts": ts(last_seen), **g}
    store.save(st)
    (store.dir("MES-1") / "draft_comment.md").write_text("# Bug finding details\nThe id is wrong.")
    return st


def reply(slack, dt, text, user="U1"):
    slack.thread_replies = slack.thread_replies + [{"ts": ts(dt), "user": user, "text": text}]


def run(cfg, store, slack, now, jira=None, claude=None):
    run_once(_ctx(cfg, store, jira, slack, claude, now=now))


def setup(cfg, last_seen, step="gate1_pending", **g):
    store = StateStore(cfg.state_dir)
    _seed(store, now=TUE_0900)
    pending(store, last_seen, step, **g)
    return store, CountSlack(), FakeJira()


# --- idle threads ---

def test_a_thread_quiet_for_less_than_the_limit_is_polled_as_before(cfg):
    c = icfg(cfg)
    store, slack, jira = setup(c, TUE_0900)
    run(c, store, slack, TUE_0900 + timedelta(hours=2, minutes=59), jira)
    assert store.load("MES-1").step == "gate1_pending" and slack.reads == 1 and slack.posts == []


def test_a_thread_quiet_for_the_limit_goes_dormant_after_one_final_read(cfg):
    c = icfg(cfg)
    store, slack, jira = setup(c, TUE_0900)
    run(c, store, slack, TUE_0900 + timedelta(hours=3), jira)
    st = store.load("MES-1")
    assert st.step == "dormant" and st.gate1["dormant_from"] == "gate1_pending" and st.gate1["dormant_kind"] == "idle"
    assert st.gate1["last_seen_ts"] == ts(TUE_0900)                      # untouched
    assert "idle" in st.reason and st.history[-1]["event"].startswith("dormant")
    assert slack.reads == 1 and len(slack.posts) == 1
    channel, text, thread = slack.posts[0]
    assert thread == st.gate1["ts"] and text.startswith(AGENT_MARK)
    assert "No update from you here for the last 3 working hours" in text and "marking this one as done" in text and "`wake MES-1`" in text
    run(c, store, slack, TUE_0900 + timedelta(hours=4), jira)               # never polled again
    assert slack.reads == 1 and len(slack.posts) == 1 and jira.comments == []


def test_overnight_only_working_hours_count(cfg):
    c = icfg(cfg)
    posted = datetime(2026, 10, 6, 17, 30, tzinfo=timezone.utc)           # 1.5h by 19:00
    store, slack, jira = setup(c, posted)
    run(c, store, slack, datetime(2026, 10, 7, 9, 29, tzinfo=timezone.utc), jira)
    assert store.load("MES-1").step == "gate1_pending"
    run(c, store, slack, datetime(2026, 10, 7, 9, 30, tzinfo=timezone.utc), jira)
    assert store.load("MES-1").step == "dormant"


def test_a_draft_from_yesterday_is_idle_now_and_a_weekend_does_not_count(cfg):
    c = icfg(cfg)
    store, slack, jira = setup(c, datetime(2026, 10, 5, 11, 30, tzinfo=timezone.utc))
    run(c, store, slack, TUE_0900, jira)
    assert store.load("MES-1").step == "dormant"
    store, slack, jira = setup(c, datetime(2026, 10, 9, 18, 0, tzinfo=timezone.utc))      # Friday 18:00
    run(c, store, slack, datetime(2026, 10, 12, 8, 30, tzinfo=timezone.utc), jira)         # Monday 08:30: 1.5h
    assert store.load("MES-1").step == "gate1_pending"


def test_a_reply_that_arrives_at_the_limit_is_handled_normally(cfg):
    c = icfg(cfg)
    store, slack, jira = setup(c, TUE_0900)
    now = TUE_0900 + timedelta(hours=3)
    reply(slack, now - timedelta(minutes=1), "approve")
    run(c, store, slack, now, jira)
    assert store.load("MES-1").step == "gate1_done" and len(jira.comments) == 1


def test_an_unclear_reply_at_the_limit_gets_the_hint_and_restarts_the_clock(cfg):
    c = icfg(cfg)
    store, slack, jira = setup(c, TUE_0900)
    now = TUE_0900 + timedelta(hours=3)
    reply(slack, now - timedelta(minutes=1), "why is this a bug?")
    run(c, store, slack, now, jira)
    st = store.load("MES-1")
    assert st.step == "gate1_pending" and [p[1] for p in slack.posts] == [AGENT_MARK + HINT]
    run(c, store, slack, now + timedelta(hours=1), jira)
    assert store.load("MES-1").step == "gate1_pending" and len(slack.posts) == 1


def test_plan_pending_and_tasks_go_dormant_too_but_not_other_steps(cfg):
    c = icfg(cfg)
    store, slack, jira = setup(c, TUE_0900, step="plan_pending")
    run(c, store, slack, TUE_0900 + timedelta(hours=3), jira)
    assert store.load("MES-1").step == "dormant" and store.load("MES-1").gate1["dormant_from"] == "plan_pending"
    store, slack, jira = setup(c, TUE_0900, step="needs_you")
    run(c, store, slack, TUE_0900 + timedelta(hours=9), jira)
    assert store.load("MES-1").step == "needs_you" and slack.reads == 0
    store = StateStore(c.state_dir)
    _seed(store, now=TUE_0900)
    task = TicketState("T-20261006-1", step="task_drafted", source="task", summary="check groups")
    task.task = {"ask": "check groups", "drafted_at": TUE_0900.isoformat()}
    task.gate1 = {"channel": "C0", "ts": ts(TUE_0900 - timedelta(minutes=1)), "last_seen_ts": ts(TUE_0900)}
    store.save(task)
    slack = CountSlack()
    run(c, store, slack, TUE_0900 + timedelta(hours=3))
    st = store.load("T-20261006-1")
    assert st.step == "dormant" and st.gate1["dormant_from"] == "task_drafted"
    assert "Nothing was posted to Jira" not in slack.posts[0][1] and "this task" in slack.posts[0][1] and "wake T-20261006-1" in slack.posts[0][1]


# --- acknowledgements ---

def test_looks_good_is_noted_once_and_never_posts_or_hints(cfg):
    c = icfg(cfg)
    store, slack, jira = setup(c, TUE_0900)
    at = TUE_0900 + timedelta(minutes=30)
    reply(slack, at, "looks good, thanks 👍")
    run(c, store, slack, TUE_0900 + timedelta(hours=1), jira)
    st = store.load("MES-1")
    assert st.step == "gate1_pending" and st.gate1["ack_ts"] == ts(at) and jira.comments == []
    assert len(slack.posts) == 1 and slack.posts[0][2] == st.gate1["ts"]
    note = slack.posts[0][1]
    assert "Noted — I didn't post anything to Jira" in note and "3 working hours" in note
    assert "`approve`, `change:` or a question" in note
    run(c, store, slack, TUE_0900 + timedelta(hours=1, minutes=30), jira)      # same ack: no second note, no hint
    assert len(slack.posts) == 1 and jira.comments == []
    assert sum("acknowledged" in h["event"] for h in st.history) == 1


def test_ok_on_a_draft_is_an_acknowledgement_not_an_approve(cfg):
    c = icfg(cfg)
    store, slack, jira = setup(c, TUE_0900)
    reply(slack, TUE_0900 + timedelta(minutes=5), "ok")
    run(c, store, slack, TUE_0900 + timedelta(minutes=30), jira)
    assert store.load("MES-1").step == "gate1_pending" and jira.comments == [] and jira.transitions == []
    assert "Noted" in slack.posts[0][1] and len(slack.posts) == 1
    reply(slack, TUE_0900 + timedelta(minutes=40), "approve")
    run(c, store, slack, TUE_0900 + timedelta(hours=1), jira)
    assert store.load("MES-1").step == "gate1_done" and len(jira.comments) == 1


def test_ok_on_a_plan_still_goes_ahead(cfg):
    c = icfg(cfg)
    store, slack, jira = setup(c, TUE_0900, step="plan_pending")
    reply(slack, TUE_0900 + timedelta(minutes=5), "ok")
    claude = FakeClaude()
    run(c, store, slack, TUE_0900 + timedelta(minutes=30), jira, claude)
    assert store.load("MES-1").plan_ok is True and store.load("MES-1").step != "plan_pending"
    assert any("going ahead" in p[1] for p in slack.posts) and not any("Noted" in p[1] for p in slack.posts)


def test_my_thumbs_up_reaction_is_an_acknowledgement_and_other_peoples_is_not(cfg):
    c = icfg(cfg)
    store, slack, jira = setup(c, TUE_0900)
    draft = {"ts": ts(TUE_0900), "user": "BOT", "bot_id": "B1", "text": AGENT_MARK + "draft",
             "reactions": [{"name": "+1", "users": ["U2", "U3"], "count": 2}]}
    slack.thread_replies = [draft]
    run(c, store, slack, TUE_0900 + timedelta(hours=1), jira)
    assert "ack_ts" not in store.load("MES-1").gate1 and slack.posts == []
    draft["reactions"].append({"name": "white_check_mark", "users": ["U1"], "count": 1})
    run(c, store, slack, TUE_0900 + timedelta(hours=1, minutes=30), jira)
    st = store.load("MES-1")
    assert st.gate1["ack_ts"] == ts(TUE_0900) and len(slack.posts) == 1 and "Noted" in slack.posts[0][1]
    assert jira.comments == [] and st.step == "gate1_pending"
    run(c, store, slack, TUE_0900 + timedelta(hours=2), jira)                   # not repeated
    assert len(slack.posts) == 1


def test_an_acknowledgement_on_an_old_draft_still_gets_the_full_watch_time(cfg):
    c = icfg(cfg)
    store, slack, jira = setup(c, TUE_0900)
    draft = {"ts": ts(TUE_0900), "user": "BOT", "bot_id": "B1", "text": AGENT_MARK + "draft",
             "reactions": [{"name": "+1", "users": ["U1"]}]}
    slack.thread_replies = [draft]
    noticed = TUE_0900 + timedelta(hours=2)
    run(c, store, slack, noticed, jira)                                          # noticed 2h after the draft
    run(c, store, slack, noticed + timedelta(hours=2, minutes=59), jira)
    assert store.load("MES-1").step == "gate1_pending"
    run(c, store, slack, noticed + timedelta(hours=3), jira)
    assert store.load("MES-1").step == "dormant"


def test_a_later_reply_after_an_ack_is_handled_normally_and_clears_the_ack(cfg):
    c = icfg(cfg)
    store, slack, jira = setup(c, TUE_0900)
    reply(slack, TUE_0900 + timedelta(minutes=10), "thanks")
    run(c, store, slack, TUE_0900 + timedelta(minutes=30), jira)
    assert "ack_ts" in store.load("MES-1").gate1
    reply(slack, TUE_0900 + timedelta(minutes=40), "actually, is the id really wrong?")
    run(c, store, slack, TUE_0900 + timedelta(hours=1), jira)
    st = store.load("MES-1")
    assert "ack_ts" not in st.gate1 and slack.posts[-1][1] == AGENT_MARK + HINT
    reply(slack, TUE_0900 + timedelta(minutes=50), "change: mention the id")
    reply(slack, TUE_0900 + timedelta(hours=1, minutes=10), "approve")
    run(c, store, slack, TUE_0900 + timedelta(hours=1, minutes=30), jira)
    assert store.load("MES-1").step == "gate1_done"


def test_an_ack_then_a_question_is_a_question_not_an_ack(cfg):
    c = icfg(cfg)
    store, slack, jira = setup(c, TUE_0900)
    reply(slack, TUE_0900 + timedelta(minutes=10), "thanks")
    reply(slack, TUE_0900 + timedelta(minutes=11), "but why?")
    run(c, store, slack, TUE_0900 + timedelta(minutes=30), jira)
    assert "ack_ts" not in store.load("MES-1").gate1 and slack.posts[-1][1] == AGENT_MARK + HINT and len(slack.posts) == 1


def test_ack_watch_runs_out_and_the_thread_goes_dormant(cfg):
    c = icfg(cfg, ack_watch_hours=1)
    store, slack, jira = setup(c, TUE_0900)
    reply(slack, TUE_0900 + timedelta(minutes=10), "lgtm")
    run(c, store, slack, TUE_0900 + timedelta(minutes=20), jira)
    run(c, store, slack, TUE_0900 + timedelta(hours=1, minutes=19), jira)
    assert store.load("MES-1").step == "gate1_pending"
    run(c, store, slack, TUE_0900 + timedelta(hours=1, minutes=20), jira)       # 1h since the ack was noticed (09:20)
    st = store.load("MES-1")
    assert st.step == "dormant" and st.gate1["dormant_kind"] == "ack" and "closing this one as done" in slack.posts[-1][1]
    assert "Nothing was posted to Jira" in slack.posts[-1][1] and jira.comments == []


# --- wake ---

def test_wake_restores_the_step_and_a_late_approve_posts_exactly_once(cfg):
    c = icfg(cfg)
    store = StateStore(c.state_dir)
    _seed_control(store)
    pending(store, TUE_0900)
    st = store.load("MES-1")
    st.step, st.gate1["dormant_from"], st.gate1["dormant_kind"] = "dormant", "gate1_pending", "idle"
    st.gate1["reason_before"] = "bug: wrong id"
    store.save(st)
    slack, jira = FakeSlack(), FakeJira()
    later = TUE_0900 + timedelta(hours=6)
    reply(slack, later - timedelta(minutes=5), "approve")                      # said while it was asleep: not read yet
    run_once(_control_ctx(c, store, slack, now=later - timedelta(minutes=10)))
    assert store.load("MES-1").step == "dormant" and jira.comments == []
    slack.channel_messages = [{"ts": ts(later - timedelta(minutes=1)), "user": "U1", "text": "wake mes-1"}]
    ctx = _control_ctx(c, store, slack, now=later)
    ctx.jira = jira
    run_once(ctx)
    assert store.load("MES-1").step == "gate1_done" and len(jira.comments) == 1        # same run
    posts = [p[1] for p in slack.posts]
    assert any("Picked this up again — reply here with `approve`" in t for t in posts)
    ctx2 = _control_ctx(c, store, slack, now=later + timedelta(hours=1))
    ctx2.jira = jira
    run_once(ctx2)
    assert len(jira.comments) == 1
    assert store.load("MES-1").gate1.get("woke_ts") == ts(later - timedelta(minutes=1))


def test_wake_puts_the_old_reason_back_and_restarts_the_quiet_clock(cfg):
    c = icfg(cfg)
    store = StateStore(c.state_dir)
    _seed_control(store)
    pending(store, TUE_0900)
    run(c, store, FakeSlack(), TUE_0900 + timedelta(hours=3))
    st = store.load("MES-1")
    assert st.step == "dormant" and st.reason.startswith("dormant")
    slack = CountSlack()
    now = TUE_0900 + timedelta(hours=5)
    slack.channel_messages = [{"ts": ts(now), "user": "U1", "text": "wake MES-1"}]
    run_once(_control_ctx(c, store, slack, now=now))
    st = store.load("MES-1")
    assert st.step == "gate1_pending" and st.reason == "bug: wrong id" and "dormant_from" not in st.gate1
    run_once(_control_ctx(c, store, slack, now=now + timedelta(hours=2, minutes=59)))
    assert store.load("MES-1").step == "gate1_pending"                            # woke_ts restarted the clock
    run_once(_control_ctx(c, store, slack, now=now + timedelta(hours=3)))
    assert store.load("MES-1").step == "dormant"


def test_wake_works_while_stopped_but_the_ticket_stays_frozen(cfg):
    c = icfg(cfg)
    store = StateStore(c.state_dir)
    _seed_control(store)
    meta = store.read_meta(); meta["paused"] = True; store.write_meta(meta)
    pending(store, TUE_0900)
    st = store.load("MES-1")
    st.step, st.gate1["dormant_from"] = "dormant", "gate1_pending"
    store.save(st)
    slack = FakeSlack()
    slack.channel_messages = [{"ts": ts(TUE_0900), "user": "U1", "text": "wake MES-1"}]
    reply(slack, TUE_0900 + timedelta(minutes=1), "approve")
    ctx = _control_ctx(c, store, slack, now=TUE_0900 + timedelta(minutes=5))
    run_once(ctx)
    assert store.load("MES-1").step == "gate1_pending" and ctx.jira.comments == []
    assert any("resume all" in p[1] for p in slack.posts)


def test_wake_on_a_ticket_that_is_not_asleep_or_unknown_says_so_in_one_line(cfg):
    c = icfg(cfg)
    store = StateStore(c.state_dir)
    _seed_control(store)
    pending(store, TUE_0900)
    slack = FakeSlack()
    slack.channel_messages = [{"ts": "1001.5", "user": "U1", "text": "wake MES-1"},
                              {"ts": "1002.5", "user": "U1", "text": "wake MES-77"}]
    run_once(_control_ctx(c, store, slack, now=TUE_0900))
    replies = {p[2]: p[1] for p in slack.posts if p[2] in ("1001.5", "1002.5")}
    assert "isn't asleep" in replies["1001.5"] and "gate1_pending" in replies["1001.5"]
    assert "don't have *MES-77*" in replies["1002.5"]
    assert store.load("MES-1").step == "gate1_pending"


def test_a_look_ask_for_a_dormant_ticket_wakes_it(cfg):
    c = icfg(cfg)
    store = StateStore(c.state_dir)
    _seed_control(store)
    pending(store, TUE_0900)
    st = store.load("MES-1")
    st.step, st.gate1["dormant_from"] = "dormant", "gate1_pending"
    store.save(st)
    slack = FakeSlack()
    slack.channel_messages = [{"ts": "1001.5", "user": "U1", "text": "can you take a look on this - MES-1"}]
    run_once(_control_ctx(c, store, slack, now=TUE_0900))
    assert store.load("MES-1").step == "gate1_pending" and store.load("MES-1").gate1["woke_ts"] == "1001.5"
    assert any("was asleep" in p[1] and p[2] == "1001.5" for p in slack.posts)
    assert not any("already on my list" in p[1] for p in slack.posts)


def test_status_lists_dormant_tickets_with_since_and_why(cfg):
    c = icfg(cfg)
    store = StateStore(c.state_dir)
    _seed_control(store)
    for key, kind in (("MES-1", "idle"), ("MES-2", "ack")):
        st = TicketState(key, step="dormant", ticket_type="bug")
        st.gate1 = {"channel": "D1", "ts": "1.0", "last_seen_ts": "1.0", "dormant_from": "gate1_pending",
                    "dormant_kind": kind, "dormant_at": TUE_0900.isoformat()}
        store.save(st)
    store.save(TicketState("MES-3", step="classified", ticket_type="bug"))
    slack = FakeSlack()
    slack.channel_messages = [{"ts": "1001.5", "user": "U1", "text": "status CDO"}]
    run_once(_control_ctx(c, store, slack, now=TUE_0900))
    text = [p[1] for p in slack.posts if p[2] == "1001.5"][0]
    assert "• MES-3: " in text and "MES-1: dormant" not in text
    assert "• MES-1 — since Tue 06 Oct 09:00 (idle)" in text and "• MES-2 — since Tue 06 Oct 09:00 (acknowledged)" in text
    assert "`wake <KEY>`" in text


# --- an old acknowledgement never fires twice ---

def _asleep_after_ack(c, store, slack, how):
    """A thread acknowledged (by text or by reaction), then dormant, then woken by `wake MES-1`."""
    agent = {"ts": ts(TUE_0900), "user": "BOT", "bot_id": "B1", "text": AGENT_MARK + "draft"}
    if how == "text":
        slack.thread_replies = [agent]
        reply(slack, TUE_0900 + timedelta(minutes=10), "thanks")
    else:
        slack.thread_replies = [{**agent, "reactions": [{"name": "+1", "users": ["U1"]}]}]
    run(c, store, slack, TUE_0900 + timedelta(minutes=20))
    assert "Noted" in slack.posts[-1][1]
    run(c, store, slack, TUE_0900 + timedelta(hours=4))
    assert store.load("MES-1").step == "dormant"


def _wake_at(c, store, slack, now):
    slack.channel_messages = [{"ts": ts(now), "user": "U1", "text": "wake MES-1"}]
    run_once(_control_ctx(c, store, slack, now=now))


def test_waking_an_acknowledged_thread_does_not_note_the_old_ack_again(cfg):
    for how in ("text", "reaction"):
        c = icfg(cfg)
        store, slack, _ = setup(c, TUE_0900)
        meta = store.read_meta(); meta["control_read_ts"] = "1000.0"; store.write_meta(meta)
        _asleep_after_ack(c, store, slack, how)
        before = len(slack.posts)
        _wake_at(c, store, slack, TUE_0900 + timedelta(hours=5))
        woke = [p[1] for p in slack.posts[before:] if p[2] is not None and "Picked this up again" in p[1]]
        assert len(woke) == 1, how
        assert not any("Noted" in p[1] for p in slack.posts[before:]), how
        assert store.load("MES-1").step == "gate1_pending" and "ack_ts" not in store.load("MES-1").gate1


def test_a_thumbs_up_then_a_question_is_not_noted_a_second_time(cfg):
    c = icfg(cfg)
    store, slack, jira = setup(c, TUE_0900)
    draft = {"ts": ts(TUE_0900), "user": "BOT", "bot_id": "B1", "text": AGENT_MARK + "draft",
             "reactions": [{"name": "+1", "users": ["U1"]}]}
    slack.thread_replies = [draft]
    run(c, store, slack, TUE_0900 + timedelta(minutes=20), jira)
    assert sum("Noted" in p[1] for p in slack.posts) == 1
    reply(slack, TUE_0900 + timedelta(minutes=30), "wait, why is the id wrong?")
    run(c, store, slack, TUE_0900 + timedelta(minutes=40), jira)
    assert slack.posts[-1][1] == AGENT_MARK + HINT and "ack_ts" not in store.load("MES-1").gate1
    run(c, store, slack, TUE_0900 + timedelta(minutes=50), jira)
    run(c, store, slack, TUE_0900 + timedelta(hours=1), jira)
    assert sum("Noted" in p[1] for p in slack.posts) == 1
