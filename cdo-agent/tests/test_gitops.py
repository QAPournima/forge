import json
import subprocess
from pathlib import Path

import pytest

from cdo_agent import gitops
from cdo_agent.config import GUARDED_DEFAULT, TEST_GLOBS_DEFAULT
from tests.fake_proc import BASE, COMMIT, FakeProc, done

pytestmark = pytest.mark.usefixtures("no_real_procs")

TEST_ONE = ("pnpm", "--filter", "aw-web", "exec", "vitest", "run", "{files}")


@pytest.fixture
def env(tmp_path):
    repo = tmp_path / "repos" / "hydra"
    repo.mkdir(parents=True)
    path = gitops.worktree_path(tmp_path / "repos", "hydra", "MES-1")
    return repo, path, FakeProc()


def test_names_for_branch_and_worktree(tmp_path):
    assert gitops.branch_name("MES-1", "Fix: the *group* id (MES-1) is wrong!") == "fix/MES-1/fix-the-group-id-is-wrong"
    assert gitops.branch_name("MES-1", "!!!") == "fix/MES-1/fix"
    assert len(gitops.branch_name("MES-1", "word " * 50).split("/")[2]) <= 40
    assert gitops.worktree_path(tmp_path, "hydra", "MES-1") == tmp_path / "hydra-worktrees" / "cdo-MES-1"


def test_create_worktree_fetches_adds_from_origin_default_and_returns_base(env):
    repo, path, run = env
    base, created = gitops.create_worktree(run, repo, path, "fix/MES-1/x", "main")
    assert (base, created) == (BASE, True) and path.is_dir()
    assert run.texts()[0] == "git fetch origin"
    assert run.texts()[1] == f"git worktree add {path} -b fix/MES-1/x origin/main"
    assert run.calls[0]["cwd"] == str(repo)


def test_create_worktree_is_idempotent_when_the_folder_exists(env):
    repo, path, run = env
    path.mkdir(parents=True)
    base, created = gitops.create_worktree(run, repo, path, "fix/MES-1/x", "main")
    assert created is False and not run.find("worktree", "add") and not run.find("fetch")


def test_stage_changes_counts_new_untracked_files(env):
    repo, path, run = env
    run.numstat = [("src/new.test.ts", 30, 0), ("img.png", "-", "-"), ("src/a.ts", 2, 1)]
    changes = gitops.stage_changes(run, path, BASE)
    assert run.texts()[:2] == ["git add -A", f"git diff --cached --numstat --no-renames {BASE}"]
    assert [(c.path, c.lines) for c in changes] == [("src/new.test.ts", 30), ("img.png", 0), ("src/a.ts", 3)]


def ch(path, n=1):
    return gitops.Change(path, n, 0)


def test_size_guard_files_lines_and_guarded_paths():
    ok = [ch(f"src/f{i}.ts") for i in range(15)]
    assert gitops.size_problems(ok, max_files=15, max_lines=600, guarded=GUARDED_DEFAULT) == []
    keys = lambda cs: [k for k, _ in gitops.size_problems(cs, max_files=15, max_lines=600, guarded=GUARDED_DEFAULT)]
    assert keys(ok + [ch("src/g.ts")]) == ["size"]
    assert keys([ch("src/a.ts", 601)]) == ["size"]
    for guarded in (".gitlab-ci.yml", "pnpm-lock.yaml", "packages/x/yarn.lock", "db/migrations/001_add.sql",
                    "src/auth/token.ts", "src/permissions.ts", ".gitlab/ci/build.yml"):
        assert keys([ch(guarded)]) == [f"path:{guarded}"], guarded


def test_waived_problems_are_dropped_only_when_listed():
    cs = [ch("pnpm-lock.yaml"), ch("src/a.ts", 700)]
    got = gitops.size_problems(cs, max_files=15, max_lines=600, guarded=GUARDED_DEFAULT, waived=["size"])
    assert [k for k, _ in got] == ["path:pnpm-lock.yaml"]
    got = gitops.size_problems(cs, max_files=15, max_lines=600, guarded=GUARDED_DEFAULT,
                               waived=["size", "path:pnpm-lock.yaml"])
    assert got == []


def test_test_files_are_the_existing_changed_ones_matching_the_globs(tmp_path):
    (tmp_path / "src").mkdir()
    for n in ("a.test.ts", "b.ts", "c.spec.ts"):
        (tmp_path / "src" / n).write_text("x")
    cs = [ch("src/a.test.ts"), ch("src/b.ts"), ch("src/c.spec.ts"), ch("src/gone.test.ts")]
    assert gitops.test_files(cs, TEST_GLOBS_DEFAULT, tmp_path) == ["src/a.test.ts", "src/c.spec.ts"]


def proof(env, files=("src/a.test.ts",), install=("pnpm", "install", "--frozen-lockfile")):
    repo, path, run = env
    path.mkdir(parents=True, exist_ok=True)
    (path / "src").mkdir(exist_ok=True)
    for f in files:
        (path / f).write_text("test")
    return gitops.red_green(run, repo, path, "MES-1", BASE, list(files), TEST_ONE, install)


def test_red_green_runs_the_test_at_base_then_in_the_fix(env):
    repo, path, run = env
    p = proof(env)
    assert (p.ok, p.red_ok, p.green_ok, p.error) == (True, True, True, "")
    base = Path(str(path) + ".base")
    assert not base.exists()                                            # the temp worktree is gone
    texts = run.texts()
    assert f"git worktree add --detach {base} {BASE}" in texts
    runs = [c for c in run.calls if "vitest" in " ".join(c["cmd"])]
    assert [c["cwd"] for c in runs] == [str(base), str(path)]
    assert runs[0]["cmd"][-1] == "src/a.test.ts"                         # only the changed test files
    assert any(c["cmd"][:2] == ["pnpm", "install"] and c["cwd"] == str(base) for c in run.calls)
    assert "--force" not in " ".join(texts) and run.find("worktree", "prune")


def test_red_green_fails_when_the_test_passes_at_base(env):
    env[2].base_tests = (0, "Tests 3 passed")
    p = proof(env)
    assert p.ok is False and p.red_ok is False and p.green_ok is True and "pass without the fix" in p.error


def test_red_green_does_not_count_an_infra_error_as_red(env):
    env[2].base_tests = (1, "sh: vitest: command not found")
    p = proof(env)
    assert p.red_ok is False and "not a test failure" in p.error
    env[2].base_tests = (127, "ERR_PNPM_NO_IMPORTER_MANIFEST_FOUND")
    assert proof(env).red_ok is False


def test_red_green_fails_when_the_fix_does_not_pass(env):
    env[2].fix_tests = (1, "FAIL src/a.test.ts\nTests 1 failed")
    p = proof(env)
    assert p.red_ok is True and p.green_ok is False and "do not pass" in p.error and "FAIL" in p.green_out


def test_red_green_needs_a_test_file(env):
    repo, path, run = env
    path.mkdir(parents=True)
    p = gitops.red_green(run, repo, path, "MES-1", BASE, [], TEST_ONE, ())
    assert not p.red_ok and "no new or changed test file" in p.error and run.calls == []


def test_the_base_worktree_is_removed_even_when_the_install_fails(env):
    env[2].fail = [("pnpm install", 1, "ERR_PNPM_OUTDATED_LOCKFILE")]
    with pytest.raises(gitops.GitopsError, match="ERR_PNPM_OUTDATED_LOCKFILE"):
        proof(env)
    assert not Path(str(env[1]) + ".base").exists()


def test_commit_sets_husky_off_and_returns_the_new_sha(env):
    repo, path, run = env
    path.mkdir(parents=True)
    sha = gitops.commit(run, path, "MES-1: Fix the group id")
    assert sha == COMMIT
    c = run.find("git", "commit")[0]
    assert c["cmd"] == ["git", "commit", "-m", "MES-1: Fix the group id"] and c["env"]["HUSKY"] == "0"
    assert run.texts()[0] == "git add -A"


def test_commit_error_is_reported(env):
    env[2].fail = [("git commit", 1, "nothing to commit")]
    with pytest.raises(gitops.GitopsError, match="nothing to commit"):
        gitops.commit(env[2], env[1], "x")


def test_push_is_a_plain_push_of_the_branch_and_never_forced(env):
    repo, path, run = env
    path.mkdir(parents=True)
    assert gitops.push(run, path, "fix/MES-1/x", COMMIT) == "pushed"
    assert run.texts()[-1] == "git push origin fix/MES-1/x"
    run.assert_safe()


def test_push_refuses_a_remote_branch_that_is_not_ours_and_accepts_ours(env):
    repo, path, run = env
    path.mkdir(parents=True)
    run.remote["fix/MES-1/x"] = "d" * 40
    with pytest.raises(gitops.GitopsError, match="already exists on the remote"):
        gitops.push(run, path, "fix/MES-1/x", COMMIT)
    assert not run.find("git", "push")
    run.remote["fix/MES-1/x"] = COMMIT
    assert gitops.push(run, path, "fix/MES-1/x", COMMIT) == "already" and not run.find("git", "push")


@pytest.mark.parametrize("branch", ["--force", "-f", "+main", "a..b", "x y", ""])
def test_push_refuses_odd_branch_names(env, branch):
    env[1].mkdir(parents=True)
    with pytest.raises(gitops.GitopsError):
        gitops.push(env[2], env[1], branch, COMMIT)
    assert not env[2].find("git", "push")


def test_a_rejected_push_is_an_error(env):
    env[1].mkdir(parents=True)
    env[2].push_rc = 1
    with pytest.raises(gitops.GitopsError, match="rejected"):
        gitops.push(env[2], env[1], "fix/MES-1/x", COMMIT)


def test_create_mr_is_a_draft_with_an_encoded_project_and_a_draft_title(env):
    repo, path, run = env
    mr = gitops.create_mr(run, path, "example/group/app", "fix/MES-1/x", "main", "MES-1: Fix it", "Body\nline")
    cmd = run.find("glab")[0]["cmd"]
    assert cmd[:5] == ["glab", "api", "-X", "POST", "projects/qualityhub%2Fshared%2Fhydra/merge_requests"]
    fields = dict(a.split("=", 1) for a in cmd[5:] if "=" in a)
    assert fields["title"] == "Draft: MES-1: Fix it" and fields["source_branch"] == "fix/MES-1/x"
    assert fields["target_branch"] == "main" and fields["description"] == "Body\nline"
    assert "-F" in cmd and "draft=true" in cmd and ":id" not in " ".join(cmd)
    assert mr == {"iid": 7, "web_url": "https://ci.example.com/mr/7"}


def test_create_mr_does_not_double_the_draft_prefix(env):
    gitops.create_mr(env[2], env[1], "a/b", "s", "main", "Draft: MES-1: x", "d")
    assert "title=Draft: MES-1: x" in env[2].find("glab")[0]["cmd"]


def test_create_mr_refuses_to_call_it_done_when_gitlab_says_it_is_not_a_draft(env):
    env[2].mr = {"iid": 9, "web_url": "https://ci.example.com/mr/9", "draft": False}
    with pytest.raises(gitops.NotDraft) as e:
        gitops.create_mr(env[2], env[1], "a/b", "s", "main", "t", "d")
    assert e.value.mr == {"iid": 9, "web_url": "https://ci.example.com/mr/9"}


def test_create_mr_errors(env):
    env[2].fail = [("glab", 1, "403 Forbidden")]
    with pytest.raises(gitops.GitopsError, match="403"):
        gitops.create_mr(env[2], env[1], "a/b", "s", "main", "t", "d")


def test_remove_worktree_only_touches_cdo_worktrees_of_the_key(tmp_path):
    repo, run = tmp_path / "hydra", FakeProc()
    repo.mkdir()
    good = tmp_path / "hydra-worktrees" / "cdo-MES-1"
    good.mkdir(parents=True)
    (good / "dirty.txt").write_text("x")
    assert gitops.remove_worktree(run, repo, good, "MES-1") is True
    assert not good.exists() and run.find("worktree", "prune") and "--force" not in " ".join(run.texts())
    for bad in (repo, tmp_path / "hydra-worktrees" / "cdo-MES-2", tmp_path / "hydra-worktrees" / "other",
                tmp_path / "elsewhere" / "cdo-MES-1", tmp_path / "hydra-worktrees"):
        bad.mkdir(parents=True, exist_ok=True)
        with pytest.raises(gitops.GitopsError, match="not a Phase 2 worktree"):
            gitops.remove_worktree(run, repo, bad, "MES-1")
        assert bad.exists()


def test_remove_worktree_falls_back_to_deleting_the_folder(tmp_path):
    repo, run = tmp_path / "hydra", FakeProc()
    repo.mkdir()
    good = tmp_path / "hydra-worktrees" / "cdo-MES-1"
    good.mkdir(parents=True)
    run.fail = [("worktree remove", 128, "contains modified or untracked files")]
    assert gitops.remove_worktree(run, repo, good, "MES-1") is True and not good.exists()


def test_run_cmd_turns_timeouts_and_missing_programs_into_failures(tmp_path):
    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 5)

    def missing(cmd, **kw):
        raise FileNotFoundError(cmd[0])
    r = gitops.run_cmd(boom, tmp_path, ["pnpm", "test"], timeout=5)
    assert not r.ok and "timed out" in r.out
    r = gitops.run_cmd(missing, tmp_path, ["pnpm", "test"])
    assert not r.ok and "not found" in r.out
    assert gitops.run_cmd(FakeProc(), tmp_path, ["pnpm", "lint"]).ok


def test_install_error_is_raised_with_the_tail(env):
    env[2].fail = [("pnpm install", 1, "ERR_PNPM_FETCH_404")]
    with pytest.raises(gitops.GitopsError, match="ERR_PNPM_FETCH_404"):
        gitops.install(env[2], env[1], ("pnpm", "install"))
    gitops.install(env[2], env[1], ())     # nothing to install: fine


def test_staged_mentions_looks_in_names_and_content_case_insensitively(env):
    repo, path, run = env
    path.mkdir(parents=True)
    assert gitops.staged_mentions(run, path, BASE, "MES-4242") is False
    run.diff_text = "+ // see mes-4242\n"
    assert gitops.staged_mentions(run, path, BASE, "MES-4242") is True
    run.diff_text, run.numstat = "+ x\n", [("tests/MES-4242_spec.py", 1, 0)]
    assert gitops.staged_mentions(run, path, BASE, "MES-4242") is True


def test_has_staged_sees_uncommitted_staged_work(env):
    repo, path, run = env
    path.mkdir(parents=True)
    assert gitops.has_staged(run, path) is False
    gitops.git(run, path, "add", "-A")
    assert gitops.has_staged(run, path) is True
    gitops.commit(run, path, "x")
    assert gitops.has_staged(run, path) is False
