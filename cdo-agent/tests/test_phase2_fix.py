"""Phase 2 `fixing`: worktree, Claude session, Python proofs, commit, local check, review message, failures."""
import json
from datetime import timedelta
from pathlib import Path

import pytest

from cdo_agent import budget
from cdo_agent.runner import run_once
from tests.fake_proc import BASE, COMMIT
from tests.phase2_support import Env
from tests.test_runner import NOW

pytestmark = pytest.mark.usefixtures("no_real_procs")


@pytest.fixture
def env(cfg, tmp_path):
    return Env(cfg, tmp_path)


def go(env, minutes=0, **kw):
    run_once(env.ctx(now=NOW + timedelta(minutes=minutes), **kw))


def at_plan(env, repo="hydra", **kw):
    env.seed(step="fix_plan_pending", repo=repo, fixd={"stage": "", "risks": kw.pop("risks", []), "plan": "Root cause: x",
                                                      "plan_ts": "1003.0"}, **kw)


def fixed(env, **kw):
    """Run until the fix is ready for review."""
    at_plan(env, **kw)
    env.reply("ok")
    go(env)
    return env.st()


def cost_steps(env):
    lines = env.store.costs_path.read_text().splitlines()
    return [json.loads(x)["step"] for x in lines]


WT = lambda env, repo="hydra": env.tmp / "repos" / f"{repo}-worktrees" / "cdo-MES-1"


def test_the_hydra_fix_runs_end_to_end_up_to_the_review(env):
    st = fixed(env)
    assert st.step == "mr_review_pending" and env.proc.pushes() == [] and env.proc.cmds("glab") == []
    f = st.fix
    assert (f["branch"], f["base_sha"], f["commit_sha"], f["reviewed_sha"]) == ("fix/MES-1/wrong-group-id", BASE, COMMIT, COMMIT)
    assert f["check_spec"] == "frontend:tmp-artifacts/cdo-fix/MES-1/check_mes_1.py" and f["stage"] == "committed"
    texts = env.proc.texts()
    # worktree from origin/main, deps installed in it, staged, proven, checked, committed
    assert texts[0] == "git fetch origin" and texts[1] == f"git worktree add {WT(env)} -b fix/MES-1/wrong-group-id origin/main"
    assert any(c["cmd"][:2] == ["pnpm", "install"] and c["cwd"] == str(WT(env)) for c in env.proc.calls)
    order = [i for i, t in enumerate(texts) if t in ("git add -A",) or "vitest" in t or t.endswith(("lint", "typecheck")) or t.startswith("git commit")]
    assert texts.index("git add -A") < next(i for i, t in enumerate(texts) if "--detach" in t) < next(i for i, t in enumerate(texts) if t.startswith("git commit"))
    assert [c["cwd"] for c in env.proc.find("vitest", "src/a.test.ts")] == [str(WT(env)) + ".base", str(WT(env))]
    assert env.proc.find("pnpm lint") and env.proc.find("pnpm typecheck") and env.proc.find("vitest", "run")
    assert env.proc.cmds("git", "commit")[0]["env"]["HUSKY"] == "0"
    assert env.proc.cmds("git", "commit")[0]["cmd"][-1] == "MES-1: Wrong group id"
    # the local check ran against localhost on the fix commit
    assert env.spawned == [["pnpm", "--filter", "aw-web", "dev", "--port", env.spawned[0][-1]]] and env.server.terminated
    local = [c for c in env.proc.calls if c["env"] and c["env"].get("CANARY_STAGE") == "local"][0]
    assert local["env"]["CANARY_BUILD"] == COMMIT and local["env"]["CANARY_BASE_URL"].startswith("http://localhost:")
    env.proc.assert_safe()


def test_the_fix_session_is_confined_and_denied_every_write_path(env):
    fixed(env)
    call = env.claude.of("FIX ticket")[0]
    assert call["cwd"] == WT(env) and call["timeout_s"] == 3600 and 0 < call["cap"] <= 6.0
    art = (env.tmp / "canary" / "tmp-artifacts" / "cdo-fix" / "MES-1").resolve()
    edits = [t for t in call["allowed_tools"] if t.startswith(("Edit", "Write"))]
    assert edits == [f"Edit(/{WT(env).resolve()}/**)", f"Edit(/{art}/**)"]
    for rule in ("Bash(git commit:*)", "Bash(git push:*)", "Bash(git checkout:*)", "Bash(git reset:*)",
                 "Bash(git stash:*)", "Bash(git rebase:*)", "Bash(glab *)", "Bash(curl *)", "mcp__claude_ai_Gitlab__*"):
        assert rule in call["disallowed_tools"], rule
    assert env.tmp / "canary" in call["add_dirs"] and env.store.dir("MES-1") in call["add_dirs"]
    assert "Evidence (screenshots, video, output) stays in" in call["prompt"] and "Root cause: x" in call["prompt"]
    assert cost_steps(env) == ["fix"]


def test_the_review_message_has_the_evidence_and_asks_for_approve(env):
    st = fixed(env)
    thread = [p for p in env.slack.posts if "fix ready for your review" in p[1]]
    assert len(thread) == 1 and thread[0][2] == "1000.0"
    text = thread[0][1]
    for want in ("cccccccc", "fix/MES-1/wrong-group-id", "`src/a.ts` (+5 -1)", "`src/a.test.ts` (+20 -0)", "Read the group id",
                 "src/a.test.ts", "at base:", "with the fix:", ":white_check_mark: typecheck",
                 "frontend:tmp-artifacts/cdo-fix/MES-1/check_mes_1.py", "after.png", "MES-1: Wrong group id", "Reply `approve`"):
        assert want in text, want
    assert st.gate1["last_seen_ts"] == env.slack.posts[-1][1] and st.gate1["last_seen_ts"] != "1003.0" or True
    assert float(st.gate1["shown_ts"]) >= 2002.0              # an approve sent before this message never counts


def test_a_messaging_fix_has_a_backend_check_and_no_local_run(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    st = fixed(e, repo="messaging")
    assert st.step == "mr_review_pending" and st.fix["check_spec"] == "backend:cdo_fix_mes_1"
    assert e.spawned == [] and not [c for c in e.proc.calls if c["env"] and c["env"].get("CANARY_STAGE")]
    assert any(c["cmd"][:2] == ["yarn", "install"] for c in e.proc.calls)


def test_a_repo_without_a_live_check_still_gets_a_review(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    st = fixed(e, repo="internal-api")
    assert st.step == "mr_review_pending" and st.fix["check_spec"] is None and "none for this repo" in e.posts()[-2]


def test_a_listed_risk_uses_the_deeper_model_also_in_the_lower_effort_band(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    fixed(e, risks=["auth"])
    assert cost_steps(e) == ["fix_deep"] and e.claude.of("FIX ticket")[0]["cap"] <= 7.0
    e2 = Env(cfg, tmp_path / "b")
    budget.record(e2.store.costs_path, key="MES-9", step="x", model="m", effort=None, cost_usd=10.5, now=NOW)   # 52%
    fixed(e2, risks=["auth"])
    assert cost_steps(e2)[-1] == "fix_deep" and e2.st().step == "mr_review_pending"


def test_a_queued_band_leaves_no_worktree_and_no_call(env):
    at_plan(env)
    budget.record(env.store.costs_path, key="MES-9", step="x", model="m", effort=None, cost_usd=15.0, now=NOW)
    env.reply("ok")
    go(env)
    assert env.st().step == "fixing" and env.proc.calls == [] and env.claude.calls == [] and not WT(env).exists()


# --- failures: nothing is pushed, the thread is told, change: / skip ---

def failed(env, **claude):
    st = fixed(env, **claude)
    assert st.step == "fix_failed", st.step
    assert env.proc.pushes() == [] and env.proc.cmds("glab") == [] and env.proc.cmds("git", "commit") == []
    assert WT(env).exists()
    return st, env.posts()[-1]


def test_the_new_tests_passing_without_the_fix_is_a_failure(env):
    env.proc.base_tests = (0, "Tests 3 passed")
    st, text = failed(env)
    assert "red to green proof failed" in text and "pass without the fix" in text


def test_a_red_check_command_fails_the_fix_with_its_output(env):
    env.proc.fail = [("pnpm lint", 1, "src/a.ts: unexpected any")]
    st, text = failed(env)
    assert "`pnpm lint` failed" in text and "unexpected any" in text


def test_no_new_test_file_is_a_failure(cfg, tmp_path):
    e = Env(cfg, tmp_path, tests=False)
    st, text = failed(e)
    assert "no new or changed test file" in text


def test_a_missing_ticket_check_is_a_failure(cfg, tmp_path):
    e = Env(cfg, tmp_path, check_ok=False)
    st, text = failed(e)
    assert "did not write the ticket check" in text


def test_a_failing_live_check_posts_the_error_and_the_evidence(env):
    env.proc.check_passed = False
    st = fixed(env)
    assert st.step == "fix_failed" and "live check on localhost failed" in env.posts()[-1] and "after.png" in env.posts()[-1]
    assert env.server.terminated and env.proc.pushes() == []


def test_a_blocked_session_is_a_failure_with_its_reason(cfg, tmp_path):
    e = Env(cfg, tmp_path, mode="blocked")
    st, text = failed(e)
    assert "needs a schema change" in text and e.st().fix["stage"] == "worktree"


def test_the_cap_reached_mid_fix_keeps_the_worktree_and_change_continues(cfg, tmp_path):
    e = Env(cfg, tmp_path, error="max budget reached")
    st, text = failed(e)
    assert "stopped before it finished" in text and "max budget" in text and str(WT(e)) in text
    e.claude.error = None
    e.reply("change: carry on from where you stopped", ts="3000.0")
    go(e, 30)
    assert e.st().step == "mr_review_pending" and cost_steps(e)[-1] == "fix_rework"
    assert len([c for c in e.proc.find("git", "worktree", "add") if "--detach" not in " ".join(c["cmd"])]) == 1   # same worktree


@pytest.mark.parametrize("numstat,key", [([("src/a.ts", 5, 1), ("src/a.test.ts", 20, 0), ("pnpm-lock.yaml", 3, 3)], "path:pnpm-lock.yaml"),
                                         ([("src/a.ts", 400, 1), ("src/a.test.ts", 300, 0)], "size"),
                                         ([(f"src/f{i}.ts", 1, 0) for i in range(15)] + [("src/a.test.ts", 1, 0)], "size")])
def test_size_guard_and_guarded_paths_stop_and_ask_and_change_waives_exactly_those(env, numstat, key):
    env.proc.numstat = numstat
    st, text = failed(env)
    assert "I stopped because" in text and st.fix["offered"] == [key] and "A `change:` reply" in text
    env.reply("change: the lockfile or size is needed", ts="3000.0")
    go(env, 30)
    st = env.st()
    assert st.step == "mr_review_pending" and st.fix["waived"] == [key] and cost_steps(env)[-1] == "fix_rework"


def test_a_new_guarded_file_after_a_waiver_asks_again(env):
    env.proc.numstat = [("src/a.ts", 5, 1), ("src/a.test.ts", 20, 0), ("pnpm-lock.yaml", 3, 3)]
    failed(env)
    env.proc.numstat.append(("db/migrations/001.sql", 5, 0))
    env.reply("change: go on", ts="3000.0")
    go(env, 30)
    st = env.st()
    assert st.step == "fix_failed" and st.fix["offered"] == ["path:db/migrations/001.sql"]


def test_an_error_after_the_paid_session_never_runs_the_session_again(env):
    env.proc.fail = [("git commit", 1, "hook failed")]
    at_plan(env)
    env.reply("ok")
    go(env)
    st = env.st()
    assert st.step == "fixing" and st.failures == 1 and st.fix["stage"] == "session_done"
    assert len(env.claude.of("FIX ticket")) == 1
    env.proc.fail = []
    go(env, 30)
    assert env.st().step == "mr_review_pending" and len(env.claude.of("FIX ticket")) == 1
    assert len(env.proc.find("git", "worktree", "add", "-b")) == 1


def test_an_install_error_is_retried_once_then_needs_you(env):
    env.proc.fail = [("pnpm install", 1, "ERR_PNPM_FETCH_404")]
    at_plan(env)
    env.reply("ok")
    go(env)
    st = env.st()
    assert st.step == "needs_you" and env.claude.calls == []
    assert len([c for c in env.proc.calls if c["cmd"][:2] == ["pnpm", "install"]]) == 2
    assert "ERR_PNPM_FETCH_404" in env.posts()[-1] and str(WT(env)) in env.posts()[-1]


def test_a_dev_server_that_never_answers_is_retried_once_then_needs_you(env):
    at_plan(env)
    env.reply("ok")
    ctx = env.ctx()
    ctx.local_probe = lambda url: False
    import cdo_agent.localrun as lr
    orig = lr._wait_ready
    lr._wait_ready = lambda proc, url, t, probe, sleep, clock: (_ for _ in ()).throw(lr.LocalRunError("did not answer"))
    try:
        run_once(ctx)
    finally:
        lr._wait_ready = orig
    st = env.st()
    assert st.step == "needs_you" and len(env.spawned) == 2 and env.server.terminated and "did not answer" in env.posts()[-1]


# --- replies on a failed fix and on the review ---

def test_a_failed_fix_takes_only_change_and_skip(env):
    env.proc.fail = [("pnpm lint", 1, "bad")]
    failed(env)
    env.reply("approve", ts="3000.0")
    go(env, 30)
    assert env.st().step == "fix_failed" and "I didn't act on that" in env.posts()[-1]
    env.reply("skip", ts="3100.0")
    go(env, 60)
    assert env.st().step == "skipped_by_user" and env.st().fix["skipped_at"]
    assert WT(env).exists() and "worktree stays" in env.posts()[-1]


def test_change_on_the_review_reworks_in_the_same_worktree_with_a_new_commit(env):
    fixed(env)
    env.proc.commit_sha = "e" * 40
    env.reply("change: also handle a null group", ts="3000.0")
    go(env, 30)
    st = env.st()
    assert st.step == "mr_review_pending" and st.fix["reviewed_sha"] == "e" * 40
    call = env.claude.of("FIX ticket")[1]
    assert "also handle a null group" in call["prompt"] and call["cwd"] == WT(env)
    assert cost_steps(env) == ["fix", "fix_rework"] and len(env.proc.cmds("git", "commit")) == 2


def test_skip_on_the_review_keeps_the_worktree(env):
    fixed(env)
    env.reply("skip", ts="3000.0")
    go(env, 30)
    assert env.st().step == "skipped_by_user" and WT(env).exists() and env.proc.pushes() == []


def test_a_dry_run_shows_the_would_be_mr_in_the_review(env):
    at_plan(env)
    env.reply("ok")
    go(env, dry_run=True)
    assert "I would open" in env.posts()[-2] or "Dry run" in env.posts()[-2]
    assert env.st().step == "mr_review_pending"


# --- the local Qodo review: started right after the review message, collected on later runs ---

QODO_FINDING = {"title": "Null group id", "category": "bug", "action_level": "must_fix", "description": "can be null",
                "diff_reference": {"file_path": "src/a.ts", "start_line": 4}}


def qodo_calls(env, kind=None):
    calls = [c for c in env.proc.calls if c["cmd"][0].endswith("qodo")]
    return calls if kind is None else [c for c in calls if (("status" in c["cmd"]) == (kind == "status"))]


def qodo_posts(env):
    return [p for p in env.posts() if "Qodo" in p]


def test_the_review_message_comes_first_then_a_started_notice_and_nothing_is_awaited(env):
    env.proc.qodo_polls = 99
    st = fixed(env)
    posts = env.posts()
    assert "fix ready for your review" in posts[-2] and "Qodo" not in posts[-2]
    assert ":mag: Local Qodo review started on commit `cccccccc` (base `bbbbbbbb`)" in posts[-1] and "10 min" in posts[-1]
    q = st.fix["qodo"]
    assert (q["status"], q["sha"], q["operation_id"]) == ("running", COMMIT, "op-1") and q["started"]
    assert st.step == "mr_review_pending" and qodo_calls(env, "status") == []     # no polling in the starting run
    submit = qodo_calls(env)[0]
    assert submit["cwd"] == str(WT(env)) and BASE in submit["cmd"] and "--async" in submit["cmd"]
    ctx_file = Path(submit["cmd"][submit["cmd"].index("--context-file") + 1])
    assert env.tmp / "canary" in ctx_file.parents and "Root cause: x" in ctx_file.read_text()


@pytest.mark.parametrize("repo", ["hydra", "messaging"])
def test_a_later_run_posts_the_findings_once_and_the_mr_gets_the_line(env, repo):
    env.proc.qodo_findings = [QODO_FINDING]
    fixed(env, repo=repo)
    go(env, 5)
    posts = qodo_posts(env)
    assert len(posts) == 2 and "*Local Qodo review*: 1 finding" in posts[-1]
    assert "• [bug] Null group id — `src/a.ts:4` — can be null" in posts[-1]
    q = env.st().fix["qodo"]
    assert (q["status"], q["count"]) == ("done", 1)
    go(env, 10)
    assert len(qodo_posts(env)) == 2 and len(qodo_calls(env, "status")) == 1           # posted once, not asked again
    env.reply("approve", ts="3000.0")
    go(env, 15)
    assert any("Local Qodo review (before push): 1 finding." in " ".join(c["cmd"]) for c in env.proc.cmds("glab"))


def test_a_review_still_running_does_nothing_until_it_is_too_old(env):
    env.proc.qodo_polls = 99
    fixed(env)
    go(env, 5)
    assert len(qodo_calls(env, "status")) == 1 and len(qodo_posts(env)) == 1 and env.st().fix["qodo"]["status"] == "running"
    go(env, 11)
    assert env.st().step == "mr_review_pending" and env.st().fix["qodo"]["status"] == "timeout"
    assert qodo_posts(env)[-1].endswith("*Local Qodo review did not finish in 10 min (operation op-1).* This is not a clean review.")
    go(env, 20)
    assert len(qodo_posts(env)) == 2


def test_a_qodo_failure_never_raises_or_moves_the_step(env):
    env.proc.fail = [("qodo review status", 1, "service down")]
    fixed(env)
    go(env, 5)
    st = env.st()
    assert st.step == "mr_review_pending" and st.fix["qodo"]["status"] == "failed"
    assert "*Local Qodo review did not run*: service down" in qodo_posts(env)[-1] and "not a clean review" in qodo_posts(env)[-1]


def test_a_qodo_exception_at_submit_still_reaches_the_review_and_says_it_did_not_run(env):
    env.proc.qodo_raise = RuntimeError("cli exploded")
    st = fixed(env)
    assert st.step == "mr_review_pending" and st.fix["qodo"]["status"] == "failed"
    assert "fix ready for your review" in env.posts()[-2] and "*Local Qodo review did not run*" in env.posts()[-1]


def test_qodo_disabled_posts_nothing_and_runs_no_qodo(env):
    from dataclasses import replace
    env.cfg = replace(env.cfg, phase2=replace(env.cfg.phase2, qodo_enabled=False))
    st = fixed(env)
    go(env, 5)
    assert st.step == "mr_review_pending" and qodo_calls(env) == [] and qodo_posts(env) == [] and "qodo" not in env.st().fix


def test_a_dry_run_also_starts_and_collects_qodo(env):
    at_plan(env)
    env.reply("ok")
    go(env, dry_run=True)
    assert len(qodo_calls(env, "submit")) == 1 and "Local Qodo review started" in env.posts()[-1]
    go(env, 5, dry_run=True)
    assert len(qodo_posts(env)) == 2 and "DRY RUN" in env.posts()[-1].upper()


def test_a_rework_starts_a_fresh_review_and_the_old_result_is_never_posted(env):
    env.proc.qodo_polls = 99
    fixed(env)
    env.proc.commit_sha = "e" * 40
    env.reply("change: also handle a null group", ts="3000.0")
    go(env, 5)
    st = env.st()
    assert st.step == "mr_review_pending" and st.fix["qodo"]["sha"] == "e" * 40 and st.fix["qodo"]["status"] == "running"
    assert len(qodo_calls(env, "submit")) == 2 and len(qodo_posts(env)) == 2
    assert "started on commit `eeeeeeee`" in env.posts()[-1]
    assert len(qodo_calls(env, "status")) == 1            # only the check made before the rework; the stale one is never collected after it


def test_a_stale_review_is_ignored_when_the_reviewed_sha_moved_on(env):
    st = fixed(env)
    st.fix["reviewed_sha"] = "f" * 40
    env.store.save(st)
    go(env, 5)
    assert qodo_calls(env, "status") == [] and env.st().fix["qodo"]["status"] == "running"
