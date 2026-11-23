"""Gate 1 draft threads: `cancel` = `skip`, `question:` answered in the thread, `info:` facts, answers to questions
asked inside a `change:`, one warning per failed-rework streak, and the reply list."""
from dataclasses import replace
from datetime import timedelta

import pytest

from cdo_agent import gate1, investigate
from cdo_agent.runner import run_once
from cdo_agent.state import StateStore
from tests.test_runner import NOW, FakeClaude, FakeJira, FakeSlack, _classified, _ctx, _pending, _seed

DRAFT = "# Bug finding details\nThe id is wrong."


def _setup(cfg, *replies):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    slack = FakeSlack()
    slack.thread_replies = [{"ts": f"{1003 + i}.0", "user": "U1", "text": t} for i, t in enumerate(replies)]
    return store, slack, FakeJira()


def _run(cfg, store, slack, claude, jira, minutes=0):
    run_once(_ctx(cfg, store, jira, slack, claude, now=NOW + timedelta(minutes=minutes)))


def _draft(store):
    return (store.dir("MES-1") / "draft_comment.md").read_text()


# --- cancel = skip ---

@pytest.mark.parametrize("word", ["cancel", "Cancel", "skip"])
def test_cancel_in_a_draft_thread_is_skip(cfg, word):
    store, slack, jira = _setup(cfg, word)
    _run(cfg, store, slack, FakeClaude(), jira)
    assert store.load("MES-1").step == "skipped_by_user" and jira.comments == []
    assert slack.posts[-1][1].endswith("OK, leaving this ticket to you.")


def test_cancel_on_a_plan_check_in_is_skip(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _classified(store)
    slack, claude = FakeSlack(), FakeClaude()
    c = replace(cfg, checkins=("plan",))
    run_once(_ctx(c, store, slack=slack, claude=claude))
    slack.thread_replies = [{"ts": "9999.0", "user": "U1", "text": "cancel"}]
    run_once(_ctx(c, store, slack=slack, claude=claude, now=NOW + timedelta(minutes=30)))
    assert store.load("MES-1").step == "skipped_by_user"
    assert slack.posts[-1][1].endswith("OK, leaving this ticket to you.")


# --- question ---

def test_question_is_answered_read_only_and_the_draft_is_untouched(cfg):
    store, slack, jira = _setup(cfg, "Question: were the screenshots captured by you?")
    d = store.dir("MES-1")
    (d / "attachments").mkdir()
    (d / "attachments" / "510276.png").write_bytes(b"x")
    claude = FakeClaude(answer="No: the screenshots come from the ticket (510276.png).")
    _run(cfg, store, slack, claude, jira)
    [call] = claude.calls
    assert call["prompt"].startswith("ANSWER") and "captured by you" in call["prompt"]
    assert "510276.png" in call["prompt"] and "Read tool" in call["prompt"]
    assert call["allowed_tools"] == ("Read", "Glob", "Grep")
    assert {"Bash", "Edit", "Write"} <= set(call["disallowed_tools"])
    assert (call["model"], call["effort"]) == cfg.model_for("answer")
    post = slack.posts[-1]
    assert post[2] == "1001.0" and post[1].startswith(":robot_face: *Answer:* No: the screenshots")
    assert "`approve`" in post[1] and "unchanged" in post[1]
    st = store.load("MES-1")
    assert _draft(store) == DRAFT and st.step == "gate1_pending" and jira.comments == []
    assert st.gate1["answered_ts"] == "1003.0" and st.gate1["last_seen_ts"] == "1002.0"


def test_a_question_is_answered_once_and_approve_after_it_still_works(cfg):
    store, slack, jira = _setup(cfg, "question: why?")
    claude = FakeClaude()
    _run(cfg, store, slack, claude, jira)
    assert claude.calls[0]["prompt"].startswith("ANSWER") and "*Answer:*" in slack.posts[-1][1]
    assert _draft(store) == DRAFT
    n = len(slack.posts)
    _run(cfg, store, slack, claude, jira, minutes=30)   # same reply again: nothing new
    assert len(claude.calls) == 1 and len(slack.posts) == n
    slack.thread_replies.append({"ts": "3000.0", "user": "U1", "text": "approve"})
    _run(cfg, store, slack, claude, jira, minutes=60)
    assert store.load("MES-1").step.startswith("gate1_done") and len(jira.comments) == 1


def test_a_free_text_question_is_answered_not_reworked(cfg):
    store, slack, jira = _setup(cfg, "does it also happen on WhatsApp?")
    claude = FakeClaude(intent="question")
    _run(cfg, store, slack, claude, jira)
    prompts = [c["prompt"] for c in claude.calls]
    assert prompts[0].startswith("Reply intent") and prompts[1].startswith("ANSWER") and len(prompts) == 2
    assert "*Answer:*" in slack.posts[-1][1] and _draft(store) == DRAFT
    assert store.load("MES-1").gate1["intent_ts"] == "1003.0"
    _run(cfg, store, slack, claude, jira, minutes=30)
    assert len(claude.calls) == 2   # read once, answered once


def test_a_failed_answer_is_retried_and_posts_nothing(cfg):
    store, slack, jira = _setup(cfg, "question: why?")
    _run(cfg, store, slack, FakeClaude(answer="  "), jira)
    assert slack.posts == [] and "answered_ts" not in store.load("MES-1").gate1
    _run(cfg, store, slack, FakeClaude(), jira, minutes=30)
    assert "*Answer:*" in slack.posts[-1][1]


# --- change with questions to the bot ---

def test_text_rework_answers_follow_the_marker_and_stay_out_of_the_draft(cfg):
    reply = f"# Shorter draft\nThe id is wrong.\n{investigate.ANSWERS_MARKER}\nNot checked by me; the shots are from the ticket."
    store, slack, jira = _setup(cfg, "change: make it shorter and were these captured by you?")
    store.dir("MES-1").joinpath("result.json").write_text('{"status": "done"}')
    claude = FakeClaude(rewrite=reply)
    _run(cfg, store, slack, claude, jira)
    assert claude.calls[0]["prompt"].startswith("REWRITE") and investigate.ANSWERS_MARKER in claude.calls[0]["prompt"]
    assert _draft(store).strip() == "# Shorter draft\nThe id is wrong." and "Not checked" not in _draft(store)
    assert "Updated draft" in slack.posts[-2][1] and "Not checked by me" not in slack.posts[-2][1]
    assert slack.posts[-1][1].startswith(":robot_face: *Answers to your questions:*") and "Not checked by me" in slack.posts[-1][1]
    assert not (store.dir("MES-1") / "answers.md").exists()


def test_text_rework_without_the_marker_posts_no_answers(cfg):
    store, slack, jira = _setup(cfg, "change: make it shorter")
    store.dir("MES-1").joinpath("result.json").write_text('{"status": "done"}')
    _run(cfg, store, slack, FakeClaude(rewrite="# Shorter\nThe id is wrong."), jira)
    assert len(slack.posts) == 1 and "Updated draft" in slack.posts[0][1]


def test_full_rework_posts_answers_md_after_the_draft_and_deletes_it(cfg):
    store, slack, jira = _setup(cfg, "change: add the Datadog link and did you check the carrier logs?")
    claude = FakeClaude(answers="I did not check the carrier logs (not checked).")
    _run(cfg, store, slack, claude, jira)
    assert "answers.md" in claude.calls[0]["prompt"] and "NOT be answered inside the Jira draft" in claude.calls[0]["prompt"]
    assert "Updated draft" in slack.posts[-2][1] and "*Answers to your questions:*" in slack.posts[-1][1]
    assert "carrier logs (not checked)" in slack.posts[-1][1] and not (store.dir("MES-1") / "answers.md").exists()


def test_a_stale_answers_file_is_never_posted(cfg):
    store, slack, jira = _setup(cfg, "change: add the Datadog link")
    (store.dir("MES-1") / "answers.md").write_text("old answers")
    _run(cfg, store, slack, FakeClaude(), jira)
    assert not [p for p in slack.posts if "Answers to your questions" in p[1]]


# --- info ---

def test_info_is_a_change_carrying_the_facts_and_the_evidence_instruction(cfg):
    store, slack, jira = _setup(cfg, "info: Twilio console shows error 30007 for the message")
    claude = FakeClaude()
    _run(cfg, store, slack, claude, jira)
    prompt = claude.calls[0]["prompt"]
    assert "asked for this change" in prompt and "Twilio console shows error 30007" in prompt
    assert "from <person> in Slack" in prompt and "Evidence section" in prompt and "Update the draft with them" in prompt
    assert "Updated draft" in slack.posts[-1][1]


def test_info_note_is_not_wording_only():
    from cdo_agent import routing
    assert not routing.wording_only(gate1.parse_reply("info: remove the plus sign, shorter", plan=False)[1])


# --- failed rework warning ---

def test_a_failed_rework_posts_one_warning_per_streak(cfg):
    store, slack, jira = _setup(cfg, "change: add the Datadog link")
    bad = FakeClaude(fail_rework=RuntimeError("investigation ended without result.json and draft_comment.md"))
    _run(cfg, store, slack, bad, jira)
    warn = [p for p in slack.posts if ":warning: The rework failed" in p[1]]
    assert len(warn) == 1 and "result.json" in warn[0][1] and "next run" in warn[0][1] and warn[0][2] == "1001.0"
    assert store.load("MES-1").failures == 1
    _run(cfg, store, slack, bad, jira, minutes=30)
    assert len([p for p in slack.posts if ":warning: The rework failed" in p[1]]) == 1   # not again
    _run(cfg, store, slack, FakeClaude(), jira, minutes=60)                            # success clears the streak
    assert "rework_failed_noted" not in store.load("MES-1").gate1
    slack.thread_replies.append({"ts": "5000.0", "user": "U1", "text": "change: add one more link"})
    _run(cfg, store, slack, bad, jira, minutes=90)
    assert len([p for p in slack.posts if ":warning: The rework failed" in p[1]]) == 2


# --- reply list ---

def test_the_draft_message_lists_the_five_options(cfg):
    text = gate1.summary_text("MES-1", "u", "s", "bug", True)
    for line in ("• `approve` — post it, move to In Progress, assign to you",
                 "• `change: <what to change>` — I rework the draft",
                 "• `info: <details>` — new facts for me; I update the draft with them",
                 "• `question: <your question>` — I answer here; the draft stays as is",
                 "• `skip` or `cancel` — stop; I leave this ticket to you"):
        assert line in text
    assert "`question:" in gate1.HINT and "`info:" in gate1.HINT and "cancel" in gate1.HINT


def test_question_and_info_parse():
    assert gate1.parse_reply("question: why?", plan=False, questions=True) == ("question", "why?")
    assert gate1.parse_reply("question: why?", plan=False) == (None, "")   # only draft threads
    assert gate1.parse_reply("CANCEL ✅", plan=False) == ("skip", "")
    assert gate1.parse_reply("info: x", plan=True)[0] == "change"
