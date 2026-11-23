"""`look` reply in the thread of an "Untracked request" note starts the same investigation as a look ask."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from cdo_agent import notes, runner
from cdo_agent.gate1 import AGENT_MARK
from cdo_agent.runner import run_once
from cdo_agent.state import StateStore, TicketState
from tests.test_runner import NOW, FakeClaude
from tests.test_tasks_runner import TaskClaude, TaskSlack, _cfg, _ctx, _reply, _seed_task_channel

LINE = "Reply `look` in this thread and I'll investigate it (comment only, after your approve)."
MON_0800 = datetime(2026, 10, 5, 8, 0, tzinfo=timezone.utc).timestamp()


def _t(n):
    return f"{NOW.timestamp() + n:.6f}"


def _slack(*messages):
    slack = TaskSlack()
    slack.team_channel_readable = True
    slack.clock = int(NOW.timestamp()) - 300  # posts get real-looking timestamps, so notes do not look ancient
    ts = NOW.timestamp() - 600
    slack.channel_messages = [{"ts": f"{ts + i:.6f}", "user": "U9", "text": f"<@U1> {t}"}
                              for i, t in enumerate(messages)]
    return slack


def _run(cfg, tmp_path, slack, now=NOW, claude=None, **over):
    store = StateStore(cfg.state_dir)
    if not store.read_meta():
        _seed_task_channel(store)
        meta = store.read_meta()
        meta["last_slack_read_at"] = (NOW - timedelta(hours=3)).isoformat()
        store.write_meta(meta)
    c = replace(_cfg(cfg, tmp_path), idle_hours=3.0, **over)
    run_once(_ctx(c, store, slack, claude or TaskClaude(), now=now))
    return store


def _note(store):
    return notes.load(store)[0]


def test_note_is_posted_with_the_look_line_and_stored(cfg, tmp_path):
    slack = _slack("ABC-123 sms stuck")
    store = _run(cfg, tmp_path, slack)
    text = [p[1] for p in slack.posts if "Untracked request" in p[1]][0]
    assert text.endswith(LINE)
    n = _note(store)
    assert n["channel"] == "D1" and n["jira_key"] == "ABC-123" and "sms stuck" in n["summary"]
    assert n["ts"] == n["posted_ts"] and n["link"] == ""


def test_data_change_note_is_not_offered_and_not_stored(cfg, tmp_path):
    slack = _slack("please delete the messages for line 9")
    store = _run(cfg, tmp_path, slack)
    text = [p[1] for p in slack.posts if "Untracked request" in p[1]][0]
    assert "(data change: human only)" in text and "look" not in text.split("\n")[-1] and "human only" in text
    assert notes.load(store) == []


def test_look_reply_with_an_other_team_key_starts_a_comment_only_ask_once(cfg, tmp_path):
    slack = _slack("ABC-123 sms stuck")
    store = _run(cfg, tmp_path, slack)
    note = _note(store)
    slack.thread_replies = [{"ts": _t(1), "user": "U1", "text": "Look!"}]
    _run(cfg, tmp_path, slack, now=NOW + timedelta(minutes=30))
    st = store.load("ABC-123")
    assert st.source == "ask" and st.asked and st.gate1["channel"] == note["channel"] and st.gate1["ts"] == note["ts"]
    assert runner._comment_only(_ctx(cfg, store, slack, FakeClaude()), st)
    assert notes.load(store) == []
    on_it = [p for p in slack.posts if "On it: *ABC-123*" in p[1]]
    assert len(on_it) == 1 and on_it[0][2] == note["ts"]
    _run(cfg, tmp_path, slack, now=NOW + timedelta(hours=1))             # nothing starts twice
    assert len([p for p in slack.posts if "On it:" in p[1]]) == 1


def test_look_reply_without_a_key_starts_a_task_with_the_source_link(cfg, tmp_path):
    slack = _slack("sms stuck pending")
    slack.permalink = lambda c, t: f"https://chat.example.com/archives/{c}/p{t.replace('.', '')}"
    store = _run(cfg, tmp_path, slack)
    slack.thread_replies = [{"ts": _t(1), "user": "U1", "text": "look"}]
    _run(cfg, tmp_path, slack, now=NOW + timedelta(minutes=30))
    task = [k for k in store.keys() if k.startswith("T-")][0]
    st = store.load(task)
    assert st.asked and "sms stuck pending" in st.task["ask"] and "https://chat.example.com/archives/CC23SB3SS/p" in st.source_link
    assert st.gate1["ts"] == _note_ts(slack) and notes.load(store) == []


def _note_ts(slack):
    return [p for p in slack.posts if "Got it" in p[1]][0][2]


def test_other_users_and_agent_replies_are_ignored_and_other_text_gets_one_hint(cfg, tmp_path):
    slack = _slack("ABC-123 sms stuck")
    store = _run(cfg, tmp_path, slack)
    slack.thread_replies = [{"ts": _t(1), "user": "U2", "text": "look"},
                            {"ts": _t(2), "bot_id": "B1", "user": "U1", "text": "look"},
                            {"ts": _t(3), "user": "U1", "text": AGENT_MARK + "look"}]
    _run(cfg, tmp_path, slack, now=NOW + timedelta(minutes=30))
    assert not store.exists("ABC-123") and len(notes.load(store)) == 1
    assert not any(notes.HINT in p[1] for p in slack.posts)
    slack.thread_replies.append({"ts": _t(4), "user": "U1", "text": "hmm, what is this?"})
    _run(cfg, tmp_path, slack, now=NOW + timedelta(minutes=60))
    _run(cfg, tmp_path, slack, now=NOW + timedelta(minutes=90))
    assert len([p for p in slack.posts if notes.HINT in p[1]]) == 1
    slack.thread_replies.append({"ts": _t(5), "user": "U1", "text": "and this?"})
    _run(cfg, tmp_path, slack, now=NOW + timedelta(minutes=120))
    assert len([p for p in slack.posts if notes.HINT in p[1]]) == 2


def test_look_on_an_already_tracked_key_says_so_in_the_note_thread_and_drops_the_note(cfg, tmp_path):
    slack = _slack("ABC-123 sms stuck")
    store = _run(cfg, tmp_path, slack)
    note = _note(store)
    store.save(TicketState("ABC-123", step="gate1_pending", source="ask"))
    slack.thread_replies = [{"ts": _t(1), "user": "U1", "text": "look"}]
    _run(cfg, tmp_path, slack, now=NOW + timedelta(minutes=30))
    assert any("already on my list" in p[1] and p[2] == note["ts"] for p in slack.posts)
    assert notes.load(store) == []


def _old_note(store, posted=MON_0800, **kw):
    notes.add(store, {"channel": "D1", "ts": f"{posted:.6f}", "link": "https://slack/p1", "summary": "s",
                      "jira_key": None, "posted_ts": f"{posted:.6f}", **kw})


def _seeded(cfg, tmp_path, paused=False):
    store = StateStore(cfg.state_dir)
    _seed_task_channel(store)
    meta = store.read_meta()
    meta["paused"] = paused
    store.write_meta(meta)
    return store


def test_note_expires_after_idle_hours_with_one_closing_line(cfg, tmp_path):
    store, slack = _seeded(cfg, tmp_path), TaskSlack()
    _old_note(store)
    _run(cfg, tmp_path, slack)
    closing = [p for p in slack.posts if "closing this note" in p[1]]
    assert len(closing) == 1 and closing[0][2] == f"{MON_0800:.6f}"
    assert "No reply here for the last 3 working hours" in closing[0][1]
    assert "`can you take a look on this - https://slack/p1`" in closing[0][1]
    assert notes.load(store) == []
    _run(cfg, tmp_path, slack, now=NOW + timedelta(minutes=30))
    assert len([p for p in slack.posts if "closing this note" in p[1]]) == 1


def test_failed_closing_post_keeps_the_note_for_the_next_run(cfg, tmp_path):
    store, slack = _seeded(cfg, tmp_path), TaskSlack()
    _old_note(store, jira_key="ABC-1")
    slack.fail_on = ["closing this note"]
    _run(cfg, tmp_path, slack)
    assert len(notes.load(store)) == 1
    _run(cfg, tmp_path, slack, now=NOW + timedelta(minutes=30))
    assert notes.load(store) == [] and "`can you take a look on this - ABC-1`" in slack.posts[-1][1]


def test_a_fresh_note_or_a_recent_owner_reply_keeps_it_open(cfg, tmp_path):
    store, slack = _seeded(cfg, tmp_path), TaskSlack()
    _old_note(store, posted=NOW.timestamp() - 1800)
    _old_note(store, posted=MON_0800)
    slack.thread_replies = [{"ts": f"{NOW.timestamp() - 600:.6f}", "user": "U1", "text": "later"}]
    _run(cfg, tmp_path, slack)
    assert len(notes.load(store)) == 2           # both have an owner reply from 10 minutes ago (fake thread)
    assert not any("closing this note" in p[1] for p in slack.posts)


def test_look_works_while_stopped_and_the_new_ask_advances(cfg, tmp_path):
    store, slack = _seeded(cfg, tmp_path, paused=True), TaskSlack()
    _old_note(store, posted=NOW.timestamp() - 600, jira_key="ABC-9")
    slack.thread_replies = [{"ts": f"{NOW.timestamp() - 300:.6f}", "user": "U1", "text": "look"}]
    _run(cfg, tmp_path, slack)
    assert store.load("ABC-9").asked and notes.load(store) == []
    assert store.read_meta()["paused"] is True


def test_the_file_keeps_the_newest_50_notes(cfg, tmp_path):
    store = StateStore(cfg.state_dir)
    for i in range(55):
        notes.add(store, {"ts": f"{i + 1}.0", "channel": "D1"})
    got = notes.load(store)
    assert len(got) == 50 and got[0]["ts"] == "6.0" and got[-1]["ts"] == "55.0"
