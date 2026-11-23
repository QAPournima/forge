"""`cleanup <KEY>`: parsing, and the run that removes a fix's worktrees."""
from dataclasses import replace

import pytest

from cdo_agent import control
from tests.phase2_support import Env
from tests.test_phase2_fix import go
from tests.test_runner import NOW

pytestmark = pytest.mark.usefixtures("no_real_procs")


@pytest.mark.parametrize("text,key", [("cleanup MES-1", "MES-1"), ("  Cleanup mes-12 ", "MES-12"), ("cleanup `MES-1`", "MES-1"),
                                      ("cleanup MES-1 :white_check_mark:", "MES-1"), ("cleanup <MES-1>!", "MES-1")])
def test_cleanup_is_parsed(text, key):
    assert control.parse_cleanup(text) == key


@pytest.mark.parametrize("text", ["cleanup", "cleanup everything", "please cleanup MES-1", "cleanup MES-1 now", "wake MES-1",
                                  "cleanup T-20261008-1"])
def test_other_messages_are_not_cleanup(text):
    assert control.parse_cleanup(text) is None


def test_only_my_top_level_cleanup_messages_count():
    msgs = [{"ts": "2.0", "user": "U1", "text": "cleanup MES-1"}, {"ts": "3.0", "user": "U2", "text": "cleanup MES-2"},
            {"ts": "4.0", "user": "U1", "text": "cleanup MES-3", "thread_ts": "1.0"},
            {"ts": "5.0", "user": "U1", "text": "cleanup MES-4", "bot_id": "B1"},
            {"ts": "0.5", "user": "U1", "text": "cleanup MES-5"}]
    assert control.my_cleanups(msgs, "U1", "1.0") == [("MES-1", "2.0")]


@pytest.fixture
def env(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    e.cfg = replace(e.cfg, review_channel_id="C0REVIEW")
    meta = e.store.read_meta()
    meta["control_read_ts"] = "1000.0"
    e.store.write_meta(meta)
    return e


def say(env, text="cleanup MES-1"):
    """Post a channel message and run; the answer is the post in that message's own thread."""
    ts = f"{1001 + len(getattr(env, 'said', []))}.0"
    env.said = [*getattr(env, "said", []), ts]
    env.slack.channel_messages = [{"ts": ts, "user": "U1", "text": text}]
    go(env)
    return " ".join(p[1] for p in env.slack.posts if p[2] == ts)


def fixd(env, **extra):
    wt = env.tmp / "repos" / "hydra-worktrees" / "cdo-MES-1"
    wt.mkdir(parents=True)
    return wt, {"worktree": str(wt), "branch": "fix/MES-1/x", **extra}


def test_cleanup_removes_the_worktree_and_leaves_the_main_checkout_and_the_remote(env):
    wt, f = fixd(env)
    env.seed(step="skipped_by_user", fixd=f)
    text = say(env)
    assert "Removed 1 worktree" in text and str(wt) in text and "remote branch are untouched" in text
    assert not wt.exists() and (env.tmp / "repos" / "hydra").exists() and env.st().fix["worktree_removed"]
    assert env.proc.pushes() == [] and "--force" not in " ".join(env.proc.texts())
    assert env.proc.cmds("git", "worktree", "remove") and env.proc.cmds("git", "worktree", "prune")


def test_cleanup_removes_the_canary_worktree_too(env):
    wt, f = fixd(env)
    cw = env.tmp / "canary-worktrees" / "cdo-MES-1-canary"
    cw.mkdir(parents=True)
    f["canary"] = {"worktree": str(cw)}
    env.seed(step="done", fixd=f)
    assert "Removed 2 worktree" in say(env) and not cw.exists() and not wt.exists()


@pytest.mark.parametrize("step", ["fix_plan_pending", "fixing", "fix_failed", "mr_review_pending", "canary_review_pending"])
def test_a_fix_that_is_waiting_for_you_is_not_cleaned_up(env, step):
    wt, f = fixd(env)
    env.seed(step=step, fixd=f)
    text = say(env)
    assert "still waiting for you" in text and "`skip`" in text and wt.exists()


def test_unknown_and_worktree_less_tickets_get_one_line(env):
    assert "don't have *MES-9*" in say(env, "cleanup MES-9")
    env.seed(step="validated")
    assert "has no fix worktree" in say(env, "cleanup MES-1")


def test_cleanup_refuses_a_folder_that_is_not_a_phase_2_worktree(env):
    main = env.tmp / "repos" / "hydra"
    env.seed(step="skipped_by_user", fixd={"worktree": str(main)})
    text = say(env)
    assert "could not clean up" in text and "not a Phase 2 worktree" in text and main.exists()


def test_cleanup_also_works_while_stopped(env):
    wt, f = fixd(env)
    env.seed(step="skipped_by_user", fixd=f)
    meta = env.store.read_meta()
    meta["paused"] = True
    env.store.write_meta(meta)
    assert "Removed 1 worktree" in say(env) and not wt.exists()


def test_watch_by_hand_does_not_take_over_an_active_fix(env, monkeypatch, capsys):
    from cdo_agent import runner
    monkeypatch.setattr(runner, "load_config", lambda root: env.cfg)
    monkeypatch.setattr(runner, "StateStore", lambda path: env.store)
    env.seed(step="mr_review_pending", fixd={"worktree": "x"})
    assert runner.main(["--watch", "MES-1", "--check", "backend:x", "--repo", "messaging"]) == 2
    assert "still in mr_review_pending" in capsys.readouterr().err and env.st().step == "mr_review_pending"


def test_status_lists_phase_2_work_and_hides_finished_fixes(env):
    env.seed(step="mr_review_pending", fixd={"worktree": "x"})
    env.seed(key="MES-2", step="mr_open", fixd={"worktree": "y"})
    env.seed(key="MES-3", step="canary_mr_open", fixd={})
    text = say(env, "status CDO")
    assert "MES-1: mr_review_pending" in text and "MES-2" not in text and "MES-3" not in text
