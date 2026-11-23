"""Phase 2 after Phase 3 `validated`: the canary promotion, its draft MR (MES-000 only), worktree cleanup."""
from datetime import timedelta

import pytest

from cdo_agent import fix, gitops
from tests.fake_proc import BASE, COMMIT
from tests.phase2_support import Env
from tests.test_phase2_fix import go
from tests.test_runner import NOW

pytestmark = pytest.mark.usefixtures("no_real_procs")

KEY = "MES-1"


@pytest.fixture
def env(cfg, tmp_path):
    return Env(cfg, tmp_path)


def CW(env):
    return env.tmp / "canary-worktrees" / "cdo-MES-1-canary"


def FW(env):
    return env.tmp / "repos" / "hydra-worktrees" / "cdo-MES-1"


def validated(env, verdict="Validation PASSED ✅", mr=True, **claude):
    for k, v in claude.items():
        setattr(env.claude, k, v)
    fixd = {"stage": "committed", "worktree": str(FW(env)), "branch": "fix/MES-1/x", "reviewed_sha": COMMIT,
            "check_spec": "frontend:tmp-artifacts/cdo-fix/MES-1/check_mes_1.py", "summary": ["Read the group id"],
            "base_sha": BASE}
    if mr:
        fixd["mr"] = {"iid": 7, "web_url": "https://ci.example.com/mr/7"}
    env.seed(step="validated", fixd=fixd)
    st = env.st()
    st.watch = {"verdict": {"staging": verdict}, "check": fixd["check_spec"], "repo": "hydra"}
    env.store.save(st)
    FW(env).mkdir(parents=True)


def promoted(env, **kw):
    validated(env, **kw)
    go(env)
    return env.st()


def test_a_validated_ticket_without_a_phase2_fix_is_left_alone(env):
    env.seed(step="validated")
    go(env)
    assert env.st().step == "validated" and env.claude.calls == [] and env.proc.calls == [] and env.slack.posts == []


def test_a_skipped_validation_has_no_canary_and_the_fix_worktree_goes(env):
    validated(env, verdict="")
    go(env)
    st = env.st()
    assert st.step == "done" and env.claude.calls == [] and not FW(env).exists() and st.fix["worktree_removed"]
    assert "no PASSED staging report" in env.posts()[-1]
    go(env, 30)
    assert len(env.slack.posts) == 1                      # told once


def test_a_passed_staging_report_leads_to_a_canary_change_for_review(env):
    st = promoted(env)
    assert st.step == "canary_review_pending" and not FW(env).exists()
    call = env.claude.of("CANARY PROMOTE")[0]
    assert call["cwd"] == CW(env) and call["cap"] <= 2.0
    assert [t for t in call["allowed_tools"] if t.startswith("Edit")] == [f"Edit(/{CW(env).resolve()}/**)"]
    check = env.tmp / "canary" / "tmp-artifacts" / "cdo-fix" / "MES-1" / "check_mes_1.py"
    assert str(check) in call["prompt"] and env.tmp / "canary" in call["add_dirs"]     # the check is not in the worktree
    assert "Bash(git commit:*)" in call["disallowed_tools"] and any("pytest" in r for r in call["disallowed_tools"])
    c = st.fix["canary"]
    assert c["branch"].startswith("chore/MES-000-regression-") and c["reviewed_sha"] == COMMIT and c["commit_sha"] == COMMIT
    commit = env.proc.cmds("git", "commit")[0]
    assert commit["cmd"][-1] == "MES-000: Add a regression scenario from a fix" and commit["env"]["HUSKY"] == "0"
    assert not (CW(env) / "canary_result.json").exists()           # the result file is never committed
    assert "Reply `approve`" in env.posts()[-1] and "MES-000" in env.posts()[-1] and env.proc.pushes() == []
    assert float(st.gate1["shown_ts"]) >= 2001.0


def test_nothing_durable_means_no_canary_mr(env):
    st = promoted(env, durable=False)
    assert st.step == "done" and env.proc.cmds("git", "commit") == [] and "not a durable messaging workflow" in env.posts()[-1]
    assert not CW(env).exists()


def test_a_ticket_key_in_the_canary_diff_stops_and_nothing_is_committed(env):
    env.proc.diff_text = "+ # regression for MES-1\n"
    st = promoted(env)
    assert st.step == "canary_review_pending" and st.fix["canary"]["reviewed_sha"] == "" and env.proc.cmds("git", "commit") == []
    assert "names the real ticket key" in env.posts()[-1]
    env.reply("approve", ts="3000.0")
    go(env, 30)
    assert "nothing to open" in env.posts()[-1] and env.proc.pushes() == []
    env.proc.diff_text = "+ clean\n"
    env.reply("change: remove the key", ts="4000.0")
    go(env, 60)
    st = env.st()
    assert st.fix["canary"]["reviewed_sha"] == COMMIT and "remove the key" in env.claude.of("CANARY PROMOTE")[1]["prompt"]


def test_approve_opens_a_draft_canary_mr_that_never_names_the_ticket(env):
    st = promoted(env, leak_key="MES-1")                 # the model's own text names the key; it is scrubbed
    env.reply("approve", ts="3000.0")
    go(env, 30)
    st = env.st()
    assert st.step == "canary_mr_open" and st.fix["canary"]["mr"]["iid"] == 7 and not CW(env).exists()
    branch = st.fix["canary"]["branch"]
    assert [c["cmd"] for c in env.proc.pushes()] == [["git", "push", "origin", branch]]
    mr = env.proc.cmds("glab")[0]["cmd"]
    assert mr[4] == "projects/qualityhub%2Fqa%2FFrontend_Test/merge_requests" and "draft=true" in mr
    fields = dict(a.split("=", 1) for a in mr if "=" in a)
    assert fields["title"] == "Draft: MES-000: Add a regression scenario from a fix" and fields["source_branch"] == branch
    # the real key is nowhere in what the MR, the commit and the branch carry
    carried = [branch, fields["title"], fields["description"], *[c["cmd"][-1] for c in env.proc.cmds("git", "commit")]]
    assert all(KEY.lower() not in t.lower() for t in carried) and all("MES-000" in t for t in carried[:3])
    assert "canary_result.json" not in " ".join(env.proc.texts())
    env.proc.assert_safe()


def test_skip_means_no_canary_mr(env):
    promoted(env)
    env.reply("skip", ts="3000.0")
    go(env, 30)
    assert env.st().step == "done" and env.proc.pushes() == [] and env.proc.cmds("glab") == [] and not CW(env).exists()


def test_ok_is_only_an_acknowledgement_on_the_canary_review(env):
    promoted(env)
    env.reply("ok", ts="3000.0")
    go(env, 30)
    assert env.st().step == "canary_review_pending" and env.proc.pushes() == [] and "Noted" in env.posts()[-1]


def test_a_canary_branch_that_moved_is_refused(env):
    promoted(env)
    env.proc.heads[str(CW(env))] = "d" * 40
    env.reply("approve", ts="3000.0")
    go(env, 30)
    assert env.st().step == "canary_review_pending" and env.proc.pushes() == [] and "not what you reviewed" in env.posts()[-1]


def test_a_dry_run_does_not_push_the_canary_branch(env):
    validated(env)
    go(env, dry_run=True)
    env.reply("approve", ts="3000.0")
    go(env, 30, dry_run=True)
    assert env.st().step == "done" and env.proc.pushes() == [] and "dry run" in env.posts()[-1]


def test_without_a_canary_project_there_is_no_canary_mr(cfg, tmp_path):
    from dataclasses import replace
    e = Env(cfg, tmp_path)
    e.cfg = replace(e.cfg, phase2=replace(e.cfg.phase2, canary_project=""))
    validated(e)
    go(e)
    assert e.st().step == "done" and e.claude.calls == [] and "no canary project is configured" in e.posts()[-1]


def test_the_canary_promotion_waits_when_the_budget_band_is_high(env):
    from cdo_agent import budget
    validated(env)
    budget.record(env.store.costs_path, key="MES-9", step="x", model="m", effort=None, cost_usd=15.0, now=NOW)
    go(env)
    assert env.st().step == "validated" and env.claude.calls == [] and not CW(env).exists()


# --- cleanup of skipped fixes ---

def skipped(env, days):
    env.seed(step="skipped_by_user", fixd={"worktree": str(FW(env)), "branch": "b", "skipped_at": (NOW - timedelta(days=days)).isoformat()})
    FW(env).mkdir(parents=True, exist_ok=True)
    (FW(env) / "x.txt").write_text("unpushed work")


def test_a_skipped_fix_keeps_its_worktree_for_7_days_then_removes_it(env):
    skipped(env, 6)
    go(env)
    assert FW(env).exists() and not env.st().fix.get("worktree_removed")
    skipped(env, 8)
    go(env, 30)
    assert not FW(env).exists() and env.st().fix["worktree_removed"]
    assert "--force" not in " ".join(env.proc.texts()) and env.proc.pushes() == []


def test_the_sweep_never_removes_a_folder_that_is_not_a_phase_2_worktree(env, tmp_path):
    other = tmp_path / "repos" / "hydra"
    env.seed(step="skipped_by_user", fixd={"worktree": str(other), "skipped_at": (NOW - timedelta(days=9)).isoformat()})
    go(env)
    assert other.exists() and not env.st().fix.get("worktree_removed")


def test_a_canary_change_reply_that_cannot_run_yet_is_not_lost(env):
    from cdo_agent import budget
    promoted(env)
    budget.record(env.store.costs_path, key="MES-9", step="x", model="m", effort=None, cost_usd=15.0, now=NOW)
    env.reply("change: cover two groups", ts="3000.0")
    go(env, 30)
    st = env.st()
    assert st.step == "canary_review_pending" and st.fix["canary"]["reviewed_sha"] == COMMIT   # the old review stands
    go(env, 24 * 60)
    assert "cover two groups" in env.claude.of("CANARY PROMOTE")[1]["prompt"]
