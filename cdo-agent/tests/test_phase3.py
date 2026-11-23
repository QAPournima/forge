import json
import subprocess
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from cdo_agent.config import ValidationSettings
from cdo_agent.runner import Ctx, run_once
from cdo_agent.state import StateStore, TicketState
from tests.test_runner import NOW, FakeClaude, FakeJira, FakeSlack, _seed

HYDRA = {"path": "example/group/app", "preview_marker": "Airbot Preview",
         "preview_hosts": (r"^[a-z0-9-]+--preview\.example\.com$",),
         "staging_job": "deploy-aw-web-staging: [/storefront]", "staging_url": "https://app.example.com"}
MESSAGING = {"path": "example/group/service", "preview_marker": None, "preview_hosts": (),
             "staging_job": "deploy-staging: [us-west-2, pdx]", "staging_url": ""}


class FakeGitlab:
    def __init__(self):
        self.mr = {"iid": 7, "web_url": "https://ci.example.com/mr/7", "state": "opened", "sha": "abc",
                   "merge_commit_sha": None, "head_pipeline": {"status": "running"},
                   "title": "fix: [MES-1] x", "source_branch": "fix/MES-1"}
        self.notes = []
        self.staging = "running"

    def __call__(self, path):
        if "/merge_requests?" in path:
            return [{"iid": 7, "title": self.mr["title"], "source_branch": self.mr["source_branch"]}]
        if path.endswith("/merge_requests/7"):
            return self.mr
        if "/notes" in path:
            return self.notes
        if "/pipelines?sha=" in path:
            return [{"id": 5}]
        if "/pipelines/5/jobs" in path:
            return [{"name": "deploy-aw-web-staging: [/storefront]", "status": self.staging},
                    {"name": "deploy-staging: [us-west-2, pdx]", "status": self.staging}]
        raise AssertionError(path)


class FakeProc:
    def __init__(self, passed=True, verdict_passed=None):
        self.passed, self.calls, self.envs = passed, [], []
        self.verdict_passed = passed if verdict_passed is None else verdict_passed

    def __call__(self, cmd, cwd=None, env=None, capture_output=True, text=True, timeout=None):
        self.calls.append(cmd)
        joined = " ".join(map(str, cmd))
        if "post_validation.py" in joined:
            results = Path(cmd[2])
            (results.parent / "jira_comment_preview.md").write_text(
                ("# Validation PASSED ✅" if self.verdict_passed else "# Validation FAILED ❌") + "\nAC table")
            out = "Posted: https://jira.example/browse/MES-1?focusedCommentId=42" if cmd[-1] == "--post" else ""
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
        self.envs.append(env)
        out_dir = Path(env["CANARY_OUT_DIR"])
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "results.json").write_text(json.dumps(self.results(env)))
        return subprocess.CompletedProcess(cmd, 0 if self.passed else 1, stdout="done", stderr="")


    def results(self, env):
        """What the real canary writes: the target it was given."""
        return {"ticket_key": "MES-1", "stage": env["CANARY_STAGE"], "build": env["CANARY_BUILD"]}


def _cfg(cfg, **attention):
    v = ValidationSettings(canary_root=Path("/canary"), projects={"hydra": HYDRA, "messaging": MESSAGING},
                           max_wait_hours=48, check_timeout_minutes=15)
    return replace(cfg, validation=v, attention={"jira_comment": "always_ask", **attention})


def _ctx(cfg, store, gl, proc, slack=None, now=NOW, dry_run=False):
    c = Ctx(cfg=cfg, store=store, jira=FakeJira(), slack=slack or FakeSlack(), claude=FakeClaude(), now=now,
            dry_run=dry_run)
    c.gitlab_api, c.run_proc = gl, proc
    return c


def _watched(store, check="frontend:tmp/checks/a.py", repo="hydra"):
    st = TicketState("MES-1", step="watching")
    st.watch = {"since": NOW.isoformat(), "check": check, "repo": repo, "mr": None, "told": [], "runs": {},
                "failed": False}
    store.save(st)


def test_full_hydra_path_preview_then_staging_with_approvals(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(), FakeSlack()
    _seed(store)
    _watched(store)
    c = _cfg(cfg)
    run_once(_ctx(c, store, gl, proc, slack))
    assert store.load("MES-1").step == "waiting_preview"
    gl.mr["head_pipeline"] = {"status": "success"}
    gl.notes = [{"body": "🤖 Airbot Preview\n- https://fix-mes-1--preview.example.com"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    st = store.load("MES-1")
    assert st.step == "preview_review"
    env_call = [x for x in proc.calls if "tmp/checks/a.py" in " ".join(map(str, x))]
    assert env_call and any("Validation PASSED" in p[1] for p in slack.posts)
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    st = store.load("MES-1")
    assert st.step == "waiting_staging" and any(x[-1] == "--post" for x in proc.calls)
    assert 'APPROVED-POST MES-1 preview' in (cfg.state_dir / "MES-1" / "validation" / "preview" / "progress.md").read_text()
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=90)))
    assert store.load("MES-1").step == "staging_review"


def test_messaging_skips_preview(cfg):
    store, gl, proc = StateStore(cfg.state_dir), FakeGitlab(), FakeProc()
    _seed(store)
    _watched(store, check="backend:mes_1_webhook", repo="messaging")
    run_once(_ctx(_cfg(cfg), store, gl, proc))
    assert store.load("MES-1").step == "waiting_staging"


def test_untrusted_preview_host_never_runs_the_check(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(), FakeSlack()
    _seed(store)
    _watched(store)
    gl.mr["head_pipeline"] = {"status": "success"}
    gl.notes = [{"body": "🤖 Airbot Preview\n- https://evil.example.com/login"}]
    run_once(_ctx(_cfg(cfg), store, gl, proc, slack))
    run_once(_ctx(_cfg(cfg), store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    assert not [x for x in proc.calls if "tmp/checks" in " ".join(map(str, x))]
    assert sum("not on the trusted list" in p[1] for p in slack.posts) == 1
    assert not any("evil.example.com" in p[1] for p in slack.posts)


def test_no_check_asks_once_then_check_reply_is_used(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(), FakeSlack()
    _seed(store)
    _watched(store, check=None, repo=None)
    run_once(_ctx(_cfg(cfg), store, gl, proc, slack))
    run_once(_ctx(_cfg(cfg), store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    assert len([p for p in slack.posts if "check:" in p[1]]) == 1
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "check: backend:mes_1_webhook"}]
    run_once(_ctx(_cfg(cfg), store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    st = store.load("MES-1")
    assert st.watch["check"] == "backend:mes_1_webhook" and st.step in ("waiting_preview", "waiting_staging")


def test_a_failed_run_is_never_posted_even_on_approve_or_auto_settings(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(passed=False), FakeSlack()
    _seed(store)
    _watched(store, check="backend:mes_1_webhook", repo="messaging")
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    c = _cfg(cfg, validation_report="just_tell_me")
    run_once(_ctx(c, store, gl, proc, slack))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    assert store.load("MES-1").step == "staging_review"
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    assert not any(x[-1] == "--post" for x in proc.calls)
    assert any("nothing to post" in p[1] for p in slack.posts)


def test_dry_run_never_posts(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(), FakeSlack()
    _seed(store)
    _watched(store, check="backend:mes_1_webhook", repo="messaging")
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    c = _cfg(cfg)
    run_once(_ctx(c, store, gl, proc, slack, dry_run=True))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30), dry_run=True))
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60), dry_run=True))
    assert not any(x[-1] == "--post" for x in proc.calls)
    assert store.load("MES-1").step == "validated"


def test_just_tell_me_posts_a_passing_report_on_its_own(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(), FakeSlack()
    _seed(store)
    _watched(store, check="backend:mes_1_webhook", repo="messaging")
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    c = _cfg(cfg, validation_report="just_tell_me")
    run_once(_ctx(c, store, gl, proc, slack))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    assert any(x[-1] == "--post" for x in proc.calls) and store.load("MES-1").step == "validated"


def test_invalid_check_reply_gets_an_error_note_and_a_corrected_reply_is_handled(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(), FakeSlack()
    _seed(store)
    _watched(store, check=None, repo=None)
    c = _cfg(cfg)
    run_once(_ctx(c, store, gl, proc, slack))
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "check: nonsense"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=40)))
    assert store.load("MES-1").step == "watching" and store.load("MES-1").watch["check"] is None
    assert len([p for p in slack.posts if "frontend:<path.py>" in p[1] and "nonsense" in p[1]]) == 1
    slack.thread_replies.append({"ts": "99999.5", "user": "U1", "text": "check: backend:mes_1_webhook"})
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    assert store.load("MES-1").watch["check"] == "backend:mes_1_webhook"


# --- fix round 1 ---------------------------------------------------------------------------------------------

PREVIEW = "https://fix-mes-1--preview.example.com"


def _checks(proc):
    return [x for x in proc.calls if "tmp/checks" in " ".join(map(str, x))]


def _posts(proc):
    return [x for x in proc.calls if x[-1] == "--post"]


def _to_preview_review(cfg, slack=None, proc=None, **attention):
    store, gl = StateStore(cfg.state_dir), FakeGitlab()
    proc, slack = proc or FakeProc(), slack or FakeSlack()
    _seed(store)
    _watched(store)
    c = _cfg(cfg, **attention)
    run_once(_ctx(c, store, gl, proc, slack))
    gl.mr["head_pipeline"] = {"status": "success"}
    gl.notes = [{"body": f"🤖 Airbot Preview\n- {PREVIEW}"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    assert store.load("MES-1").step == "preview_review"
    return store, gl, proc, slack, c


def _messaging_at_staging(cfg, slack=None, proc=None, **attention):
    store, gl = StateStore(cfg.state_dir), FakeGitlab()
    proc, slack = proc or FakeProc(), slack or FakeSlack()
    _seed(store)
    _watched(store, check="backend:mes_1_webhook", repo="messaging")
    return store, gl, proc, slack, _cfg(cfg, **attention)


def _reassign(jira):
    jira.issues["MES-1"] = {"key": "MES-1", "fields": {"summary": "s", "assignee": {"accountId": "someone"},
                                                           "status": {"name": "In Progress"}}}


def _ctx_j(c, store, gl, proc, slack, jira, **kw):
    ctx = _ctx(c, store, gl, proc, slack, **kw)
    ctx.jira = jira
    return ctx


def test_preview_rerun_reuses_the_stored_trusted_url(cfg):
    store, gl, proc, slack, c = _to_preview_review(cfg)
    assert store.load("MES-1").watch["preview_url"] == PREVIEW
    gl.notes = [{"body": "🤖 Airbot Preview\n- https://evil.example.com/login"}]
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "change: rerun"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    assert len(_checks(proc)) == 2
    assert proc.envs[-1]["CANARY_BASE_URL"] == PREVIEW


def test_preview_rerun_without_a_trusted_url_never_runs_the_check(cfg):
    store, gl, proc, slack, c = _to_preview_review(cfg)
    st = store.load("MES-1")
    st.watch.pop("preview_url", None)  # e.g. state written before the URL was stored
    store.save(st)
    gl.notes = [{"body": "🤖 Airbot Preview\n- https://evil.example.com/login"}]
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "change: rerun"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    slack.thread_replies.append({"ts": "99999.5", "user": "U1", "text": "change: rerun"})
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=70)))
    assert len(_checks(proc)) == 1
    assert store.load("MES-1").step == "preview_review"
    assert len([p for p in slack.posts if "trusted staging web app" in p[1]]) == 2


def test_reassigned_ticket_is_never_posted(cfg):
    store, gl, proc, slack, c = _to_preview_review(cfg)
    jira = FakeJira()
    _reassign(jira)
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "approve"}]
    run_once(_ctx_j(c, store, gl, proc, slack, jira, now=NOW + timedelta(minutes=60)))
    assert not _posts(proc)
    assert store.load("MES-1").step == "needs_you"
    assert any("assigned to someone else" in p[1] for p in slack.posts)


def test_reassigned_ticket_never_runs_the_check(cfg):
    store, gl, proc, slack, c = _messaging_at_staging(cfg)
    jira = FakeJira()
    _reassign(jira)
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    run_once(_ctx_j(c, store, gl, proc, slack, jira))
    run_once(_ctx_j(c, store, gl, proc, slack, jira, now=NOW + timedelta(minutes=30)))
    assert not [x for x in proc.calls if "checks.mes_1_webhook" in x]
    assert store.load("MES-1").step == "needs_you"
    assert any("assigned to someone else" in p[1] for p in slack.posts)


class FlakySlack(FakeSlack):
    def __init__(self, fail_on):
        super().__init__()
        self.fail_on = fail_on

    def post_dm(self, channel, text, thread_ts=None):
        if self.fail_on and self.fail_on in text:
            self.fail_on = None
            raise RuntimeError("slack down")
        return super().post_dm(channel, text, thread_ts)


def test_post_is_not_repeated_when_the_slack_confirmation_failed(cfg):
    slack = FlakySlack("Posted the")
    store, gl, proc, slack, c = _to_preview_review(cfg, slack=slack)
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    st = store.load("MES-1")
    assert st.watch["posted"]["preview"] == st.watch["runs"]["preview"]
    slack.thread_replies.append({"ts": "99999.5", "user": "U1", "text": "approve"})
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=70)))
    assert len(_posts(proc)) == 1
    assert store.load("MES-1").step == "waiting_staging"
    assert any("already" in p[1] and "Jira" in p[1] for p in slack.posts)


def test_closed_mr_while_waiting_for_preview_goes_back_to_watching(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(), FakeSlack()
    _seed(store)
    _watched(store)
    c = _cfg(cfg)
    run_once(_ctx(c, store, gl, proc, slack))
    gl.mr["state"] = "closed"
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    st = store.load("MES-1")
    assert st.step == "watching" and st.watch["mr"] is None
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=40)))
    assert store.load("MES-1").step == "watching"  # the closed MR is not picked up again
    assert len([p for p in slack.posts if "closed" in p[1]]) == 1
    assert len([p for p in slack.posts if "Found the fix MR" in p[1]]) == 1
    gl.mr["state"] = "opened"
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=50)))
    assert store.load("MES-1").step == "waiting_preview"


def test_closed_mr_while_waiting_for_staging_goes_back_to_watching(cfg):
    store, gl, proc, slack, c = _messaging_at_staging(cfg)
    run_once(_ctx(c, store, gl, proc, slack))
    gl.mr["state"] = "closed"
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    st = store.load("MES-1")
    assert st.step == "watching" and st.watch["mr"] is None
    assert len([p for p in slack.posts if "closed" in p[1]]) == 1


def test_not_merged_within_max_wait_hours_tells_once(cfg):
    store, gl, proc, slack, c = _messaging_at_staging(cfg)
    run_once(_ctx(c, store, gl, proc, slack))
    assert store.load("MES-1").step == "waiting_staging"
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(hours=47)))
    assert not [p for p in slack.posts if "not merged" in p[1]]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(hours=49)))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(hours=50)))
    assert len([p for p in slack.posts if "not merged" in p[1]]) == 1
    assert store.load("MES-1").step == "waiting_staging"


def test_preview_wait_respects_max_wait_hours(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(), FakeSlack()
    _seed(store)
    _watched(store)
    c = _cfg(cfg)
    run_once(_ctx(c, store, gl, proc, slack))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(hours=47)))
    assert store.load("MES-1").step == "waiting_preview"
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(hours=49)))
    st = store.load("MES-1")
    assert st.step == "waiting_staging" and st.watch["stage_since"] == (NOW + timedelta(hours=49)).isoformat()


def test_just_tell_me_posts_a_failed_report_on_its_own(cfg):
    store, gl, proc, slack, c = _messaging_at_staging(cfg, proc=FakeProc(verdict_passed=False),
                                                      validation_report="just_tell_me")
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    run_once(_ctx(c, store, gl, proc, slack))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    assert len(_posts(proc)) == 1


def test_ask_when_unsure_still_waits_for_a_failed_report(cfg):
    store, gl, proc, slack, c = _messaging_at_staging(cfg, proc=FakeProc(verdict_passed=False),
                                                      validation_report="ask_when_unsure")
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    run_once(_ctx(c, store, gl, proc, slack))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    assert not _posts(proc)
    assert store.load("MES-1").step == "staging_review"


def test_auto_post_in_dry_run_posts_nothing(cfg):
    store, gl, proc, slack, c = _messaging_at_staging(cfg, validation_report="just_tell_me")
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    run_once(_ctx(c, store, gl, proc, slack, dry_run=True))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30), dry_run=True))
    assert not _posts(proc)
    assert store.load("MES-1").step == "validated"
    assert any("nothing was posted" in p[1] for p in slack.posts)


def test_skip_in_review_moves_to_the_next_stage(cfg):
    store, gl, proc, slack, c = _to_preview_review(cfg)
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "skip"}]
    later = NOW + timedelta(minutes=60)
    run_once(_ctx(c, store, gl, proc, slack, now=later))
    st = store.load("MES-1")
    assert st.step == "waiting_staging" and not _posts(proc)
    assert st.watch["stage_since"] == later.isoformat()


def test_approve_sent_before_a_rerun_does_not_count_for_the_new_run(cfg):
    store, gl, proc, slack, c = _to_preview_review(cfg)
    slack.thread_replies = [{"ts": "5000.0", "user": "U1", "text": "change: rerun"}]
    slack._n = 4000  # the agent's rerun messages come after the person's reply, as in Slack
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    assert len(_checks(proc)) == 2
    slack.thread_replies.append({"ts": "5000.5", "user": "U1", "text": "approve"})  # sent while the rerun ran
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=70)))
    assert not _posts(proc) and store.load("MES-1").step == "preview_review"


def test_auto_post_approval_line_names_the_setting(cfg):
    store, gl, proc, slack, c = _messaging_at_staging(cfg, validation_report="just_tell_me")
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    run_once(_ctx(c, store, gl, proc, slack))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    progress = (cfg.state_dir / "MES-1" / "validation" / "staging" / "progress.md").read_text()
    assert "-- setting just_tell_me (" in progress and "user said" not in progress


def test_old_unrecognised_reply_is_not_hinted_again_after_a_new_draft(cfg):
    store, gl, proc, slack, c = _to_preview_review(cfg)
    st = store.load("MES-1")
    st.gate1["hinted_ts"] = "100.0"
    st.gate1["last_seen_ts"] = "3000.0"
    store.save(st)
    slack.thread_replies = [{"ts": "2000.0", "user": "U1", "text": "hmm what is this"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    assert not [p for p in slack.posts if "I didn't act on that" in p[1]]


def test_rerun_after_merge_moves_to_staging(cfg):
    store, gl, proc, slack, c = _to_preview_review(cfg)
    gl.mr.update(state="merged", merge_commit_sha="m1")
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "change: rerun"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    assert len(_checks(proc)) == 1
    assert store.load("MES-1").step == "waiting_staging"
    assert any("merged" in p[1] and "staging" in p[1] for p in slack.posts[-2:])


def test_staging_failed_note_is_per_merge_sha(cfg):
    store, gl, proc, slack, c = _messaging_at_staging(cfg)
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "failed"
    run_once(_ctx(c, store, gl, proc, slack))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    gl.mr["merge_commit_sha"] = "m2"
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=40)))
    assert len([p for p in slack.posts if "staging deploy" in p[1] and "failed" in p[1]]) == 2


def test_unknown_repo_is_told_once(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(), FakeSlack()
    _seed(store)
    _watched(store, repo="nope")
    c = _cfg(cfg)
    run_once(_ctx(c, store, gl, proc, slack))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    assert len([p for p in slack.posts if "nope" in p[1]]) == 1
    assert store.load("MES-1").step == "watching"


def test_missing_project_raises_a_clear_error(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(), FakeSlack()
    _seed(store)
    _watched(store, repo="gone")
    st = store.load("MES-1")
    st.step, st.watch["project"] = "waiting_staging", "gone"
    st.watch["mr"] = {"iid": 7, "web_url": "u"}
    store.save(st)
    ctx = _ctx(_cfg(cfg), store, gl, proc, slack)
    run_once(ctx)
    assert store.load("MES-1").failures == 1
    assert any("gone" in m and "validation" in m for m in ctx.log)


# --- fix round 2 ---------------------------------------------------------------------------------------------

def test_preview_rerun_waits_for_a_green_pipeline_on_the_new_commit(cfg):
    store, gl, proc, slack, c = _to_preview_review(cfg)
    gl.mr.update(sha="newsha123456", head_pipeline={"status": "running"})
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "change: rerun"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    assert len(_checks(proc)) == 1
    assert store.load("MES-1").step == "waiting_preview"
    assert any("newsha12" in p[1] and "running" in p[1] and "green" in p[1] for p in slack.posts)
    gl.mr["head_pipeline"] = {"status": "success"}
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=70)))
    assert len(_checks(proc)) == 2 and store.load("MES-1").step == "preview_review"
    assert proc.envs[-1]["CANARY_BUILD"] == "newsha123456"


def test_closed_mr_resets_mr_scoped_state_and_notes(cfg):
    store, gl, proc, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeProc(), FakeSlack()
    _seed(store)
    _watched(store)
    c = _cfg(cfg)
    run_once(_ctx(c, store, gl, proc, slack))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(hours=49)))  # overdue: note + staging
    assert any("wasn't ready" in p[1] for p in slack.posts)
    st = store.load("MES-1")
    st.watch.update(preview_url=PREVIEW, failed=True, merged_seen="x", runs={"preview": "r"}, posted={"preview": "r"})
    store.save(st)
    gl.mr["state"] = "closed"
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(hours=50)))
    w = store.load("MES-1").watch
    assert store.load("MES-1").step == "watching" and w["mr"] is None
    for k in ("preview_url", "failed", "stage_since", "merged_seen"):
        assert not w.get(k), k
    assert not {"preview_wait", "preview_missed", "not_merged", "staging_wait", "no_trusted_preview", "no_mr"} & set(w["told"])
    assert w["runs"] == {"preview": "r"} and w["posted"] == {"preview": "r"}
    gl.mr["state"] = "opened"
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(hours=51)))
    assert store.load("MES-1").step == "waiting_preview"
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(hours=101)))
    assert len([p for p in slack.posts if "wasn't ready" in p[1]]) == 2


def test_already_sent_message_mentions_rerun(cfg):
    slack = FlakySlack("Posted the")
    store, gl, proc, slack, c = _to_preview_review(cfg, slack=slack)
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    slack.thread_replies.append({"ts": "99999.5", "user": "U1", "text": "approve"})
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=70)))
    assert any("already" in p[1] and "change: rerun" in p[1] for p in slack.posts)


# --- final review fixes ----------------------------------------------------------------------------------------

class DraftFailsOnce(FakeProc):
    drafted = 0

    def __call__(self, cmd, **kw):
        if "post_validation.py" in " ".join(map(str, cmd)) and cmd[-1] != "--post" and self.drafted == 0:
            self.drafted += 1
            self.calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="boom")
        return super().__call__(cmd, **kw)


def test_gate1_approve_is_never_reused_as_the_validation_approval(cfg):
    """Reviewer's probe: the draft fails, then the old Gate 1 `approve` must not post the validation report."""
    store, gl, slack = StateStore(cfg.state_dir), FakeGitlab(), FakeSlack()
    _seed(store)
    st = TicketState("MES-1", step="gate1_done", needs_code_fix=True)
    st.gate1 = {"channel": "D1", "ts": "100.0", "last_seen_ts": "110.0"}
    store.save(st)
    slack.thread_replies = [{"ts": "150.0", "user": "U1", "text": "approve"},
                            {"ts": "160.0", "user": "U1", "text": "check: backend:mes_1"}]
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    proc = DraftFailsOnce()
    c = replace(_cfg(cfg), validation=replace(_cfg(cfg).validation, auto_watch=True))
    run_once(_ctx(c, store, gl, proc, slack))
    assert store.load("MES-1").step == "watching"
    for minutes in (30, 60, 90):  # MR found (hydra), merged before its preview -> staging, run: draft fails
        run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=minutes)))
    st = store.load("MES-1")
    assert st.step == "staging_review" and st.watch["failed"] is True
    assert any("boom" in p[1] for p in slack.posts)  # the person is told why
    for i in range(4):
        run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=120 + 30 * i)))
    assert not _posts(proc)


def test_start_watch_ignores_every_earlier_reply(cfg):
    from cdo_agent.runner import _start_watch
    st = TicketState("MES-1", step="gate1_done")
    st.gate1 = {"channel": "D1", "ts": "100.0", "last_seen_ts": "110.0"}
    _start_watch(st, NOW)
    assert st.gate1["last_seen_ts"] == f"{NOW.timestamp():.6f}"


def test_a_failed_verdict_waits_for_approve_and_then_is_posted(cfg):
    store, gl, proc, slack, c = _messaging_at_staging(cfg, proc=FakeProc(verdict_passed=False))
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    run_once(_ctx(c, store, gl, proc, slack))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    st = store.load("MES-1")
    assert st.step == "staging_review" and st.watch["verdict"]["staging"] == "Validation FAILED ❌"
    head = [p[1] for p in slack.posts if "Validation report (staging)" in p[1]][0]
    assert "`approve`" in head and "change: rerun" in head
    assert not _posts(proc)
    slack.thread_replies = [{"ts": "99998.0", "user": "U1", "text": "hmm not sure"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=45)))
    assert any("I didn't act on that" in p[1] and "`approve` to post the report" in p[1] for p in slack.posts)
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    assert len(_posts(proc)) == 1


def test_post_refuses_a_report_that_is_not_passed(cfg):
    from cdo_agent import phase3
    store, gl, proc, slack, c = _to_preview_review(cfg)
    st = store.load("MES-1")
    st.watch["verdict"]["preview"] = "Validation PARTIAL ⚠️"
    phase3._post(_ctx(c, store, gl, proc, slack), st, "preview", approved_text="approve")
    assert not _posts(proc) and st.step == "preview_review"


def test_passed_verdict_with_heading_is_auto_posted(cfg):
    store, gl, proc, slack, c = _messaging_at_staging(cfg, validation_report="just_tell_me")
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    run_once(_ctx(c, store, gl, proc, slack))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    assert len(_posts(proc)) == 1 and store.load("MES-1").watch["verdict"]["staging"] == "Validation PASSED ✅"


class PostFails(FakeProc):
    def __call__(self, cmd, **kw):
        if cmd[-1] == "--post":
            self.calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="jira 500")
        return super().__call__(cmd, **kw)


def test_a_failed_post_is_told_in_the_thread_and_never_retried(cfg):
    store, gl, proc, slack, c = _to_preview_review(cfg, proc=PostFails())
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "approve"}]
    ctx = _ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60))
    run_once(ctx)
    st = store.load("MES-1")
    assert st.step == "preview_review" and st.failures == 0
    assert st.watch["posted"]["preview"] == st.watch["runs"]["preview"]
    msg = slack.posts[-1][1]
    assert "outcome is unknown" in msg and "Jira" in msg and "change: rerun" in msg
    slack.thread_replies.append({"ts": "99999.5", "user": "U1", "text": "approve"})
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=70)))
    assert len(_posts(proc)) == 1


class WrongTarget(FakeProc):
    def __init__(self, **over):
        super().__init__()
        self.over = over

    def results(self, env):
        return {**super().results(env), **self.over}


def test_results_for_another_stage_are_a_failed_run(cfg):
    store, gl, proc, slack, c = _messaging_at_staging(cfg, proc=WrongTarget(stage="preview"))
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    run_once(_ctx(c, store, gl, proc, slack))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    st = store.load("MES-1")
    assert st.step == "staging_review" and st.watch["failed"] is True
    assert any("ignored the target" in p[1] and "staging web app" in p[1] for p in slack.posts)
    assert not [x for x in proc.calls if "post_validation.py" in " ".join(map(str, x))]


def test_results_for_another_ticket_are_a_failed_run(cfg):
    store, gl, proc, slack, c = _messaging_at_staging(cfg, proc=WrongTarget(ticket_key="MES-9"))
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = "success"
    run_once(_ctx(c, store, gl, proc, slack))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    assert store.load("MES-1").watch["failed"] is True
    assert any("ignored the target" in p[1] and "ticket MES-9" in p[1] for p in slack.posts)


def test_preview_results_for_another_build_are_a_failed_run(cfg):
    store, gl, proc, slack, c = _to_preview_review(cfg, proc=WrongTarget(build="old"))
    assert store.load("MES-1").watch["failed"] is True
    assert any("ignored the target" in p[1] and "build old" in p[1] for p in slack.posts)


def test_preview_results_without_a_build_are_accepted(cfg):
    store, gl, proc, slack, c = _to_preview_review(cfg, proc=WrongTarget(build=""))
    assert store.load("MES-1").watch["failed"] is False


def _merged_staging_stalled(cfg, staging):
    store, gl, proc, slack, c = _messaging_at_staging(cfg)
    gl.mr.update(state="merged", merge_commit_sha="m1")
    gl.staging = staging
    run_once(_ctx(c, store, gl, proc, slack))
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    assert store.load("MES-1").step == "waiting_staging"
    return store, gl, proc, slack, c


def test_rerun_while_waiting_for_staging_runs_the_check_now(cfg):
    store, gl, proc, slack, c = _merged_staging_stalled(cfg, "failed")
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "change: rerun"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=60)))
    assert [x for x in proc.calls if "checks.mes_1_webhook" in x]
    assert store.load("MES-1").step == "staging_review"


def test_rerun_while_waiting_for_staging_keeps_the_owner_check(cfg):
    store, gl, proc, slack, c = _merged_staging_stalled(cfg, "failed")
    jira = FakeJira()
    _reassign(jira)
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "change: rerun"}]
    run_once(_ctx_j(c, store, gl, proc, slack, jira, now=NOW + timedelta(minutes=60)))
    assert not [x for x in proc.calls if "checks.mes_1_webhook" in x]
    assert store.load("MES-1").step == "needs_you"


def test_rerun_before_the_merge_does_not_run_on_staging(cfg):
    store, gl, proc, slack, c = _messaging_at_staging(cfg)
    run_once(_ctx(c, store, gl, proc, slack))
    slack.thread_replies = [{"ts": "99999.0", "user": "U1", "text": "change: rerun"}]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(minutes=30)))
    assert not [x for x in proc.calls if "checks.mes_1_webhook" in x]
    assert store.load("MES-1").step == "waiting_staging"
    assert any("not merged" in p[1] for p in slack.posts)


def test_canceled_staging_deploy_keeps_waiting(cfg):
    store, gl, proc, slack, c = _merged_staging_stalled(cfg, "canceled")
    assert not [p for p in slack.posts if "staging deploy" in p[1] and "failed" in p[1]]
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(hours=49)))
    assert store.load("MES-1").step == "waiting_staging"
    assert any("hasn't deployed" in p[1] for p in slack.posts)
    gl.staging = "success"
    run_once(_ctx(c, store, gl, proc, slack, now=NOW + timedelta(hours=50)))
    assert store.load("MES-1").step == "staging_review"
