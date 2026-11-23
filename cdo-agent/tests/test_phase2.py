"""Phase 2 steps with fakes: entry, fix plan, waiting steps."""
from datetime import timedelta

from dataclasses import replace

import pytest

from cdo_agent import budget
from cdo_agent.runner import run_once
from tests.phase2_support import Env
from tests.test_idle_runner import TUE_0900, ts as tsf
from tests.test_runner import NOW

pytestmark = pytest.mark.usefixtures("no_real_procs")


@pytest.fixture
def env(cfg, tmp_path):
    return Env(cfg, tmp_path)


def go(env, now=NOW, **kw):
    run_once(env.ctx(now=now, **kw))


# --- entry rules ---

@pytest.mark.parametrize("why", ["disabled", "repo_not_allowed", "no_code_fix", "comment_only", "already_planned"])
def test_a_ticket_that_does_not_qualify_takes_the_old_path(env, why):
    from dataclasses import replace
    key = "AW-1" if why == "comment_only" else "MES-1"
    env.seed(key=key, repo="conversation-service" if why == "repo_not_allowed" else "hydra",
             fixd={"stage": "worktree"} if why == "already_planned" else None)
    st = env.st(key)
    if why == "no_code_fix":
        st.needs_code_fix = False
    if why == "comment_only":
        st.step = "gate1_done_comment_only"          # a comment-only ticket never reaches gate1_done; force the hook
        st.step = "gate1_done"
    env.store.save(st)
    if why == "disabled":
        env.cfg = replace(env.cfg, phase2=replace(env.cfg.phase2, enabled=False))
    go(env)
    st = env.st(key)
    assert env.claude.calls == [] and st.step == "gate1_done" and env.slack.posts == []   # old path: nothing without auto_watch


def test_the_old_path_still_starts_a_watch_when_auto_watch_is_on(env):
    from dataclasses import replace
    env.seed()
    env.cfg = replace(env.cfg, phase2=replace(env.cfg.phase2, enabled=False),
                      validation=replace(env.cfg.validation, auto_watch=True))
    go(env)
    assert env.st().step == "watching" and env.claude.calls == []


@pytest.mark.parametrize("step", ["gate1_done", "gate1_done_dry_run"])
def test_an_eligible_ticket_gets_a_read_only_fix_plan_in_its_thread(env, step):
    env.seed(step=step)
    go(env)
    st = env.st()
    assert st.step == "fix_plan_pending" and len(env.claude.of("FIX PLAN")) == 1
    call = env.claude.calls[0]
    assert call["cwd"] == env.store.dir("MES-1") and call["cap"] <= 1.0
    edits = [t for t in call["allowed_tools"] if t.startswith(("Edit", "Write"))]
    assert edits == [f"Edit(/{env.store.dir('MES-1').resolve()}/**)"]       # only its own state folder
    assert not any(t.startswith("Bash") and not any(g in t for g in ("git log", "git show", "git blame")) for t in call["allowed_tools"])
    channel, text, thread = env.slack.posts[-1]
    assert thread == "1000.0" and "Fix plan" in text and "Root cause" in text and "`ok`" in text
    assert st.fix["plan"].startswith("Root cause") and st.gate1["shown_ts"] == "2001.0"
    assert st.fix["plan_ts"] == "2001.0" and st.fix["risks"] == []


def test_a_listed_risk_is_shown_and_remembered(cfg, tmp_path):
    e = Env(cfg, tmp_path, risks=["db_migration"])
    e.seed()
    go(e)
    assert e.st().fix["risks"] == ["db_migration"] and "db migration" in e.posts()[-1]


# --- replies to the fix plan ---

def planned(env, **kw):
    env.seed(step="fix_plan_pending", fixd={"stage": "", "risks": [], "plan": "Root cause: x", "plan_ts": "1003.0"}, **kw)


@pytest.mark.parametrize("word", ["ok", "approve", "ok 👍"])
def test_ok_and_approve_on_the_fix_plan_start_the_fix(env, word):
    planned(env)
    env.reply(word)
    go(env)
    assert env.st().step == "mr_review_pending" and len(env.claude.of("FIX ticket")) == 1


def test_change_makes_a_new_plan_in_the_same_step_and_skip_leaves_it(env):
    planned(env)
    env.reply("change: also cover groups")
    go(env)
    st = env.st()
    assert st.step == "fix_plan_pending" and "also cover groups" in env.claude.of("FIX PLAN")[0]["prompt"]
    assert "Updated fix plan" in env.posts()[-1] and st.gate1["shown_ts"] == "2001.0"
    env.reply("skip", ts="3000.0")
    go(env, now=NOW + timedelta(minutes=30))
    st = env.st()
    assert st.step == "skipped_by_user" and st.fix["skipped_at"] and len(env.claude.of("FIX ticket")) == 0


def test_a_data_change_request_in_a_change_reply_is_not_worked(env):
    planned(env)
    env.reply("change: also delete the customer messages in staging")
    go(env)
    assert env.st().step == "skipped_needs_human" and env.claude.calls == []


# --- waiting-step behaviour: hint, acknowledgement, idle, wake ---

def test_an_unclear_reply_gets_one_hint_and_looks_good_is_only_an_acknowledgement(env):
    planned(env)
    env.reply("hmm what is this")
    go(env)
    assert "I didn't act on that" in env.posts()[-1] and "`ok` to write the fix" in env.posts()[-1]
    n = len(env.slack.posts)
    go(env, now=NOW + timedelta(minutes=30))
    assert len(env.slack.posts) == n                       # one hint only
    env.reply("looks good", ts="3000.0")
    go(env, now=NOW + timedelta(minutes=60))
    assert env.st().step == "fix_plan_pending" and "Noted" in env.posts()[-1] and env.claude.work_calls() == []


def seed_review(env, step, now=TUE_0900):
    env.seed(step=step, fixd={"stage": "committed", "worktree": str(env.tmp / "repos/hydra-worktrees/cdo-MES-1"),
                              "branch": "fix/MES-1/x", "reviewed_sha": "c" * 40, "commit_sha": "c" * 40,
                              "check_spec": "frontend:tmp-artifacts/cdo-fix/MES-1/c.py", "summary": ["a"],
                              "mr_title": "MES-1: Wrong group id", "mr_description": "d", "base_sha": "b" * 40})
    st = env.st()
    st.gate1["last_seen_ts"] = tsf(now)
    st.gate1["ts"] = tsf(now - timedelta(minutes=1))
    env.store.save(st)


@pytest.mark.parametrize("step,word", [("fix_failed", "approve"), ("fix_failed", "ok"), ("mr_review_pending", "ok"),
                                       ("canary_review_pending", "ok")])
def test_ok_acts_only_on_the_fix_plan_and_a_failed_fix_takes_no_approve(env, step, word):
    seed_review(env, step)
    env.reply(word, ts=tsf(TUE_0900 + timedelta(minutes=1)))
    go(env, now=TUE_0900 + timedelta(minutes=5))
    assert env.st().step == step and env.proc.pushes() == [] and env.proc.cmds("glab") == []
    assert env.claude.calls == []


@pytest.mark.parametrize("step", ["fix_plan_pending", "fix_failed", "mr_review_pending", "canary_review_pending"])
def test_a_quiet_waiting_step_goes_dormant_and_wake_brings_it_back(env, step):
    from cdo_agent.runner import WAKE_CHOICES
    env.cfg = replace(env.cfg, idle_hours=3, ack_watch_hours=3)
    seed_review(env, step)
    go(env, now=TUE_0900 + timedelta(hours=3))
    st = env.st()
    assert st.step == "dormant" and st.gate1["dormant_from"] == step
    assert "No update from you here for the last 3 working hours" in env.posts()[-1]
    assert "this fix" in env.posts()[-1] or "this canary change" in env.posts()[-1]
    assert "Nothing was pushed" in env.posts()[-1] or "No code was changed" in env.posts()[-1]
    assert step in WAKE_CHOICES
    from cdo_agent.runner import _wake
    _wake(env.ctx(now=TUE_0900 + timedelta(hours=4)), st, tsf(TUE_0900 + timedelta(hours=4)))
    assert st.step == step and WAKE_CHOICES[step] in env.posts()[-1]


# --- budget and stop ---

def test_the_fix_plan_waits_when_the_budget_band_is_75_percent(env):
    env.seed()
    budget.record(env.store.costs_path, key="MES-9", step="investigate", model="m", effort=None, cost_usd=15.0, now=NOW)
    go(env)
    st = env.st()
    assert st.step == "gate1_done" and env.claude.calls == [] and st.fix == {}
    assert "waits for budget" in st.history[-1]["event"]


def test_stop_cdo_freezes_the_phase2_steps(env):
    planned(env)
    env.reply("ok")
    meta = env.store.read_meta()
    meta["paused"] = True
    env.store.write_meta(meta)
    go(env)
    assert env.st().step == "fix_plan_pending" and env.claude.calls == []


def test_a_plan_change_waits_for_the_budget_and_is_not_lost(env):
    planned(env)
    budget.record(env.store.costs_path, key="MES-9", step="x", model="m", effort=None, cost_usd=15.0, now=NOW)
    env.reply("change: also cover groups")
    go(env)
    st = env.st()
    assert st.step == "fix_plan_pending" and env.claude.calls == [] and st.gate1["last_seen_ts"] == "1003.0"
    go(env, now=NOW + timedelta(days=1))                               # next day: the same reply is acted on, once
    assert len(env.claude.of("FIX PLAN")) == 1 and "also cover groups" in env.claude.of("FIX PLAN")[0]["prompt"]
    assert "Updated fix plan" in env.posts()[-1]
    go(env, now=NOW + timedelta(days=1, minutes=30))
    assert len(env.claude.of("FIX PLAN")) == 1


# --- free text on a waiting step is read by Haiku (reply_intent) ---

def test_free_text_on_the_fix_plan_makes_a_new_plan_with_the_text(env):
    planned(env)
    env.claude.intent = "change"
    env.reply("can you also cover groups?")
    go(env)
    assert env.st().step == "fix_plan_pending" and "can you also cover groups?" in env.claude.of("FIX PLAN")[0]["prompt"]
    assert not [p for p in env.posts() if "I didn't act on that" in p]


def test_a_question_on_the_fix_plan_is_put_to_the_new_plan(env):
    planned(env)
    env.claude.intent = "question"
    env.reply("why not change the other file?")
    go(env)
    assert "The person asks: why not change the other file?" in env.claude.of("FIX PLAN")[0]["prompt"]


@pytest.mark.parametrize("step", ["fix_failed", "mr_review_pending"])
def test_free_text_on_a_fix_review_reworks_and_never_pushes(env, step):
    seed_review(env, step)
    env.claude.intent = "change"
    env.reply("the null case still worries me", ts=tsf(TUE_0900 + timedelta(minutes=1)))
    go(env, now=TUE_0900 + timedelta(minutes=5))
    assert "the null case still worries me" in env.claude.of("FIX ticket")[-1]["prompt"]
    assert env.proc.cmds("glab") == []


@pytest.mark.parametrize("intent", ["other", '{"intent": "approve"}'])
def test_other_or_approve_from_intent_on_a_fix_review_is_only_the_hint(env, intent):
    seed_review(env, "mr_review_pending")
    env.claude.intent = intent if not intent.startswith("{") else "approve"
    env.reply("the null case still worries me", ts=tsf(TUE_0900 + timedelta(minutes=1)))
    go(env, now=TUE_0900 + timedelta(minutes=5))
    assert env.st().step == "mr_review_pending" and env.proc.pushes() == [] and env.proc.cmds("glab") == []
    assert len([p for p in env.posts() if "I didn't act on that" in p]) == 1
    assert env.claude.work_calls() == []
