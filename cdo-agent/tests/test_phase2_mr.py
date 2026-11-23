"""Phase 2 review and approve: the sha pin, push, draft MR, hand-over to Phase 3, dry run."""
from datetime import timedelta

import pytest

from cdo_agent.runner import run_once
from tests.fake_proc import BASE, COMMIT
from tests.phase2_support import Env
from tests.test_phase2_fix import WT, at_plan, fixed, go
from tests.test_runner import NOW

pytestmark = pytest.mark.usefixtures("no_real_procs")

BRANCH = "fix/MES-1/wrong-group-id"


@pytest.fixture
def env(cfg, tmp_path):
    return Env(cfg, tmp_path)


def approve(env, repo="hydra", minutes=30, **kw):
    fixed(env, repo=repo)
    env.reply("approve", ts="3000.0")
    go(env, minutes, **kw)
    return env.st()


def test_approve_pushes_the_branch_and_opens_a_draft_mr_then_hands_over_to_phase_3(env):
    st = approve(env)
    push = env.proc.pushes()
    assert [c["cmd"] for c in push] == [["git", "push", "origin", BRANCH]] and push[0]["cwd"] == str(WT(env))
    mr = env.proc.cmds("glab")[0]["cmd"]
    assert mr[4] == "projects/qualityhub%2Fshared%2Fhydra/merge_requests" and "draft=true" in mr
    fields = dict(a.split("=", 1) for a in mr if "=" in a)
    assert fields["title"] == "Draft: MES-1: Wrong group id" and fields["source_branch"] == BRANCH
    assert fields["target_branch"] == "main" and fields["description"] == st.fix["mr_description"] + "\n\nLocal Qodo review (before push): no new findings."
    assert "Red at the base commit" in fields["description"] and "https://jira.example/browse/MES-1" in fields["description"]
    assert st.fix["mr"] == {"iid": 7, "web_url": "https://ci.example.com/mr/7"}
    assert st.step == "watching" and st.watch["check"] == st.fix["check_spec"] and st.watch["repo"] == "hydra"
    assert "https://ci.example.com/mr/7" in env.posts()[-1] and "draft MR" in env.posts()[-1]
    env.proc.assert_safe()


def test_phase_3_then_finds_the_mr_by_the_key_in_its_title(env):
    approve(env)
    env.gl.existing = {"iid": 7, "web_url": "https://ci.example.com/mr/7", "state": "opened", "sha": COMMIT,
                       "merge_commit_sha": None, "head_pipeline": {"status": "running"},
                       "title": "Draft: MES-1: Wrong group id", "source_branch": BRANCH}
    go(env, 60)
    assert env.st().step == "waiting_preview" and env.st().watch["mr"]["iid"] == 7
    assert "Found the fix MR" in env.posts()[-1]


def test_only_approve_acts_on_the_review(env):
    fixed(env)
    env.reply("ok", ts="3000.0")
    go(env, 30)
    assert env.st().step == "mr_review_pending" and env.proc.pushes() == [] and env.proc.cmds("glab") == []
    assert "Noted" in env.posts()[-1]


def test_an_approve_sent_before_the_evidence_is_not_used(env):
    at_plan(env)
    env.reply("approve", ts="1500.0")        # answers the plan (acts as ok); the review comes later
    go(env)
    assert env.st().step == "mr_review_pending"
    go(env, 30)
    assert env.st().step == "mr_review_pending" and env.proc.pushes() == []


def test_a_branch_that_moved_since_the_review_is_refused_and_a_fresh_review_is_posted(env):
    fixed(env)
    env.proc.heads[str(WT(env))] = "d" * 40                 # someone committed in the worktree
    env.proc.always_pending = False
    env.reply("approve", ts="3000.0")
    go(env, 30)
    st = env.st()
    assert env.proc.pushes() == [] and env.proc.cmds("glab") == []
    assert st.step == "mr_review_pending" and st.fix["reviewed_sha"] == "d" * 40
    assert any("not what you reviewed" in p for p in env.posts()) and "fix ready for your review" in env.posts()[-2]
    assert "dddddddd" in env.posts()[-1]
    env.reply("approve", ts="9000.0")                       # the fresh review is approved: now it goes
    go(env, 60)
    assert len(env.proc.pushes()) == 1


def test_a_dirty_worktree_is_refused(env):
    fixed(env)
    env.proc.dirty = " M src/a.ts"
    env.proc.always_pending = False
    env.reply("approve", ts="3000.0")
    go(env, 30)
    assert env.proc.pushes() == [] and any("uncommitted changes" in p for p in env.posts())


def test_a_reassigned_ticket_is_not_pushed(env):
    fixed(env)
    env.jira.issues["MES-1"] = {"key": "MES-1", "fields": {"assignee": {"accountId": "someone"}}}
    env.reply("approve", ts="3000.0")
    go(env, 30)
    assert env.st().step == "needs_you" and env.proc.pushes() == [] and "assigned to someone else" in env.posts()[-1]


def test_a_branch_on_the_remote_that_is_not_ours_stops_and_never_forces(env):
    fixed(env)
    env.proc.remote[BRANCH] = "d" * 40
    env.reply("approve", ts="3000.0")
    go(env, 30)
    assert env.st().step == "needs_you" and env.proc.pushes() == [] and env.proc.cmds("glab") == []
    assert "already exists on the remote" in env.posts()[-1] and "never force" in env.posts()[-1]


def test_a_rejected_push_stops_and_tells(env):
    fixed(env)
    env.proc.push_rc = 1
    env.reply("approve", ts="3000.0")
    go(env, 30)
    assert env.st().step == "needs_you" and "rejected" in env.posts()[-1] and env.proc.cmds("glab") == []
    env.proc.assert_safe()


def test_a_branch_already_pushed_by_us_goes_straight_to_the_mr(env):
    fixed(env)
    env.proc.remote[BRANCH] = COMMIT
    env.reply("approve", ts="3000.0")
    go(env, 30)
    assert env.proc.pushes() == [] and len(env.proc.cmds("glab")) == 1 and env.st().step == "watching"


def test_an_open_mr_for_the_key_is_adopted_not_created_twice(env):
    fixed(env)
    env.gl.existing = {"iid": 3, "web_url": "https://ci.example.com/mr/3", "state": "opened", "sha": COMMIT,
                       "merge_commit_sha": None, "head_pipeline": None, "title": "MES-1: x", "source_branch": BRANCH}
    env.reply("approve", ts="3000.0")
    go(env, 30)
    assert env.proc.cmds("glab") == [] and env.st().fix["mr"]["iid"] == 3


def test_an_open_mr_on_another_branch_is_not_adopted_we_create_ours_and_say_so(env):
    fixed(env)
    env.gl.existing = {"iid": 3, "web_url": "https://ci.example.com/mr/3", "state": "opened", "sha": "zzz",
                       "merge_commit_sha": None, "head_pipeline": None, "title": "MES-1: theirs",
                       "source_branch": "someone/else-MES-1"}
    env.reply("approve", ts="3000.0")
    go(env, 30)
    assert len(env.proc.cmds("glab")) == 1                       # our MR was created
    assert env.st().fix["mr"]["iid"] != 3
    assert any("https://ci.example.com/mr/3" in p for p in env.posts())


def test_no_mr_at_all_creates_ours_without_a_note(env):
    fixed(env)
    env.reply("approve", ts="3000.0")
    go(env, 30)
    assert len(env.proc.cmds("glab")) == 1
    assert not any("another open MR" in p for p in env.posts())


def test_gitlab_not_marking_it_a_draft_stops_and_names_the_mr(env):
    fixed(env)
    env.proc.mr = {"iid": 9, "web_url": "https://ci.example.com/mr/9", "draft": False}
    env.reply("approve", ts="3000.0")
    go(env, 30)
    st = env.st()
    assert st.step == "needs_you" and st.fix["mr"]["iid"] == 9 and "did not mark" in env.posts()[-1]


def test_an_mr_error_after_the_push_is_told_with_the_worktree(env):
    fixed(env)
    env.proc.fail = [("glab", 1, "403 Forbidden")]
    env.reply("approve", ts="3000.0")
    go(env, 30)
    assert env.st().step == "needs_you" and "branch is pushed but the MR was not opened" in env.posts()[-1]


def test_a_messaging_fix_stages_its_backend_check_for_phase_3(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    st = approve(e, repo="messaging")
    dest = tmp_path / "canary" / "Backend_Test" / "checks" / "cdo_fix_mes_1.py"
    assert dest.read_text() == "print('check')\n" and st.fix["staged_check"] == str(dest)
    assert st.step == "watching" and st.watch["check"] == "backend:cdo_fix_mes_1" and st.watch["repo"] == "messaging"
    assert e.proc.cmds("glab")[0]["cmd"][4] == "projects/qualityhub%2Fcore%2Fmessaging/merge_requests"


def test_a_repo_without_a_validation_project_ends_at_mr_open(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    st = approve(e, repo="internal-api")
    assert st.step == "mr_open" and st.watch == {} and "no preview or staging check" in e.posts()[-1]
    assert "never mark it ready or merge it" in e.posts()[-1]


def test_a_dry_run_stops_before_the_push_and_shows_the_would_be_mr(env):
    st = approve(env, dry_run=True)
    assert st.step == "mr_dry_run_done" and env.proc.pushes() == [] and env.proc.cmds("glab") == []
    assert "dry run" in env.posts()[-1] and "Draft: MES-1: Wrong group id" in env.posts()[-1] and BRANCH in env.posts()[-1]
    assert "[DRY RUN]" in env.posts()[-1]


def test_approve_is_used_once(env):
    approve(env)
    n = len(env.proc.pushes())
    go(env, 90)
    assert len(env.proc.pushes()) == n == 1 and len(env.proc.cmds("glab")) == 1


def test_an_error_after_the_push_does_not_use_up_the_approve(env):
    fixed(env)
    env.gl.fail_next = 1                                   # GitLab times out while looking for an existing MR
    env.reply("approve", ts="3000.0")
    go(env, 30)
    st = env.st()
    assert st.step == "mr_review_pending" and st.failures == 1 and st.gate1["last_seen_ts"] != "3000.0"
    assert len(env.proc.pushes()) == 1 and env.proc.cmds("glab") == []
    go(env, 60)                                            # no second approve: the same one is used again
    st = env.st()
    assert st.step == "watching" and st.fix["mr"]["iid"] == 7 and st.failures == 0
    assert len(env.proc.pushes()) == 1 and len(env.proc.cmds("glab")) == 1     # one push in total, one MR
    env.proc.assert_safe()


def test_a_change_reply_is_not_lost_when_the_rework_cannot_start(env):
    from cdo_agent import budget
    fixed(env)
    budget.record(env.store.costs_path, key="MES-9", step="x", model="m", effort=None, cost_usd=15.0, now=NOW)
    env.reply("change: also handle null", ts="3000.0")
    go(env, 30)                                            # the band is 75%: the rework waits, the note stays
    st = env.st()
    assert st.step == "fixing" and st.fix["note"] == "also handle null"
    go(env, 24 * 60)                                       # a new day: the note is worked on
    assert env.st().step == "mr_review_pending" and "also handle null" in env.claude.of("FIX ticket")[1]["prompt"]


def test_the_staged_backend_check_is_removed_when_phase_3_is_done(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    approve(e, repo="messaging")
    dest = tmp_path / "canary" / "Backend_Test" / "checks" / "cdo_fix_mes_1.py"
    assert dest.exists()
    st = e.st()
    st.step, st.watch["verdict"] = "validated", {"staging": ""}
    e.store.save(st)
    go(e, 90)
    assert not dest.exists() and "staged_check" not in e.st().fix
