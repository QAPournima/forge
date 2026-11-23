"""A top-level message of the person that is no command gets one hint; `task` / `skip` in its thread answers it."""
from datetime import timedelta

import pytest

from cdo_agent import control
from cdo_agent.runner import HINT_TEXT, run_once
from cdo_agent.state import StateStore
from tests.test_runner import NOW
from tests.test_tasks_runner import TaskClaude, TaskSlack, _cfg, _ctx, _post_task, _reply, _seed_task_channel

TEXT = "Group messaging not looking too healthy, could you do some manual tests?"


def _setup(cfg, tmp_path, text=TEXT, paused=False):
    store, slack = StateStore(cfg.state_dir), TaskSlack()
    _seed_task_channel(store)
    if paused:
        meta = store.read_meta(); meta["paused"] = True; store.write_meta(meta)
    _post_task(slack, text)
    return store, slack, _cfg(cfg, tmp_path)


def _run(c, store, slack, now=NOW):
    run_once(_ctx(c, store, slack, TaskClaude(), now=now))


def _hints(slack):
    return [p for p in slack.posts if HINT_TEXT in p[1]]


def test_an_unrecognised_message_gets_one_hint_in_its_thread(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    _run(c, store, slack)
    hints = _hints(slack)
    assert len(hints) == 1 and hints[0][0] == "C0REVIEW" and hints[0][2] == "1001.0"
    assert store.keys() == []
    assert store.read_meta()["hints"]["1001.0"]["text"] == TEXT


@pytest.mark.parametrize("text", ["task: do a thing", "can you take a look on this - MES-1234", "stop CDO", "resume CDO",
                                  "status CDO", "wake MES-12", "cleanup MES-12", "", "   \n "])
def test_no_hint_for_a_command_or_empty_text(cfg, tmp_path, text):
    store, slack, c = _setup(cfg, tmp_path, text)
    _run(c, store, slack)
    assert _hints(slack) == [] and "1001.0" not in store.read_meta().get("hints", {})


def test_no_hint_for_thread_replies_bots_or_other_users(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    slack.channel_messages = [{"ts": "1001.0", "user": "U2", "text": "hello"},
                              {"ts": "1002.0", "user": "U1", "thread_ts": "900.0", "text": "hello"},
                              {"ts": "1003.0", "user": "U1", "bot_id": "B", "text": "hello"}]
    _run(c, store, slack)
    assert slack.posts == []


def test_a_second_run_does_not_hint_again(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    _run(c, store, slack)
    _run(c, store, slack, NOW + timedelta(minutes=30))
    assert len(_hints(slack)) == 1


def test_a_message_already_hinted_is_not_hinted_again_after_a_crash(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    meta = store.read_meta()
    meta["hints"] = {"1001.0": {"channel": "C0REVIEW", "text": TEXT, "posted": NOW.isoformat()}}
    store.write_meta(meta)
    _run(c, store, slack)
    assert _hints(slack) == []


@pytest.mark.parametrize("answer", ["task", "`task`", "Task.", "look", "  TASK!  "])
def test_task_reply_starts_a_task_from_the_original_message(cfg, tmp_path, answer):
    store, slack, c = _setup(cfg, tmp_path)
    _run(c, store, slack)
    _reply(slack, answer)
    _run(c, store, slack, NOW + timedelta(minutes=30))
    st = store.load("T-20261006-1")
    assert st.source == "task" and st.task["ask"] == TEXT
    assert st.gate1["channel"] == "C0REVIEW" and st.gate1["ts"] == "1001.0"
    assert store.read_meta()["hints"] == {}
    assert any("Got it" in p[1] and p[2] == "1001.0" for p in slack.posts)


def test_task_reply_works_while_stopped(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path, paused=True)
    _run(c, store, slack)
    _reply(slack, "task")
    _run(c, store, slack, NOW + timedelta(minutes=30))
    assert store.keys() == ["T-20261006-1"]


def test_skip_reply_says_ok_and_clears_the_hint(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    _run(c, store, slack)
    _reply(slack, "skip")
    _run(c, store, slack, NOW + timedelta(minutes=30))
    ok = [p for p in slack.posts if "OK, leaving this one." in p[1]]
    assert len(ok) == 1 and ok[0][2] == "1001.0"
    assert store.keys() == [] and store.read_meta()["hints"] == {}
    _run(c, store, slack, NOW + timedelta(minutes=60))
    assert len([p for p in slack.posts if "OK, leaving this one." in p[1]]) == 1


def test_other_replies_are_ignored_and_get_no_second_hint(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    _run(c, store, slack)
    slack.thread_replies = [{"ts": slack.tick(), "user": "U1", "text": "tasks maybe"},
                            {"ts": slack.tick(), "user": "U2", "text": "task"},
                            {"ts": slack.tick(), "user": "U1", "bot_id": "B", "text": "task"}]
    _run(c, store, slack, NOW + timedelta(minutes=30))
    assert len(slack.posts) == 1 and store.keys() == [] and "1001.0" in store.read_meta()["hints"]


def test_a_reply_older_than_the_hint_does_not_answer_it(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    slack.thread_replies = [{"ts": "1001.5", "user": "U1", "text": "task"}]
    _run(c, store, slack)
    assert store.keys() == [] and "1001.0" in store.read_meta()["hints"]


def test_a_hint_expires_after_three_days_without_a_post(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    _run(c, store, slack)
    n = len(slack.posts)
    _run(c, store, slack, NOW + timedelta(days=3, minutes=1))
    assert store.read_meta()["hints"] == {} and len(slack.posts) == n


def test_a_failed_thread_read_keeps_the_hint_and_does_not_raise(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    _run(c, store, slack)

    def boom(channel, ts):
        raise RuntimeError("slack down")
    slack.replies = boom
    ctx = _ctx(c, store, slack, TaskClaude(), now=NOW + timedelta(minutes=30))
    run_once(ctx)
    assert "1001.0" in store.read_meta()["hints"]
    assert any("could not handle the hint" in line for line in ctx.log)


def test_my_unrecognised_filters():
    msgs = [{"ts": "5.0", "user": "U1", "text": "hello"}, {"ts": "6.0", "user": "U1", "text": "task: x"}]
    assert control.my_unrecognised(msgs, "U1", "1.0") == [("hello", "5.0")]
    assert control.my_unrecognised(msgs, "U1", "5.0") == []


def test_a_dry_run_posts_no_hint(cfg, tmp_path):
    store, slack, c = _setup(cfg, tmp_path)
    run_once(_ctx(c, store, slack, TaskClaude(), dry_run=True))
    assert _hints(slack) == [] and not store.read_meta().get("hints")


def test_slack_system_messages_are_not_the_persons_messages():
    # Slack posts a channel rename under the person's user id; it cannot be replied to (cannot_reply_to_message).
    rename = {"ts": "5.0", "user": "U1", "subtype": "channel_name", "text": 'has renamed the channel to "x"'}
    join = {"ts": "6.0", "user": "U1", "subtype": "channel_join", "text": "stop CDO"}
    shared = {"ts": "7.0", "user": "U1", "subtype": "file_share", "text": "task: look at this file"}
    msgs = [rename, join, shared, {"ts": "8.0", "user": "U1", "text": "hello"}]
    assert control.my_unrecognised(msgs, "U1", "1.0") == [("hello", "8.0")]
    assert control.my_commands(msgs, "U1", "1.0") == []
    assert [ts for _, ts in control.my_tasks(msgs, "U1", "1.0")] == ["7.0"]
