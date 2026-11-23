import json
import subprocess
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from cdo_agent import runner
from cdo_agent.claude_call import ClaudeResult
from cdo_agent.config import ValidationSettings
from cdo_agent.runner import Ctx, run_once
from cdo_agent.state import StateStore, TicketState
from tests.test_runner import NOW, FakeClaude, FakeJira, FakeSlack, _seed

LINK = "https://chat.example.com/archives/C0123ABC/p1759830000123456"
MR = "https://ci.example.com/example/group/app/-/merge_requests/7"


class TaskClaude(FakeClaude):
    """Plans and works like the real task sessions: writes plan.md / draft_reply.md / oneoff/check.py + result.json."""

    def __init__(self, kind="test", checks=("frontend:tests/group_live.py",), oneoff=False, mrs=(), source_text=""):
        super().__init__()
        self.kind, self.checks, self.oneoff, self.mrs, self.source_text = kind, list(checks), oneoff, list(mrs), source_text
        self.script = "print('one-off group check')\n"

    def __call__(self, prompt, model, **kw):
        if prompt.startswith(("REWRITE", "WRITE UP")):    # the tool-less text calls: the answer is the new draft
            self.calls.append({"model": model, "effort": kw.get("effort"), "cwd": kw["cwd"], "prompt": prompt,
                               "allowed_tools": tuple(kw.get("allowed_tools", ())),
                               "disallowed_tools": tuple(kw.get("disallowed_tools", ())), "add_dirs": kw.get("add_dirs")})
            if prompt.startswith("REWRITE"):
                return ClaudeResult("Shorter: groups work.", 0.05)
            return ClaudeResult("Group messaging works on staging.\n## What's happening\nAll good.", 0.2)
        if not prompt.startswith(("PLAN TASK", "DO TASK")):
            return super().__call__(prompt, model, **kw)
        cwd = kw["cwd"]
        self.calls.append({"model": model, "effort": kw.get("effort"), "cwd": cwd, "prompt": prompt,
                           "allowed_tools": tuple(kw.get("allowed_tools", ())),
                           "disallowed_tools": tuple(kw.get("disallowed_tools", ())), "add_dirs": kw.get("add_dirs")})
        if prompt.startswith("PLAN TASK"):
            (cwd / "plan.md").write_text("Run the group check on staging and look at Datadog for group sends.")
            (cwd / "result.json").write_text(json.dumps(
                {"status": "plan", "kind": self.kind, "summary": "Group messaging health", "checks": self.checks,
                 "oneoff": self.oneoff, "mrs": self.mrs, "source_text": self.source_text}))
            return ClaudeResult("done", 0.5)
        (cwd / "findings.md").write_text("findings")
        if "ONE-OFF CHECK ALLOWED" in prompt and self.oneoff:
            (cwd / "oneoff").mkdir(exist_ok=True)
            (cwd / "oneoff" / "check.py").write_text(self.script)
            (cwd / "result.json").write_text(json.dumps({"status": "needs_oneoff", "why": "no group check"}))
            return ClaudeResult("done", 1.0)
        reworked = "asked for this change" in prompt
        (cwd / "draft_reply.md").write_text("Shorter: groups work." if reworked else
                                            "Group messaging works on staging.\n## What's happening\nAll good.")
        (cwd / "result.json").write_text(json.dumps({"status": "done", "confidence": "high"}))
        return ClaudeResult("done", 1.0)


class CanaryRun:
    """The canary check subprocess: writes results.json where it was told to."""

    def __init__(self, code=0):
        self.code, self.calls = code, []

    def __call__(self, cmd, cwd=None, env=None, capture_output=True, text=True, timeout=None):
        self.calls.append({"cmd": [str(c) for c in cmd], "cwd": cwd, "env": env})
        out = Path(env["CANARY_OUT_DIR"])
        out.mkdir(parents=True, exist_ok=True)
        (out / "results.json").write_text(json.dumps({"passed": self.code == 0, "stage": env["CANARY_STAGE"]}))
        return subprocess.CompletedProcess(cmd, self.code, stdout="group check ran", stderr="")


def _cfg(cfg, tmp_path):
    v = ValidationSettings(canary_root=tmp_path / "canary", projects={}, check_timeout_minutes=15)
    (tmp_path / "canary" / "tests").mkdir(parents=True, exist_ok=True)
    (tmp_path / "canary" / "tests" / "group_live.py").write_text("print('group check')\n")
    return replace(cfg, review_channel_id="C0REVIEW", validation=v)


def _ctx(cfg, store, slack, claude, proc=None, gl=None, now=NOW, dry_run=False):
    c = Ctx(cfg=cfg, store=store, jira=FakeJira(), slack=slack, claude=claude, now=now, dry_run=dry_run)
    c.run_proc = proc or CanaryRun()
    if gl is not None:
        c.gitlab_api = gl
    return c


def _seed_task_channel(store):
    _seed(store)
    meta = store.read_meta()
    meta["control_read_ts"] = "1000.0"
    store.write_meta(meta)


def _post_task(slack, text="task: Group messaging not looking too healthy, could you do some manual tests?",
               ts="1001.0"):
    slack.channel_messages = getattr(slack, "channel_messages", []) + [{"ts": ts, "user": "U1", "text": text}]


class TaskSlack(FakeSlack):
    """FakeSlack with one clock for posts and replies, so every new message has a later ts, like real Slack."""

    def __init__(self):
        super().__init__()
        self.clock = 2000
        self.fail_on = []  # a post containing one of these fails once, like a Slack outage mid-step

    def tick(self) -> str:
        self.clock += 1
        return f"{self.clock}.0"

    def post_dm(self, channel, text, thread_ts=None):
        hit = next((s for s in self.fail_on if s in text), None)
        if hit is not None:
            self.fail_on.remove(hit)
            raise RuntimeError("slack post failed")
        self.posts.append((channel, text, thread_ts))
        return "D1", self.tick()


def _reply(slack, text):
    ts = slack.tick()
    slack.thread_replies = slack.thread_replies + [{"ts": ts, "user": "U1", "text": text}]
    return ts


# --- Task 5: intake from the review channel, status, stop ---

def test_a_task_message_starts_a_task_with_its_own_thread(cfg, tmp_path):
    store, slack = StateStore(cfg.state_dir), TaskSlack()
    _seed_task_channel(store)
    _post_task(slack, f"task: <{LINK}> can you look?")
    c = _cfg(cfg, tmp_path)
    run_once(_ctx(c, store, slack, TaskClaude()))
    st = store.load("T-20261006-1")
    assert st.source == "task" and st.source_link == LINK and st.task["ask"] == f"<{LINK}> can you look?"
    assert st.gate1["channel"] == "C0REVIEW" and st.gate1["ts"] == "1001.0"
    ack = [p for p in slack.posts if "Got it" in p[1]][0]
    assert ack[0] == "C0REVIEW" and ack[2] == "1001.0"   # in the task's own thread


def test_only_my_top_level_task_messages_start_tasks_and_once(cfg, tmp_path):
    store, slack = StateStore(cfg.state_dir), TaskSlack()
    _seed_task_channel(store)
    slack.channel_messages = [{"ts": "1001.0", "user": "U2", "text": "task: someone else"},
                              {"ts": "1002.0", "user": "U1", "thread_ts": "900.0", "text": "task: in a thread"},
                              {"ts": "1003.0", "user": "U1", "text": "Task : first"}]
    c = _cfg(cfg, tmp_path)
    run_once(_ctx(c, store, slack, TaskClaude()))
    meta = store.read_meta(); meta["control_read_ts"] = "1000.0"; store.write_meta(meta)   # the same window again
    run_once(_ctx(c, store, slack, TaskClaude(), now=NOW + timedelta(minutes=30)))
    assert [k for k in store.keys() if k.startswith("T-")] == ["T-20261006-1"]
    assert store.load("T-20261006-1").task["ask"] == "first"


def test_a_data_change_task_is_skipped_before_any_claude_call(cfg, tmp_path):
    store, slack, claude = StateStore(cfg.state_dir), TaskSlack(), TaskClaude()
    _seed_task_channel(store)
    _post_task(slack, "task: can you delete the messages for this customer?")
    run_once(_ctx(_cfg(cfg, tmp_path), store, slack, claude))
    assert store.load("T-20261006-1").step == "task_skipped" and claude.calls == []
    assert any("Only a human handles that, so I've skipped it." in p[1] and p[2] == "1001.0" for p in slack.posts)
    assert not any("the bot never does" in p[1] for p in slack.posts)


def test_a_task_posted_while_stopped_is_planned_right_away(cfg, tmp_path):
    store, slack, claude = StateStore(cfg.state_dir), TaskSlack(), TaskClaude()
    _seed_task_channel(store)
    meta = store.read_meta(); meta["paused"] = True; store.write_meta(meta)
    _post_task(slack)
    run_once(_ctx(_cfg(cfg, tmp_path), store, slack, claude))
    assert store.load("T-20261006-1").step == "task_plan_review" and claude.calls[0]["prompt"].startswith("PLAN TASK")
    assert not any("resume CDO" in p[1] for p in slack.posts if p[2] == "1001.0")


def test_stop_cdo_does_not_freeze_a_task_but_freezes_a_ticket(cfg, tmp_path):
    store, slack, claude, proc = StateStore(cfg.state_dir), TaskSlack(), TaskClaude(), CanaryRun()
    _seed_task_channel(store)
    st = TicketState("T-20261006-1", step="task_working", source="task", summary="x")
    st.task = {"ask": "test groups", "kind": "test", "checks": ["frontend:tests/group_live.py"]}
    st.gate1 = {"channel": "C0REVIEW", "ts": "999.0", "last_seen_ts": "999.0"}
    store.save(st)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))
    slack.channel_messages = [{"ts": "1001.0", "user": "U1", "text": "stop CDO"}]
    run_once(_ctx(_cfg(cfg, tmp_path), store, slack, claude, proc))
    assert store.load("MES-1").step == "classified"                       # autonomous work is frozen
    assert store.load("T-20261006-1").step == "task_drafted"              # the asked task kept going
    assert "Direct asks" in [p for p in slack.posts if p[2] == "1001.0"][0][1]


def test_status_lists_open_tasks_with_their_summary(cfg, tmp_path):
    store = StateStore(cfg.state_dir)
    _seed_task_channel(store)
    store.save(TicketState("T-20261006-1", step="task_plan_review", source="task", summary="Group messaging health"))
    store.save(TicketState("T-20261006-2", step="task_closed", source="task", summary="old"))
    text = runner._status_text(_ctx(_cfg(cfg, tmp_path), store, TaskSlack(), TaskClaude()), store.read_meta())
    assert "T-20261006-1: task_plan_review — Group messaging health" in text and "T-20261006-2" not in text


def test_untracked_slack_requests_offer_a_look_reply(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    meta = store.read_meta(); meta["last_slack_read_at"] = (NOW - timedelta(hours=3)).isoformat(); store.write_meta(meta)
    items = [{"channel": "C1", "ts": "2.0", "jira_key": None, "summary": "please check sms", "permalink": "https://p"}]
    slack = FakeSlack()
    run_once(Ctx(cfg=cfg, store=store, jira=FakeJira(), slack=slack, claude=FakeClaude(slack=json.dumps(items)),
                 now=NOW, dry_run=False))
    note = [p[1] for p in slack.posts if "please check sms" in p[1]][0]
    assert note.endswith("Reply `look` in this thread and I'll investigate it (comment only, after your approve).")


# --- Task 6: plan, approve, run the checks, draft the reply ---

def _planned(cfg, tmp_path, claude, slack=None, proc=None, gl=None, text=None):
    """Post a task and run once: the task is planned and waits in task_plan_review."""
    store, slack = StateStore(cfg.state_dir), slack or TaskSlack()
    _seed_task_channel(store)
    _post_task(slack, text) if text else _post_task(slack)
    c = _cfg(cfg, tmp_path)
    run_once(_ctx(c, store, slack, claude, proc, gl))
    return store, slack, c


def test_the_plan_is_posted_in_the_task_thread_and_nothing_runs_before_approve(cfg, tmp_path):
    claude, proc = TaskClaude(), CanaryRun()
    store, slack, c = _planned(cfg, tmp_path, claude, proc=proc)
    st = store.load("T-20261006-1")
    assert st.step == "task_plan_review" and st.task["kind"] == "test" and st.summary == "Group messaging health"
    assert st.task["checks"] == ["frontend:tests/group_live.py"]
    plan_post = [p for p in slack.posts if "*Plan*" in p[1]][0]
    assert plan_post[0] == "C0REVIEW" and plan_post[2] == "1001.0" and "`frontend:tests/group_live.py`" in plan_post[1]
    call = claude.calls[0]
    assert call["prompt"].startswith("PLAN TASK T-20261006-1") and call["cwd"] == store.dir("T-20261006-1")
    assert "Bash(glab *)" in call["disallowed_tools"] and "mcp__S__slack_send_message" in call["disallowed_tools"]
    assert tmp_path / "canary" in call["add_dirs"]
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=30)))   # no reply yet
    assert store.load("T-20261006-1").step == "task_plan_review" and len(claude.calls) == 1 and proc.calls == []


def test_approve_runs_the_checks_on_staging_then_drafts_the_reply_in_the_thread(cfg, tmp_path):
    claude, proc = TaskClaude(), CanaryRun()
    store, slack, c = _planned(cfg, tmp_path, claude, proc=proc)
    _reply(slack, "approve")
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=30)))
    st = store.load("T-20261006-1")
    assert st.step == "task_drafted"
    [run] = proc.calls
    assert run["cmd"][-1].endswith("tests/group_live.py") and run["cwd"] == str(tmp_path / "canary")
    assert run["env"]["CANARY_STAGE"] == "staging" and run["env"]["CANARY_BASE_URL"] == c.task_staging_url
    work = claude.calls[-1]
    assert work["prompt"].startswith("DO TASK T-20261006-1 (kind: test)") and "group check ran" in work["prompt"]
    assert not any(t.startswith("Bash(") for t in work["allowed_tools"])          # a test task gets no Bash at all
    assert "Bash(glab *)" in work["disallowed_tools"]
    posts = [p for p in slack.posts if p[2] == "1001.0"]
    assert any(p[1].startswith(":robot_face: *Draft reply:*") and "Group messaging works on staging" in p[1] for p in posts)
    assert all(p[0] == "C0REVIEW" for p in slack.posts)                          # never anywhere else
    assert st.gate1["shown_ts"] == f"{slack.clock}.0"                           # an approve counts only after the draft


def test_a_question_task_reads_mrs_through_python_and_gets_no_check_run(cfg, tmp_path):
    claude = TaskClaude(kind="question", checks=(), mrs=[MR])
    proc = CanaryRun()
    calls = []

    def gl(path):
        calls.append(path)
        if path.endswith("/diffs?per_page=100"):
            return [{"new_path": "src/a.ts", "diff": "+fix"}]
        return {"iid": 7, "title": "Fix group sends", "web_url": MR, "state": "merged"}

    store, slack, c = _planned(cfg, tmp_path, claude, proc=proc, gl=gl)
    _reply(slack, "ok")
    run_once(_ctx(c, store, slack, claude, proc, gl, now=NOW + timedelta(minutes=30)))
    st = store.load("T-20261006-1")
    assert st.step == "task_drafted" and proc.calls == []
    mr_file = Path(st.task["mr_files"][MR])
    assert mr_file.parent == store.dir("T-20261006-1") / "gitlab" and "Fix group sends" in mr_file.read_text()
    assert str(mr_file) in claude.calls[-1]["prompt"]
    assert calls == ["projects/qualityhub%2Fshared%2Fhydra/merge_requests/7",
                     "projects/qualityhub%2Fshared%2Fhydra/merge_requests/7/diffs?per_page=100"]


def test_plan_change_replans_with_the_note_and_skip_closes(cfg, tmp_path):
    claude = TaskClaude()
    store, slack, c = _planned(cfg, tmp_path, claude)
    _reply(slack, "change: also look at WhatsApp groups")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=30)))
    assert store.load("T-20261006-1").step == "task_plan_review"
    assert claude.calls[-1]["prompt"].startswith("PLAN TASK") and "also look at WhatsApp groups" in claude.calls[-1]["prompt"]
    assert any(p[1].startswith(":robot_face: Updated plan:") for p in slack.posts)
    _reply(slack, "skip")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=60)))
    assert store.load("T-20261006-1").step == "task_closed" and len(claude.calls) == 2


def test_free_text_on_a_task_plan_replans_with_the_text_and_other_gets_the_hint(cfg, tmp_path):
    claude = TaskClaude()
    store, slack, c = _planned(cfg, tmp_path, claude)
    claude.intent = "question"
    _reply(slack, "does this also cover the WhatsApp groups?")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=30)))
    prompt = [x for x in claude.calls if x["prompt"].startswith("PLAN TASK")][-1]["prompt"]
    assert "The person asks: does this also cover the WhatsApp groups?" in prompt and len(
        [x for x in claude.calls if x["prompt"].startswith("PLAN TASK")]) == 2
    claude.intent = "other"
    _reply(slack, "hmm, interesting thought")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=60)))
    assert len([p for p in slack.posts if "I didn't act on that" in p[1]]) == 1
    assert store.load("T-20261006-1").step == "task_plan_review"


def test_a_source_asking_for_a_data_change_stops_after_planning(cfg, tmp_path):
    claude = TaskClaude(source_text="Customer wants their conversation history deleted")
    store, slack, c = _planned(cfg, tmp_path, claude, text=f"task: <{LINK}>")
    st = store.load("T-20261006-1")
    assert st.step == "task_skipped" and not any("*Plan*" in p[1] for p in slack.posts)
    assert any("human-only" in p[1] for p in slack.posts)


def test_unknown_replies_get_one_hint(cfg, tmp_path):
    claude = TaskClaude()
    store, slack, c = _planned(cfg, tmp_path, claude)
    _reply(slack, "looks good I think")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=30)))
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=60)))
    hints = [p for p in slack.posts if "I didn't act on that" in p[1]]
    assert len(hints) == 1 and "`approve`" in hints[0][1] and store.load("T-20261006-1").step == "task_plan_review"


def test_change_on_the_draft_reworks_it_and_approve_closes(cfg, tmp_path):
    claude = TaskClaude()
    store, slack, c = _planned(cfg, tmp_path, claude)
    _reply(slack, "approve")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=30)))
    _reply(slack, "change: shorter please")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=60)))
    assert store.load("T-20261006-1").step == "task_drafted"
    assert '"shorter please"' in claude.calls[-1]["prompt"] and claude.calls[-1]["model"] == "opus"
    assert any("Shorter: groups work." in p[1] for p in slack.posts)
    _reply(slack, "approve")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=90)))
    assert store.load("T-20261006-1").step == "task_closed" and "posted nothing" in slack.posts[-1][1]


def test_a_drafted_task_closes_after_the_follow_up_days(cfg, tmp_path):
    claude = TaskClaude()
    store, slack, c = _planned(cfg, tmp_path, claude)
    _reply(slack, "approve")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=30)))
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(days=4)))
    assert store.load("T-20261006-1").step == "task_closed"


def test_one_task_works_per_run_and_the_next_waits(cfg, tmp_path):
    store, slack, claude = StateStore(cfg.state_dir), TaskSlack(), TaskClaude()
    _seed_task_channel(store)
    _post_task(slack, "task: first", "1001.0")
    _post_task(slack, "task: second", "1002.0")
    c = _cfg(cfg, tmp_path)
    run_once(_ctx(c, store, slack, claude))
    assert store.load("T-20261006-1").step == "task_plan_review" and store.load("T-20261006-2").step == "task_new"
    assert len(claude.calls) == 1
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=30)))
    assert store.load("T-20261006-2").step == "task_plan_review"


def test_a_task_waits_when_the_budget_is_low(cfg, tmp_path):
    from cdo_agent import budget
    store, slack, claude = StateStore(cfg.state_dir), TaskSlack(), TaskClaude()
    _seed_task_channel(store)
    budget.record(store.costs_path, key="x", step="investigate", model="opus", effort="high", cost_usd=19.0, now=NOW)
    _post_task(slack)
    run_once(_ctx(_cfg(cfg, tmp_path), store, slack, claude))
    assert store.load("T-20261006-1").step == "task_new" and claude.calls == []


def test_a_task_posted_while_stopped_is_planned_after_resume(cfg, tmp_path):
    store, slack, claude = StateStore(cfg.state_dir), TaskSlack(), TaskClaude()
    _seed_task_channel(store)
    meta = store.read_meta(); meta["paused"] = True; store.write_meta(meta)
    _post_task(slack)
    c = _cfg(cfg, tmp_path)
    run_once(_ctx(c, store, slack, claude))
    slack.channel_messages.append({"ts": "1010.0", "user": "U1", "text": "resume CDO"})
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=30)))
    assert store.load("T-20261006-1").step == "task_plan_review" and claude.calls[0]["prompt"].startswith("PLAN TASK")


# --- Task 7: one-off checks: shown in the thread, run only after a second approve ---

def _script_posted(cfg, tmp_path, proc):
    claude = TaskClaude(checks=(), oneoff=True)
    store, slack, c = _planned(cfg, tmp_path, claude, proc=proc)
    _reply(slack, "approve")                                                 # approve 1: the plan
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=30)))
    return claude, store, slack, c


def test_the_one_off_check_is_posted_and_the_plan_approve_does_not_run_it(cfg, tmp_path):
    proc = CanaryRun()
    claude, store, slack, c = _script_posted(cfg, tmp_path, proc)
    st = store.load("T-20261006-1")
    assert st.step == "task_oneoff_review" and proc.calls == []
    assert "ONE-OFF CHECK ALLOWED" in claude.calls[-1]["prompt"]
    assert (store.dir("T-20261006-1") / "oneoff" / "check.py").is_file()
    assert any(st.task["oneoff_sha"][:12] in p[1] for p in slack.posts)
    assert any("print('one-off group check')" in p[1] and p[1].startswith(":robot_face: ```") for p in slack.posts)
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=60)))      # still no second approve
    assert store.load("T-20261006-1").step == "task_oneoff_review" and proc.calls == []


def test_second_approve_copies_the_exact_script_into_the_canary_runs_it_on_staging_then_writes_up(cfg, tmp_path):
    proc = CanaryRun()
    claude, store, slack, c = _script_posted(cfg, tmp_path, proc)
    sha = store.load("T-20261006-1").task["oneoff_sha"]
    _reply(slack, "approve")                                                 # approve 2: the script
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=60)))
    st = store.load("T-20261006-1")
    assert st.step == "task_drafted" and st.task["oneoff_done"] == "ran" and st.task["oneoff_approved"]["sha"] == sha
    [run] = proc.calls
    copied = tmp_path / "canary" / "tmp-artifacts" / "cdo-tasks" / "T-20261006-1" / f"check_{sha[:12]}.py"
    assert run["cmd"][-1] == str(copied) and copied.read_text() == "print('one-off group check')\n"
    assert run["cwd"] == str(tmp_path / "canary") and run["env"]["CANARY_STAGE"] == "staging"
    assert run["cmd"][0] == str(tmp_path / "canary" / ".venv" / "bin" / "python")      # the canary's own venv
    writeup = claude.calls[-1]["prompt"]
    assert "Do not write another check script" in writeup and "one-off check" in writeup
    assert "ONE-OFF CHECK ALLOWED" not in writeup


def test_a_script_changed_after_it_was_shown_is_not_run(cfg, tmp_path):
    proc = CanaryRun()
    claude, store, slack, c = _script_posted(cfg, tmp_path, proc)
    (store.dir("T-20261006-1") / "oneoff" / "check.py").write_text("print('something else')\n")
    _reply(slack, "approve")
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=60)))
    st = store.load("T-20261006-1")
    assert proc.calls == [] and st.step == "task_oneoff_review"
    assert any("not the one you approved" in p[1] for p in slack.posts)
    assert any("something else" in p[1] for p in slack.posts)            # the current script is shown again


def test_change_reworks_the_script_and_needs_a_new_approve(cfg, tmp_path):
    proc = CanaryRun()
    claude, store, slack, c = _script_posted(cfg, tmp_path, proc)
    old_sha = store.load("T-20261006-1").task["oneoff_sha"]
    claude.script = "print('reworked check')\n"
    _reply(slack, "change: also open a WhatsApp group")
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=60)))
    st = store.load("T-20261006-1")
    assert st.step == "task_oneoff_review" and st.task["oneoff_sha"] != old_sha and proc.calls == []
    assert "also open a WhatsApp group" in claude.calls[-1]["prompt"]
    assert any("reworked check" in p[1] for p in slack.posts)


def test_skip_goes_on_without_the_one_off_check(cfg, tmp_path):
    proc = CanaryRun()
    claude, store, slack, c = _script_posted(cfg, tmp_path, proc)
    _reply(slack, "skip")
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=60)))
    st = store.load("T-20261006-1")
    assert st.step == "task_drafted" and st.task["oneoff_done"] == "skipped" and proc.calls == []
    assert "skipped the one-off check" in claude.calls[-1]["prompt"]


# --- Review fixes: post first, then mark replies used, so an approve only acts on what was shown ---

def test_a_failed_updated_plan_post_is_not_approvable_and_is_shown_again(cfg, tmp_path):
    claude, proc = TaskClaude(), CanaryRun()
    store, slack, c = _planned(cfg, tmp_path, claude, proc=proc)
    _reply(slack, "change: also look at WhatsApp groups")
    slack.fail_on = ["Updated plan"]
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=30)))
    assert not any("Updated plan" in p[1] for p in slack.posts)
    _reply(slack, "approve")                       # sent before the new plan was ever visible
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=60)))
    st = store.load("T-20261006-1")
    assert proc.calls == [] and st.step == "task_plan_review"
    assert not any("Thanks, starting" in p[1] for p in slack.posts)
    shown = [p for p in slack.posts if "Updated plan" in p[1]]
    assert len(shown) == 1 and st.gate1["last_seen_ts"] == f"{slack.clock}.0"
    _reply(slack, "approve")                       # now it was seen: this one runs
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=90)))
    assert store.load("T-20261006-1").step == "task_drafted" and len(proc.calls) == 1


def test_a_failed_reworked_draft_post_is_shown_again_before_any_reply_counts(cfg, tmp_path):
    claude = TaskClaude()
    store, slack, c = _planned(cfg, tmp_path, claude)
    _reply(slack, "approve")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=30)))
    _reply(slack, "change: shorter please")
    slack.fail_on = ["Shorter: groups work."]
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=60)))
    calls = len(claude.calls)
    _reply(slack, "approve")                       # the reworked draft was never visible
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=90)))
    st = store.load("T-20261006-1")
    assert st.step == "task_drafted" and len(claude.calls) == calls
    assert any("Shorter: groups work." in p[1] for p in slack.posts)
    assert st.gate1["last_seen_ts"] == f"{slack.clock}.0"


def test_a_failed_reworked_script_post_is_not_run_by_an_earlier_approve(cfg, tmp_path):
    proc = CanaryRun()
    claude, store, slack, c = _script_posted(cfg, tmp_path, proc)
    claude.script = "print('reworked check')\n"
    _reply(slack, "change: also open a WhatsApp group")
    slack.fail_on = ["reworked check"]
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=60)))
    _reply(slack, "approve")                       # the reworked script was never visible
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=90)))
    st = store.load("T-20261006-1")
    assert proc.calls == [] and st.step == "task_oneoff_review" and "oneoff_approved" not in st.task
    assert any("reworked check" in p[1] for p in slack.posts)
    _reply(slack, "approve")
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=120)))
    assert len(proc.calls) == 1 and store.load("T-20261006-1").task["oneoff_done"] == "ran"


def test_a_failed_repost_of_a_changed_script_is_not_run_by_an_earlier_approve(cfg, tmp_path):
    proc = CanaryRun()
    claude, store, slack, c = _script_posted(cfg, tmp_path, proc)
    (store.dir("T-20261006-1") / "oneoff" / "check.py").write_text("print('something else')\n")
    _reply(slack, "approve")
    slack.fail_on = ["something else"]
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=60)))
    _reply(slack, "approve")                       # the changed script was never visible
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=90)))
    st = store.load("T-20261006-1")
    assert proc.calls == [] and st.step == "task_oneoff_review"
    assert any("something else" in p[1] for p in slack.posts)
    assert st.gate1["last_seen_ts"] == f"{slack.clock}.0"


def _task_prompts(claude):
    return [k for k in claude.calls if k.get("prompt", "").startswith(("PLAN TASK", "DO TASK"))]


def test_a_drafted_task_closes_after_the_follow_up_days_with_one_message(cfg, tmp_path):
    claude = TaskClaude()
    store, slack, c = _planned(cfg, tmp_path, claude)
    _reply(slack, "approve")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=30)))
    calls, posts = len(_task_prompts(claude)), [p for p in slack.posts if p[2] == "1001.0"]
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(days=4)))
    new = [p for p in slack.posts if p[2] == "1001.0"][len(posts):]
    assert store.load("T-20261006-1").step == "task_closed" and len(_task_prompts(claude)) == calls
    assert [p[1] for p in new] == [":robot_face: Closing this task: no reply in 3 days."]


def test_a_drafted_task_without_drafted_at_closes_from_its_created_time(cfg, tmp_path):
    store, slack, claude = StateStore(cfg.state_dir), TaskSlack(), TaskClaude()
    _seed_task_channel(store)
    st = TicketState("T-20261006-1", step="task_drafted", source="task", summary="x")
    st.task = {"ask": "test groups", "created": (NOW - timedelta(days=5)).isoformat()}
    st.gate1 = {"channel": "C0REVIEW", "ts": "999.0", "last_seen_ts": "999.0"}
    store.save(st)
    run_once(_ctx(_cfg(cfg, tmp_path), store, slack, claude))
    assert store.load("T-20261006-1").step == "task_closed" and _task_prompts(claude) == []
    assert [p[1] for p in slack.posts if p[2] == "999.0"] == [":robot_face: Closing this task: no reply in 3 days."]


def test_an_approve_while_another_task_works_waits_without_saying_starting(cfg, tmp_path):
    store, slack, claude, proc = StateStore(cfg.state_dir), TaskSlack(), TaskClaude(), CanaryRun()
    _seed_task_channel(store)
    first = TicketState("T-20261006-1", step="task_new", source="task", summary="first")
    first.task = {"ask": "first", "created": NOW.isoformat()}
    first.gate1 = {"channel": "C0REVIEW", "ts": "1001.0", "last_seen_ts": "1001.0"}
    second = TicketState("T-20261006-2", step="task_plan_review", source="task", summary="second")
    second.task = {"ask": "second", "created": NOW.isoformat(), "kind": "test",
                   "checks": ["frontend:tests/group_live.py"]}
    second.gate1 = {"channel": "C0REVIEW", "ts": "1002.0", "last_seen_ts": "1002.0"}
    store.save(first); store.save(second)
    _reply(slack, "approve")
    c = _cfg(cfg, tmp_path)
    run_once(_ctx(c, store, slack, claude, proc))
    st = store.load("T-20261006-2")
    assert st.step == "task_plan_review" and st.gate1["last_seen_ts"] == "1002.0" and proc.calls == []
    assert [p for p in slack.posts if p[2] == "1002.0"] == []
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=30)))
    assert store.load("T-20261006-2").step == "task_drafted" and len(proc.calls) == 1
    assert any("Thanks, starting" in p[1] for p in slack.posts if p[2] == "1002.0")


def test_a_data_change_in_a_plan_change_reply_skips_the_task(cfg, tmp_path):
    claude, proc = TaskClaude(), CanaryRun()
    store, slack, c = _planned(cfg, tmp_path, claude, proc=proc)
    _reply(slack, "change: and delete the messages for this customer")
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=30)))
    assert store.load("T-20261006-1").step == "task_skipped" and len(claude.calls) == 1 and proc.calls == []
    assert any("human-only" in p[1] for p in slack.posts)


def test_a_data_change_in_a_draft_change_reply_skips_the_task(cfg, tmp_path):
    claude, proc = TaskClaude(), CanaryRun()
    store, slack, c = _planned(cfg, tmp_path, claude, proc=proc)
    _reply(slack, "approve")
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=30)))
    calls, runs = len(claude.calls), len(proc.calls)
    _reply(slack, "change: and delete the messages for this customer")
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=60)))
    assert store.load("T-20261006-1").step == "task_skipped"
    assert len(claude.calls) == calls and len(proc.calls) == runs


def test_skip_on_the_draft_closes_the_task(cfg, tmp_path):
    claude = TaskClaude()
    store, slack, c = _planned(cfg, tmp_path, claude)
    _reply(slack, "approve")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=30)))
    calls = len(claude.calls)
    _reply(slack, "skip")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=60)))
    assert store.load("T-20261006-1").step == "task_closed" and len(claude.calls) == calls
    assert "posted nothing" in slack.posts[-1][1]


class NoPlanClaude(TaskClaude):
    """A planning session that ends without writing plan.md / result.json."""

    def __call__(self, prompt, model, **kw):
        if prompt.startswith("PLAN TASK"):
            self.calls.append({"prompt": prompt})
            return ClaudeResult("done", 0.5)
        return super().__call__(prompt, model, **kw)


def test_three_failed_runs_put_a_task_in_needs_you(cfg, tmp_path):
    store, slack, claude = StateStore(cfg.state_dir), TaskSlack(), NoPlanClaude()
    _seed_task_channel(store)
    _post_task(slack)
    c = _cfg(cfg, tmp_path)
    for i in range(3):
        assert store.load("T-20261006-1").step == "task_new" if i else True
        run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=30 * i)))
    st = store.load("T-20261006-1")
    assert st.step == "needs_you" and st.failures == 3
    warn = [p for p in slack.posts if "failed 3 runs in a row" in p[1]]
    assert len(warn) == 1 and warn[0][0] == "C0REVIEW" and warn[0][2] == "1001.0"   # in the task's thread
    assert st.task["failed_step"] == "task_new" and float(st.task["needs_you_ts"]) > 2000


def _needs_you_task(store, slack, failed_step="task_plan_review"):
    st = TicketState("T-20261006-1", step="needs_you", source="task", summary="x", failures=3)
    st.task = {"ask": "test groups", "kind": "test", "failed_step": failed_step, "needs_you_ts": "1500.0",
               "created": NOW.isoformat()}
    st.gate1 = {"channel": "C0REVIEW", "ts": "1001.0", "last_seen_ts": "1001.0"}
    store.save(st)


def test_a_retry_reply_puts_a_needs_you_task_back_to_the_step_it_failed_in(cfg, tmp_path):
    store, slack, claude = StateStore(cfg.state_dir), TaskSlack(), TaskClaude()
    _seed_task_channel(store)
    _needs_you_task(store, slack)
    slack.thread_replies = [{"ts": "1400.0", "user": "U1", "text": "retry"}]   # before the warning: not used
    c = _cfg(cfg, tmp_path)
    run_once(_ctx(c, store, slack, claude))
    assert store.load("T-20261006-1").step == "needs_you"
    _reply(slack, "Retry please")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=30)))
    st = store.load("T-20261006-1")
    assert st.step == "task_plan_review" and st.failures == 0
    said = [p for p in slack.posts if p[2] == "1001.0" and "retry" in p[1].lower()]
    assert len(said) == 1
    assert not any("I didn't act on that" in p[1] for p in slack.posts)
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=60)))   # the retry text is not re-read
    assert store.load("T-20261006-1").step == "task_plan_review"


def test_other_replies_leave_a_needs_you_task_alone(cfg, tmp_path):
    store, slack = StateStore(cfg.state_dir), TaskSlack()
    _seed_task_channel(store)
    _needs_you_task(store, slack)
    _reply(slack, "thanks, looking")
    slack.thread_replies.append({"ts": slack.tick(), "user": "U2", "text": "retry"})   # not the person
    run_once(_ctx(_cfg(cfg, tmp_path), store, slack, TaskClaude()))
    assert store.load("T-20261006-1").step == "needs_you" and slack.posts == []


# --- control: one failed Slack post must not stop the run ---

def test_a_failed_task_ack_is_retried_next_run_without_a_duplicate_task(cfg, tmp_path):
    store, slack = StateStore(cfg.state_dir), TaskSlack()
    _seed_task_channel(store)
    _post_task(slack, "task: first", ts="1001.0")
    _post_task(slack, "task: second", ts="1002.0")
    slack.fail_on = ["Got it"]   # the first ack fails
    c = _cfg(cfg, tmp_path)
    ctx = _ctx(c, store, slack, TaskClaude())
    run_once(ctx)
    assert [k for k in store.keys() if k.startswith("T-")] == []   # stopped at the first failed message
    assert store.read_meta()["control_read_ts"] == "1000.999999"
    assert any("control" in line and "slack post failed" in line for line in ctx.log)
    run_once(_ctx(c, store, slack, TaskClaude(), now=NOW + timedelta(minutes=30)))
    assert sorted(k for k in store.keys() if k.startswith("T-")) == ["T-20261006-1", "T-20261006-2"]
    assert [store.load(k).task["ask"] for k in sorted(store.keys()) if k.startswith("T-")] == ["first", "second"]
    assert store.read_meta()["control_read_ts"] == "1002.0"


def test_a_failed_command_reply_stops_later_messages_but_not_the_run(cfg, tmp_path):
    store, slack, claude = StateStore(cfg.state_dir), TaskSlack(), TaskClaude()
    _seed_task_channel(store)
    st = TicketState("T-20261006-9", step="task_new", source="task", summary="old")
    st.task = {"ask": "old", "created": NOW.isoformat()}
    st.gate1 = {"channel": "C0REVIEW", "ts": "999.0", "last_seen_ts": "999.0"}
    store.save(st)
    slack.channel_messages = [{"ts": "1001.0", "user": "U1", "text": "status CDO"},
                              {"ts": "1002.0", "user": "U1", "text": "task: later"}]
    slack.fail_on = ["Support: running"]   # the status reply fails
    c = _cfg(cfg, tmp_path)
    run_once(_ctx(c, store, slack, claude))
    assert store.read_meta()["control_read_ts"] == "1000.999999"
    assert [k for k in store.keys() if k.startswith("T-")] == ["T-20261006-9"]   # `task: later` not started yet
    assert store.load("T-20261006-9").step == "task_plan_review"                 # the run still moved tasks
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=30)))
    assert len([k for k in store.keys() if k.startswith("T-")]) == 2
    assert store.read_meta()["control_read_ts"] == "1002.0"


def test_the_same_task_message_read_again_never_makes_a_second_task(cfg, tmp_path):
    store, slack = StateStore(cfg.state_dir), TaskSlack()
    _seed_task_channel(store)
    ctx = _ctx(_cfg(cfg, tmp_path), store, slack, TaskClaude())
    runner._new_task(ctx, "first", "C0REVIEW", "1001.0")
    runner._new_task(ctx, "first", "C0REVIEW", "1001.0")
    assert [k for k in store.keys() if k.startswith("T-")] == ["T-20261006-1"]


# --- model-written text never pings the channel ---

def test_plan_and_draft_posts_neutralise_broadcast_mentions(cfg, tmp_path):
    store, slack, claude = StateStore(cfg.state_dir), TaskSlack(), TaskClaude()
    _seed_task_channel(store)
    _post_task(slack)
    c = _cfg(cfg, tmp_path)

    class Loud(TaskClaude):
        def __call__(self, prompt, model, **kw):
            out = super().__call__(prompt, model, **kw)
            d = kw["cwd"]
            for f in ("plan.md", "draft_reply.md"):
                if (d / f).is_file():
                    (d / f).write_text((d / f).read_text() + " <!channel> @here <!subteam^S1|t>")
            return out

    claude = Loud()
    run_once(_ctx(c, store, slack, claude))
    _reply(slack, "approve")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=30)))
    assert store.load("T-20261006-1").step == "task_drafted"
    texts = [p[1] for p in slack.posts if p[2] == "1001.0"]
    assert any("Here is the draft reply" in t for t in texts) and any("Plan" in t for t in texts)
    for t in texts:
        assert "<!" not in t and "@here" not in t and "@channel" not in t
    assert any("channel>" in t for t in texts)   # the words are still there


# --- Cost routing: a wording-only change and the write-up are tool-less text calls ---

def _drafted(cfg, tmp_path):
    claude = TaskClaude()
    store, slack, c = _planned(cfg, tmp_path, claude)
    _reply(slack, "approve")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=30)))
    assert store.load("T-20261006-1").step == "task_drafted"
    return claude, store, slack, c


def test_a_wording_change_on_the_draft_is_a_tool_less_task_rework(cfg, tmp_path):
    claude, store, slack, c = _drafted(cfg, tmp_path)
    n = len(claude.calls)
    _reply(slack, "change: shorter please")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=60)))
    [call] = claude.calls[n:]
    assert call["prompt"].startswith("REWRITE") and call["allowed_tools"] == () and call["disallowed_tools"]
    assert "shorter please" in call["prompt"] and "Group messaging works on staging." in call["prompt"]
    d = store.dir("T-20261006-1")
    assert (d / "draft_reply.md").read_text().strip() == "Shorter: groups work."
    assert store.load("T-20261006-1").step == "task_drafted" and any("Shorter: groups work." in p[1] for p in slack.posts)
    line = [json.loads(l) for l in store.costs_path.read_text().splitlines()][-1]
    assert line["step"] == "task_rework" and line["route_reason"] == "default"


def test_a_change_that_asks_for_new_evidence_keeps_the_task_tools(cfg, tmp_path):
    claude, store, slack, c = _drafted(cfg, tmp_path)
    _reply(slack, "change: also check Datadog for group sends")
    run_once(_ctx(c, store, slack, claude, now=NOW + timedelta(minutes=60)))
    call = claude.calls[-1]
    assert call["prompt"].startswith("DO TASK") and call["allowed_tools"]


def test_the_write_up_after_the_one_off_check_is_a_tool_less_text_call(cfg, tmp_path):
    proc = CanaryRun()
    claude, store, slack, c = _script_posted(cfg, tmp_path, proc)
    _reply(slack, "approve")
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=60)))
    call = claude.calls[-1]
    assert call["prompt"].startswith("WRITE UP T-20261006-1") and call["allowed_tools"] == ()
    assert "Do not write another check script" in call["prompt"] and "one-off check" in call["prompt"]
    st = store.load("T-20261006-1")
    assert st.step == "task_drafted"
    assert (store.dir("T-20261006-1") / "draft_reply.md").read_text().startswith("Group messaging works")
    assert any("Group messaging works on staging" in p[1] for p in slack.posts)


def test_a_change_on_the_one_off_script_stays_a_full_task_call(cfg, tmp_path):
    proc = CanaryRun()
    claude, store, slack, c = _script_posted(cfg, tmp_path, proc)
    _reply(slack, "change: shorter")
    run_once(_ctx(c, store, slack, claude, proc, now=NOW + timedelta(minutes=60)))
    assert claude.calls[-1]["prompt"].startswith("DO TASK") and claude.calls[-1]["allowed_tools"]
