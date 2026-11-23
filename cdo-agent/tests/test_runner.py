import json
from pathlib import Path

import pytest
from datetime import datetime, timedelta, timezone

from cdo_agent import runner
from cdo_agent.adf import md_to_adf
from cdo_agent.claude_call import ClaudeResult
from cdo_agent.gate1 import AGENT_MARK
from cdo_agent.runner import Ctx, run_once
from cdo_agent.slack import SlackError
from cdo_agent.state import StateStore, TicketState

NOW = datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc)


class FakeJira:
    def __init__(self):
        self.search_results = []
        self.issues = {}
        self.comments, self.transitions, self.assigned = [], [], []

    def myself(self):
        return {"accountId": "me"}

    def search(self, jql):
        return self.search_results.pop(0) if self.search_results else []

    def get_issue(self, key):
        return self.issues.get(key, {"key": key, "fields": {"summary": f"{key} summary", "assignee": None,
                                                            "status": {"name": "To Do"}, "issuetype": {"name": "CDO"}}})

    def add_comment(self, key, doc):
        self.comments.append((key, doc))
        return "900"

    def transition_to(self, key, status):
        self.transitions.append((key, status))
        return True

    def assign(self, key, account_id):
        self.assigned.append((key, account_id))

    def download_attachment(self, attachment_id, dest):
        self.downloaded = getattr(self, "downloaded", []) + [attachment_id]
        dest.write_bytes(b"png")
        return dest


class FakeSlack:
    def __init__(self, members=("U1",)):
        self.members = list(members)
        self.posts = []
        self.thread_replies = []
        self._n = 0

    def lookup_user_id(self, email):
        return "U1"

    def usergroup_members(self, group):
        return self.members

    def post_dm(self, channel, text, thread_ts=None):
        self._n += 1
        self.posts.append((channel, text, thread_ts))
        return "D1", f"{2000 + self._n}.0"

    def replies(self, channel, ts):
        return self.thread_replies

    def history(self, channel, oldest, cursor=None, limit=200, with_next=False):
        if channel == "CC23SB3SS" and not getattr(self, "team_channel_readable", False):
            raise SlackError("conversations.history: not_in_channel")  # the bot is not in the team channel
        messages = [m for m in getattr(self, "channel_messages", []) if float(m["ts"]) > float(oldest)]
        return (messages, None) if with_next else messages


class FakeClaude:
    """Answers by step; for investigation it writes the output files like the real session."""

    def __init__(self, classify='{"type": "bug", "reason": "r"}', slack="[]", partial=False,
                 rework_marker=None, denied=(), confidence="high", unverified=1,
                 repo=None, rework_repo=None, intent="other", answer="The screenshot shows the id (a.png).",
                 rewrite=None, answers=None, fail_rework=None):  # high: no escalation by default
        self.answer, self.rewrite, self.answers = answer, rewrite, answers  # the answer text; a REWRITE reply; answers.md
        self.fail_rework = fail_rework  # an Exception raised by every rework run
        self.intent = intent  # what the reply-intent call answers: a word, or an Exception / str to return raw
        self.repo, self.rework_repo = repo, rework_repo  # `repo` in result.json (a rework may name another one)
        self.classify, self.slack, self.partial = classify, slack, partial
        self.confidence, self.unverified = confidence, unverified
        self.denied = list(denied)  # permission_denials reported for every call
        self.rework_marker = rework_marker  # if this text is in the prompt, write a different draft
        self.calls = []

    def __call__(self, prompt, model, *, effort=None, allowed_tools=(), disallowed_tools=(), add_dirs=(), cwd,
                 max_budget_usd=None, timeout_s=None):
        self.calls.append({"model": model, "effort": effort, "cwd": cwd, "prompt": prompt,
                           "allowed_tools": tuple(allowed_tools), "disallowed_tools": tuple(disallowed_tools),
                           "cap": max_budget_usd, "timeout_s": timeout_s})
        if prompt.startswith("Reply intent"):
            if isinstance(self.intent, Exception):
                raise self.intent
            return ClaudeResult(self.intent if self.intent.startswith("{") else json.dumps({"intent": self.intent}),
                                0.01, list(self.denied))
        if prompt.startswith("ANSWER"):
            return ClaudeResult(self.answer, 0.02, list(self.denied))
        if prompt.startswith("REWRITE"):
            return ClaudeResult(self.rewrite or "# Reworded draft\nThe id is wrong.", 0.02, list(self.denied))
        if self.fail_rework and "asked for this change" in prompt:
            raise self.fail_rework
        if prompt.startswith("Classify"):
            return ClaudeResult(self.classify, 0.01, list(self.denied))
        if prompt.startswith("Read-only task"):
            return ClaudeResult(self.slack, 0.02, list(self.denied))
        (cwd / "findings.md").write_text("findings")
        if prompt.startswith("PLAN ONLY"):
            (cwd / "plan.md").write_text("I will check the carrier callbacks for this line.")
            (cwd / "result.json").write_text(json.dumps({"status": "plan"}))
            return ClaudeResult("done", 0.5, list(self.denied))
        if self.partial:
            (cwd / "result.json").write_text(json.dumps({"status": "partial"}))
        else:
            reworked = self.rework_marker and self.rework_marker in prompt
            (cwd / "draft_comment.md").write_text(
                "# Reworked draft\nWith the Datadog link." if reworked else "# Bug finding details\nThe id is wrong.")
            (cwd / "result.json").write_text(json.dumps({"status": "done", "needs_code_fix": True,
                                                         "confidence": self.confidence,
                                                         "unverified_claims": self.unverified, "open_questions": [],
                                                         "repo": (self.rework_repo if reworked and self.rework_repo
                                                                  else self.repo)}))
            if self.answers and "asked for this change" in prompt:
                (cwd / "answers.md").write_text(self.answers)
        return ClaudeResult("done", 1.0, list(self.denied))


def _ctx(cfg, store, jira=None, slack=None, claude=None, now=NOW, dry_run=False):
    return Ctx(cfg=cfg, store=store, jira=jira or FakeJira(), slack=slack or FakeSlack(),
               claude=claude or FakeClaude(), now=now, dry_run=dry_run)


def _seed(store, now=NOW):
    store.write_meta({"last_run_at": (now - timedelta(minutes=30)).isoformat(),
                      "last_slack_read_at": now.isoformat(), "slack_user_id": "U1", "jira_account_id": "me"})


def test_first_run_sets_baseline_and_does_nothing(cfg):
    store = StateStore(cfg.state_dir)
    jira = FakeJira()
    jira.search_results = [[{"key": "MES-1", "fields": {"assignee": None}}]]
    run_once(_ctx(cfg, store, jira=jira))
    assert store.keys() == []
    assert store.read_meta()["last_run_at"] == NOW.isoformat()


def test_new_ticket_is_found_then_classified_then_investigated_and_sent_to_gate1(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    jira, slack, claude = FakeJira(), FakeSlack(), FakeClaude()
    jira.search_results = [[], [{"key": "MES-1", "fields": {"assignee": None}}]]
    run_once(_ctx(cfg, store, jira, slack, claude))
    assert store.load("MES-1").step == "classified"          # found + classified in run 1
    run_once(_ctx(cfg, store, jira, slack, claude, now=NOW + timedelta(minutes=30)))
    st = store.load("MES-1")
    assert st.step == "gate1_pending" and st.needs_code_fix is True
    assert st.gate1["channel"] == "D1" and st.gate1["last_seen_ts"] == "2003.0"
    assert "picked up" in slack.posts[0][1]                    # the one-line note from run 1
    assert "approve" in slack.posts[1][1] and slack.posts[2][2] == "2002.0"   # draft is in the thread
    assert claude.calls[1]["effort"] == "high"
    assert jira.comments == []                                 # nothing posted before approval


def test_investigation_may_write_only_in_its_ticket_folder(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))
    claude = FakeClaude()
    run_once(_ctx(cfg, store, claude=claude))
    tools = claude.calls[0]["allowed_tools"]
    ticket_dir = str(store.dir("MES-1").resolve())
    assert "Write" not in tools and "Edit" not in tools
    assert f"Edit(/{ticket_dir}/**)" in tools and not [t for t in tools if t.startswith("Write")]
    assert "mcp__A__getJiraIssue" in tools  # prefixes come from config
    deny = claude.calls[0]["disallowed_tools"]
    assert "mcp__A__addCommentToJiraIssue" in deny and "mcp__S__slack_send_message" in deny


def test_rework_also_gets_the_deny_list(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    slack, claude = FakeSlack(), FakeClaude()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "change: shorter"}]
    run_once(_ctx(cfg, store, slack=slack, claude=claude))
    assert "mcp__A__editJiraIssue" in claude.calls[0]["disallowed_tools"]


def test_a_refused_bash_command_shows_in_the_denied_tools_note(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))
    ctx = _ctx(cfg, store, claude=FakeClaude(denied=["Bash(yarn test x | tail -50)"]))
    run_once(ctx)
    assert any(h["event"] == "denied tools: Bash(yarn test x | tail -50)" for h in store.load("MES-1").history)


def test_permission_denials_are_logged_to_the_run_and_the_ticket(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))
    ctx = _ctx(cfg, store, claude=FakeClaude(denied=["Write", "mcp__A__editJiraIssue"]))
    run_once(ctx)
    assert any("MES-1" in m and "denied tools: Write, mcp__A__editJiraIssue" in m for m in ctx.log)
    assert any(h["event"] == "denied tools: Write, mcp__A__editJiraIssue" for h in store.load("MES-1").history)


def test_operational_ticket_is_skipped_with_a_dm_and_no_jira_write(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    jira, slack = FakeJira(), FakeSlack()
    jira.search_results = [[], [{"key": "MES-2", "fields": {"assignee": None}}]]
    run_once(_ctx(cfg, store, jira, slack, FakeClaude(classify='{"type": "operational", "reason": "delete data"}')))
    assert store.load("MES-2").step == "skipped_needs_human"
    assert "needs a human" in slack.posts[0][1] and jira.comments == []


def _pending(store, step="gate1_pending"):
    st = TicketState("MES-1", step=step, ticket_type="bug", summary="s")
    st.gate1 = {"channel": "D1", "ts": "1001.0", "last_seen_ts": "1002.0"}
    store.save(st)
    (store.dir("MES-1") / "draft_comment.md").write_text("# Bug finding details\nThe id is wrong.")


def test_approve_posts_moves_and_assigns_and_records_the_words(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    jira, slack = FakeJira(), FakeSlack()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(cfg, store, jira, slack))
    st = store.load("MES-1")
    assert st.step == "gate1_done"
    assert st.gate1["approved_text"] == "approve" and st.gate1["comment_id"] == "900"
    assert jira.comments[0][1]["content"][0]["type"] == "heading"
    assert jira.transitions == [("MES-1", "In Progress")] and jira.assigned == [("MES-1", "me")]
    assert "focusedCommentId=900" in slack.posts[-1][1]


def test_approve_does_not_post_if_someone_else_took_the_ticket(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    jira, slack = FakeJira(), FakeSlack()
    jira.issues["MES-1"] = {"key": "MES-1", "fields": {"assignee": {"accountId": "ajay"}}}
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(cfg, store, jira, slack))
    assert store.load("MES-1").step == "needs_you" and jira.comments == []


def test_someone_elses_approve_is_ignored(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    jira, slack = FakeJira(), FakeSlack()
    slack.thread_replies = [{"ts": "1003.0", "user": "U9", "text": "approve"}]
    run_once(_ctx(cfg, store, jira, slack))
    assert store.load("MES-1").step == "gate1_pending" and jira.comments == []


def test_change_reworks_with_the_note_and_sends_a_new_draft(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    slack, claude = FakeSlack(), FakeClaude()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "change: add the Datadog link"}]
    run_once(_ctx(cfg, store, slack=slack, claude=claude))
    st = store.load("MES-1")
    assert st.step == "gate1_pending" and st.gate1["shown_ts"] == "2001.0"  # an approve counts only after the new draft
    assert st.gate1["last_seen_ts"] == "1003.0"                            # the change is used; later replies still count
    assert "add the Datadog link" in claude.calls[0]["prompt"] and claude.calls[0]["effort"] == "medium"
    assert slack.posts[-1][2] == "1001.0" and "*Updated draft Jira comment (with your change):*" in slack.posts[-1][1]


def test_dry_run_approve_writes_nothing_to_jira(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    jira, slack = FakeJira(), FakeSlack()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(cfg, store, jira, slack, dry_run=True))
    assert store.load("MES-1").step == "gate1_done_dry_run" and jira.comments == [] and jira.assigned == []
    assert slack.posts and all(p[1].startswith(AGENT_MARK + "[DRY RUN] ") for p in slack.posts)
    assert "Dry run" not in slack.posts[-1][1].removeprefix(AGENT_MARK + "[DRY RUN] ")


def test_dry_run_prefixes_the_summary_and_draft_dms(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))
    slack = FakeSlack()
    run_once(_ctx(cfg, store, slack=slack, dry_run=True))
    assert len(slack.posts) == 2 and all(p[1].startswith(AGENT_MARK + "[DRY RUN] ") for p in slack.posts)


def test_real_run_dms_have_no_dry_run_prefix(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))
    slack = FakeSlack()
    run_once(_ctx(cfg, store, slack=slack))
    assert slack.posts and not [p for p in slack.posts if "DRY RUN" in p[1]]


def test_budget_blocked_makes_no_claude_calls(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1"))
    store.costs_path.write_text(json.dumps({"date": NOW.date().isoformat(), "cost_usd": 19.0}) + "\n")
    claude = FakeClaude()
    slack = FakeSlack()
    run_once(_ctx(cfg, store, slack=slack, claude=claude))
    run_once(_ctx(cfg, store, slack=slack, claude=claude, now=NOW + timedelta(minutes=30)))
    assert claude.calls == [] and store.load("MES-1").step == "new"
    assert [p[1] for p in slack.posts if "budget" in p[1]] != [] and len(slack.posts) == 1  # one note per day


def test_three_failures_in_a_row_mark_needs_you(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug", failures=2))

    class Broken(FakeJira):
        def get_issue(self, key):
            raise RuntimeError("jira down")

    slack = FakeSlack()
    run_once(_ctx(cfg, store, jira=Broken(), slack=slack))
    st = store.load("MES-1")
    assert st.step == "needs_you" and st.failures == 3 and "jira down" in slack.posts[-1][1]


def test_cdo_paused_when_not_in_rotation(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    jira = FakeJira()
    queries = []
    jira.search = lambda jql: queries.append(jql) or []
    run_once(_ctx(cfg, store, jira=jira, slack=FakeSlack(members=["U2"])))
    assert len(queries) == 1 and "Support Ticket" in queries[0]


def test_slack_intake_adds_known_project_keys_and_dms_untracked(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    meta = store.read_meta()
    meta["last_slack_read_at"] = (NOW - timedelta(hours=3)).isoformat()
    store.write_meta(meta)
    items = [{"channel": "C1", "ts": "1.0", "jira_key": "MES-5", "summary": "x", "permalink": ""},
             {"channel": "C1", "ts": "2.0", "jira_key": None, "summary": "please check sms", "permalink": "https://p"}]
    slack = FakeSlack()
    run_once(_ctx(cfg, store, slack=slack, claude=FakeClaude(slack=json.dumps(items))))
    assert store.load("MES-5").source == "slack"
    assert any("please check sms" in p[1] for p in slack.posts)
    assert store.read_meta()["last_slack_read_at"] == NOW.isoformat()


def test_approve_posts_exactly_the_sent_draft(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    st = store.load("MES-1")
    st.gate1["sent_draft"] = "# Bug finding details\nThe id is wrong."
    store.save(st)
    jira, slack = FakeJira(), FakeSlack()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(cfg, store, jira, slack))
    assert store.load("MES-1").step == "gate1_done"
    assert jira.comments[0][1] == md_to_adf("# Bug finding details\nThe id is wrong.")


def test_new_draft_and_rework_store_the_sent_draft(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))
    slack, claude = FakeSlack(), FakeClaude(rework_marker="MARKER-NOTE")
    run_once(_ctx(cfg, store, slack=slack, claude=claude))
    assert store.load("MES-1").gate1["sent_draft"] == "# Bug finding details\nThe id is wrong."
    slack.thread_replies = [{"ts": "3000.0", "user": "U1", "text": "change: MARKER-NOTE"}]
    run_once(_ctx(cfg, store, slack=slack, claude=claude, now=NOW + timedelta(minutes=30)))
    st = store.load("MES-1")
    assert st.gate1["sent_draft"] == "# Reworked draft\nWith the Datadog link."
    assert "With the Datadog link." in slack.posts[-1][1] and slack.posts[-1][2] == "2001.0"


def test_approve_after_draft_file_changed_posts_nothing_and_resends(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    st = store.load("MES-1")
    st.gate1["sent_draft"] = "# Bug finding details\nThe id is wrong."
    store.save(st)
    # a partial rework rewrote the file after the user saw the first draft
    (store.dir("MES-1") / "draft_comment.md").write_text("# New text\nSomething else.")
    jira, slack = FakeJira(), FakeSlack()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(cfg, store, jira, slack))
    st = store.load("MES-1")
    assert jira.comments == [] and jira.transitions == [] and jira.assigned == []
    assert st.step == "gate1_pending"
    assert st.gate1["sent_draft"] == "# New text\nSomething else."
    assert [p[2] for p in slack.posts] == ["1001.0", "1001.0"]
    assert "changed" in slack.posts[0][1] and "Something else." in slack.posts[1][1]
    assert st.gate1["shown_ts"] == "2002.0" and st.gate1["last_seen_ts"] == "1003.0"  # the approve is used up


def test_slack_intake_skips_unreadable_keys_and_still_advances(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    meta = store.read_meta()
    meta["last_slack_read_at"] = (NOW - timedelta(hours=3)).isoformat()
    store.write_meta(meta)
    items = [{"channel": "C1", "ts": "1.0", "jira_key": "MES-404", "summary": "x", "permalink": ""},
             {"channel": "C1", "ts": "2.0", "jira_key": "MES-5", "summary": "y", "permalink": ""}]

    class Flaky(FakeJira):
        def get_issue(self, key):
            if key == "MES-404":
                raise RuntimeError("404 not found")
            return super().get_issue(key)

    ctx = _ctx(cfg, store, jira=Flaky(), claude=FakeClaude(slack=json.dumps(items)))
    run_once(ctx)
    assert store.load("MES-5") is not None and store.load("MES-404") is None
    assert store.read_meta()["last_slack_read_at"] == NOW.isoformat()
    assert any("MES-404" in m and "404 not found" in m for m in ctx.log)


def _no_real_run(monkeypatch, cfg):
    """main() must never reach a real client or a real run from these tests."""
    def boom(*a, **k):
        raise AssertionError("fell through to a real run")
    monkeypatch.setattr(runner, "load_config", lambda root: cfg)
    for name in ("JiraClient", "SlackClient", "run_claude", "run_once"):
        monkeypatch.setattr(runner, name, boom)


@pytest.mark.parametrize("bad", ["../x", "mes", "MES-", "MES-1/../x", "1-2", "MES-1 2", ""])
def test_add_rejects_invalid_keys(cfg, monkeypatch, capsys, bad):
    _no_real_run(monkeypatch, cfg)
    assert runner.main(["--add", bad]) == 2
    assert not cfg.state_dir.exists() or StateStore(cfg.state_dir).keys() == []
    assert "error" in capsys.readouterr().err.lower()


def test_add_accepts_and_normalises_a_valid_key(cfg, monkeypatch):
    _no_real_run(monkeypatch, cfg)
    assert runner.main(["--add", " mes-12 "]) == 0
    assert StateStore(cfg.state_dir).load("MES-12").source == "manual"


def _slack_due(store):
    _seed(store)
    meta = store.read_meta()
    old = (NOW - timedelta(hours=3)).isoformat()
    meta["last_slack_read_at"] = old
    store.write_meta(meta)
    return old


def test_slack_intake_keeps_the_window_when_the_reply_has_no_json_array(cfg):
    store = StateStore(cfg.state_dir)
    old = _slack_due(store)
    ctx = _ctx(cfg, store, claude=FakeClaude(slack="Sorry, I could not read the channels."))
    run_once(ctx)
    assert store.read_meta()["last_slack_read_at"] == old
    assert any("slack intake" in m and "no JSON array" in m for m in ctx.log)


def test_slack_intake_advances_on_a_valid_empty_array(cfg):
    store = StateStore(cfg.state_dir)
    _slack_due(store)
    run_once(_ctx(cfg, store, claude=FakeClaude(slack="[]")))
    assert store.read_meta()["last_slack_read_at"] == NOW.isoformat()


def test_slack_intake_keeps_the_window_and_adds_nothing_after_permission_denials(cfg):
    store = StateStore(cfg.state_dir)
    old = _slack_due(store)
    items = [{"channel": "C1", "ts": "1.0", "jira_key": "MES-5", "summary": "x", "permalink": ""}]
    slack = FakeSlack()
    ctx = _ctx(cfg, store, slack=slack,
               claude=FakeClaude(slack=json.dumps(items), denied=["mcp__S__slack_read_thread"]))
    run_once(ctx)
    assert store.read_meta()["last_slack_read_at"] == old
    assert store.load("MES-5") is None and slack.posts == []
    assert any("denied tools: mcp__S__slack_read_thread" in m for m in ctx.log)


def _failed_read_runs(cfg, reply, runs, step=timedelta(minutes=30)):
    store = StateStore(cfg.state_dir)
    _slack_due(store)
    slack, claude = FakeSlack(), FakeClaude(slack=reply)
    for i in range(runs):
        run_once(_ctx(cfg, store, slack=slack, claude=claude, now=NOW + step * i))
    return store, slack, claude


def test_failed_slack_read_backs_off_and_does_not_retry_on_the_next_runs(cfg):
    reply = "The Slack MCP server requires authentication."
    store, slack, claude = _failed_read_runs(cfg, reply, 3)  # 09:00, 09:30, 10:00; interval is 2 hours
    meta = store.read_meta()
    assert len([c for c in claude.calls if c["prompt"].startswith("Read-only task")]) == 1
    assert meta["slack_read_failures"] == 1 and meta["slack_retry_at"] == (NOW + timedelta(hours=2)).isoformat()
    assert meta["last_slack_read_at"] == (NOW - timedelta(hours=3)).isoformat()   # the window start is kept
    saved = (cfg.state_dir / "_slack" / "last_failed_reply.txt").read_text()
    assert reply in saved and "connector" in saved and NOW.isoformat() in saved
    assert slack.posts == []                                                       # one failure: no DM


def test_second_failed_slack_read_dms_once_and_a_third_stays_quiet(cfg):
    store, slack, _ = _failed_read_runs(cfg, "Sorry, I could not read the channels.", 3, step=timedelta(hours=2))
    meta = store.read_meta()
    assert meta["slack_read_failures"] == 3
    dms = [p for p in slack.posts if "Slack channel read failed" in p[1]]
    assert len(dms) == 1 and dms[0][2] is None and dms[0][1].startswith(AGENT_MARK)
    assert "failed twice" in dms[0][1] and "claude.ai" in dms[0][1] and "not picked up" in dms[0][1]


def test_failure_log_says_why_and_when_it_retries(cfg):
    store = StateStore(cfg.state_dir)
    _slack_due(store)
    ctx = _ctx(cfg, store, claude=FakeClaude(slack="The Slack tool failed to respond."))
    run_once(ctx)
    assert any("slack intake" in m and "connector unavailable" in m and "retry" in m for m in ctx.log)


def test_denied_tools_back_off_too_and_a_good_read_resets_the_counters(cfg):
    store = StateStore(cfg.state_dir)
    old = _slack_due(store)
    run_once(_ctx(cfg, store, claude=FakeClaude(slack="[]", denied=["mcp__S__slack_read_channel"])))
    meta = store.read_meta()
    assert meta["slack_read_failures"] == 1 and "slack_retry_at" in meta and meta["last_slack_read_at"] == old
    run_once(_ctx(cfg, store, claude=FakeClaude(slack="[]"), now=NOW + timedelta(hours=2, minutes=1)))
    meta = store.read_meta()
    assert meta["slack_read_failures"] == 0 and "slack_retry_at" not in meta
    assert meta["last_slack_read_at"] == (NOW + timedelta(hours=2, minutes=1)).isoformat()


class JiraSearchDown(FakeJira):
    def search(self, jql):
        raise RuntimeError("jira search down")


def test_intake_error_is_logged_and_gate_replies_still_work(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    before = store.read_meta()["last_run_at"]
    jira, slack = JiraSearchDown(), FakeSlack()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "approve"}]
    ctx = _ctx(cfg, store, jira, slack)
    run_once(ctx)
    assert store.load("MES-1").step == "gate1_done" and jira.comments
    meta = store.read_meta()
    assert meta["run_failures"] == 1
    assert meta["last_run_at"] == before  # the Jira window is searched again next run
    assert any("intake failed" in m and "jira search down" in m for m in ctx.log)


def test_usergroup_error_skips_intake_but_tickets_advance(cfg):
    store = StateStore(cfg.state_dir)
    _slack_due(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))

    class GroupDown(FakeSlack):
        def usergroup_members(self, group):
            raise RuntimeError("usergroups down")

    claude = FakeClaude()
    run_once(_ctx(cfg, store, slack=GroupDown(), claude=claude))
    assert store.load("MES-1").step == "gate1_pending"
    assert not [c for c in claude.calls if c["prompt"].startswith("Read-only task")]  # no slack intake
    assert store.read_meta()["run_failures"] == 1


def test_unknown_ids_and_failing_lookups_do_not_advance_tickets(cfg):
    store = StateStore(cfg.state_dir)
    store.write_meta({"last_run_at": (NOW - timedelta(minutes=30)).isoformat(), "last_slack_read_at": NOW.isoformat()})
    _pending(store)

    class LookupDown(FakeSlack):
        def lookup_user_id(self, email):
            raise RuntimeError("slack down")

    jira, slack = FakeJira(), LookupDown()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(cfg, store, jira, slack))
    assert store.load("MES-1").step == "gate1_pending" and jira.comments == [] and jira.assigned == []
    assert store.read_meta()["run_failures"] == 1


def test_corrupt_state_for_one_ticket_does_not_stop_the_others(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    (store.dir("MES-0") / "state.json").write_text("{not json")
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))
    ctx = _ctx(cfg, store)
    run_once(ctx)
    assert store.load("MES-1").step == "gate1_pending"
    assert (store.dir("MES-0") / "state.json").read_text() == "{not json"  # left for the person to look at
    assert any("MES-0" in m and "could not read" in m for m in ctx.log)


def test_three_intake_failures_in_a_row_dm_once_then_reset_on_success(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    slack = FakeSlack()
    for i in range(4):
        run_once(_ctx(cfg, store, jira=JiraSearchDown(), slack=slack, now=NOW + timedelta(minutes=30 * i)))
    failing = [p for p in slack.posts if "agent intake failing" in p[1]]
    assert len(failing) == 1 and "jira search down" in failing[0][1]
    assert store.read_meta()["run_failures"] == 4
    run_once(_ctx(cfg, store, slack=slack, now=NOW + timedelta(hours=3)))
    assert store.read_meta()["run_failures"] == 0
    assert store.read_meta()["last_run_at"] == (NOW + timedelta(hours=3)).isoformat()


def test_corrupt_state_does_not_block_jira_intake_of_other_tickets(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    (store.dir("MES-0") / "state.json").write_text("{not json")
    jira = FakeJira()
    jira.search_results = [[], [{"key": "MES-0", "fields": {"assignee": None}},
                                {"key": "MES-2", "fields": {"assignee": None}}]]
    run_once(_ctx(cfg, store, jira=jira))
    assert store.load("MES-2") is not None
    meta = store.read_meta()
    assert meta["run_failures"] == 0 and meta["last_run_at"] == NOW.isoformat()


def test_every_claude_call_gets_a_deny_list(cfg):
    store = StateStore(cfg.state_dir)
    _slack_due(store)
    store.save(TicketState("MES-1"))                                   # classify
    store.save(TicketState("MES-2", step="classified", ticket_type="bug"))  # investigate
    claude = FakeClaude()
    run_once(_ctx(cfg, store, claude=claude))                          # + slack intake
    starts = sorted(c["prompt"].split()[0] for c in claude.calls)
    assert starts == ["Classify", "Investigate", "Read-only"]
    for c in claude.calls:
        assert c["disallowed_tools"], c["prompt"][:30]
        assert "mcp__A__addCommentToJiraIssue" in c["disallowed_tools"]
        assert "mcp__S__slack_send_message" in c["disallowed_tools"]


def test_classify_also_denies_bash_edit_and_write(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1"))
    claude = FakeClaude()
    run_once(_ctx(cfg, store, claude=claude))
    deny = claude.calls[0]["disallowed_tools"]
    assert claude.calls[0]["prompt"].startswith("Classify")
    assert {"Bash", "Edit", "Write"} <= set(deny)


def test_failing_budget_note_dm_is_logged_and_the_run_continues(cfg):
    class DownSlack(FakeSlack):
        def post_dm(self, channel, text, thread_ts=None):
            raise RuntimeError("slack down")

    store = StateStore(cfg.state_dir)
    _seed(store)
    store.costs_path.write_text(json.dumps({"date": NOW.date().isoformat(), "cost_usd": 19.0}) + "\n")
    jira = FakeJira()
    jira.search_results = [[], [{"key": "MES-3", "fields": {"assignee": None}}]]
    ctx = _ctx(cfg, store, jira=jira, slack=DownSlack())
    run_once(ctx)
    assert any("could not send the budget note" in m for m in ctx.log)
    assert store.exists("MES-3")                        # Jira intake still ran
    meta = store.read_meta()
    assert meta["last_run_at"] == NOW.isoformat() and meta.get("run_failures", 0) == 0
    assert "budget_note_date" not in meta              # retried next run


def test_every_dm_starts_with_the_agent_mark(cfg):
    from cdo_agent.runner import Ctx
    slack = FakeSlack()
    ctx = Ctx(cfg=cfg, store=None, jira=None, slack=slack, claude=None,
              now=None, dry_run=False, slack_user_id="U1")
    ctx.dm("hello")
    ctx.dm("in thread", ("D1", "1.0"))
    assert [p[1] for p in slack.posts] == [f"{AGENT_MARK}hello", f"{AGENT_MARK}in thread"]


def test_investigation_downloads_attachments_into_the_ticket_folder_and_lists_them(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))
    jira, claude = FakeJira(), FakeClaude()
    jira.issues["MES-1"] = {"key": "MES-1", "fields": {"summary": "s", "assignee": None, "attachment": [
        {"id": "77", "filename": "shot.png", "mimeType": "image/png", "size": 3,
         "created": "2026-10-06T10:00:00.000+0200", "author": {"displayName": "Felipe"}}]}}
    run_once(_ctx(cfg, store, jira=jira, claude=claude))
    saved = store.dir("MES-1") / "attachments" / "77-shot.png"
    assert saved.read_bytes() == b"png"
    assert str(saved) in claude.calls[0]["prompt"] and "look at every image" in claude.calls[0]["prompt"].lower()


def test_attachment_trouble_never_blocks_the_investigation(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))
    jira, claude = FakeJira(), FakeClaude()
    jira.issues["MES-1"] = {"key": "MES-1", "fields": {"summary": "s", "assignee": None, "attachment": "not-a-list"}}
    run_once(_ctx(cfg, store, jira=jira, claude=claude))
    assert store.load("MES-1").step == "gate1_pending"


def test_review_messages_go_to_the_review_channel_when_one_is_set(cfg):
    from dataclasses import replace
    slack = FakeSlack()
    ctx = Ctx(cfg=replace(cfg, review_channel_id="C0EXAMPLE1"), store=None, jira=None, slack=slack, claude=None,
              now=None, dry_run=False, slack_user_id="U1")
    ctx.dm("hello")
    ctx.dm("reply", ("C0EXAMPLE1", "1.0"))
    assert [(p[0], p[2]) for p in slack.posts] == [("C0EXAMPLE1", None), ("C0EXAMPLE1", "1.0")]


def test_without_a_review_channel_messages_go_to_the_person_by_dm(cfg):
    slack = FakeSlack()
    ctx = Ctx(cfg=cfg, store=None, jira=None, slack=slack, claude=None, now=None, dry_run=False, slack_user_id="U1")
    ctx.dm("hello")
    assert slack.posts[0][0] == "U1"


def test_slack_intake_keeps_the_message_link_and_the_investigation_gets_it(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    meta = store.read_meta()
    meta["last_slack_read_at"] = (NOW - timedelta(hours=3)).isoformat()
    store.write_meta(meta)
    link = "https://chat.example.com/archives/C1/p100"
    items = [{"channel": "C1", "ts": "1.0", "jira_key": "MES-5", "summary": "x", "permalink": link}]
    run_once(_ctx(cfg, store, claude=FakeClaude(slack=json.dumps(items))))
    assert store.load("MES-5").source_link == link
    st = store.load("MES-5")
    st.step, st.ticket_type = "classified", "bug"
    store.save(st)
    claude = FakeClaude()
    run_once(_ctx(cfg, store, claude=claude, now=NOW + timedelta(minutes=30)))
    investigate_prompt = [c["prompt"] for c in claude.calls if c["prompt"].startswith("Investigate")][0]
    assert link in investigate_prompt



def _control_ctx(cfg, store, slack, claude=None, now=NOW):
    from dataclasses import replace
    return Ctx(cfg=replace(cfg, review_channel_id="C0REVIEW"), store=store, jira=FakeJira(), slack=slack,
               claude=claude or FakeClaude(), now=now, dry_run=False)


def _seed_control(store, read_ts="1000.0"):
    _seed(store)
    meta = store.read_meta()
    meta["control_read_ts"] = read_ts
    store.write_meta(meta)


def test_stop_all_from_me_pauses_the_agent_and_confirms_in_the_thread(cfg):
    store = StateStore(cfg.state_dir)
    _seed_control(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))
    slack, claude = FakeSlack(), FakeClaude()
    slack.channel_messages = [{"ts": "1001.0", "user": "U1", "text": "stop all"}]
    run_once(_control_ctx(cfg, store, slack, claude))
    assert store.read_meta()["paused"] is True
    assert claude.calls == []                                   # nothing else ran
    assert slack.posts[-1][0] == "C0REVIEW" and slack.posts[-1][2] == "1001.0"
    assert "stopped" in slack.posts[-1][1].lower() and "resume all" in slack.posts[-1][1]
    assert store.load("MES-1").step == "classified"


def test_resume_all_starts_it_again_in_the_same_run(cfg):
    store = StateStore(cfg.state_dir)
    _seed_control(store)
    meta = store.read_meta(); meta["paused"] = True; store.write_meta(meta)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))
    slack, claude = FakeSlack(), FakeClaude()
    slack.channel_messages = [{"ts": "1001.0", "user": "U1", "text": "Resume all"}]
    run_once(_control_ctx(cfg, store, slack, claude))
    assert store.read_meta()["paused"] is False
    assert store.load("MES-1").step == "gate1_pending"          # work continued
    assert any("resumed" in p[1].lower() for p in slack.posts)


def test_a_paused_agent_stays_paused_without_new_commands(cfg):
    store = StateStore(cfg.state_dir)
    _seed_control(store)
    meta = store.read_meta(); meta["paused"] = True; store.write_meta(meta)
    slack, claude = FakeSlack(), FakeClaude()
    run_once(_control_ctx(cfg, store, slack, claude))
    assert claude.calls == [] and slack.posts == []


def test_only_my_exact_commands_after_the_last_read_count(cfg):
    store = StateStore(cfg.state_dir)
    _seed_control(store)
    slack = FakeSlack()
    slack.channel_messages = [
        {"ts": "999.0", "user": "U1", "text": "stop CDO"},                       # before the last read
        {"ts": "1001.0", "user": "U2", "text": "stop CDO"},                      # someone else
        {"ts": "1002.0", "user": "U1", "bot_id": "B1", "text": "stop CDO"},      # a bot
        {"ts": "1003.0", "user": "U1", "text": "should we stop CDO today?"},     # not a command
    ]
    run_once(_control_ctx(cfg, store, slack))
    assert store.read_meta().get("paused") is not True
    assert store.read_meta()["control_read_ts"] == "1003.0"


def test_status_cdo_replies_with_state_and_changes_nothing(cfg):
    store = StateStore(cfg.state_dir)
    _seed_control(store)
    store.save(TicketState("MES-1", step="gate1_pending", ticket_type="bug"))
    slack = FakeSlack()
    slack.channel_messages = [{"ts": "1001.0", "user": "U1", "text": "status CDO"}]
    run_once(_control_ctx(cfg, store, slack, FakeClaude()))
    reply = [p for p in slack.posts if p[2] == "1001.0"][0][1]
    assert "running" in reply.lower() and "MES-1" in reply and "$" in reply
    assert store.read_meta().get("paused") is not True


def test_first_run_starts_reading_commands_from_now(cfg):
    from dataclasses import replace
    store = StateStore(cfg.state_dir)
    slack = FakeSlack()
    slack.channel_messages = [{"ts": "1001.0", "user": "U1", "text": "stop CDO"}]
    run_once(Ctx(cfg=replace(cfg, review_channel_id="C0REVIEW"), store=store, jira=FakeJira(), slack=slack,
                 claude=FakeClaude(), now=NOW, dry_run=False))
    assert store.read_meta().get("paused") is not True and "control_read_ts" in store.read_meta()


def test_an_unrecognised_reply_gets_one_hint_and_nothing_else_happens(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    jira, slack, claude = FakeJira(), FakeSlack(), FakeClaude()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "plain English"}]
    run_once(_ctx(cfg, store, jira, slack, claude))
    hints = [p for p in slack.posts if p[2] == "1001.0" and "didn't act" in p[1]]
    assert len(hints) == 1 and "change:" in hints[0][1] and "approve" in hints[0][1]
    assert store.load("MES-1").step == "gate1_pending" and jira.comments == []
    assert [c for c in claude.calls if not c["prompt"].startswith("Reply intent")] == []   # only the intent read
    run_once(_ctx(cfg, store, jira, slack, claude, now=NOW + timedelta(minutes=30)))   # same reply again
    assert len([p for p in slack.posts if "didn't act" in p[1]]) == 1                   # no second hint


def test_others_messages_and_my_valid_replies_get_no_hint(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    slack = FakeSlack()
    slack.thread_replies = [{"ts": "1003.0", "user": "U2", "text": "nice"},
                            {"ts": "1004.0", "user": "U1", "bot_id": "B1", "text": "bot text"}]
    run_once(_ctx(cfg, store, slack=slack))
    assert not [p for p in slack.posts if "didn't act" in p[1]]



def _classified(store):
    store.save(TicketState("MES-1", step="classified", ticket_type="bug", summary="s"))


def test_plan_check_in_comes_first_and_waits_for_ok(cfg):
    from dataclasses import replace
    store = StateStore(cfg.state_dir)
    _seed(store)
    _classified(store)
    slack, claude = FakeSlack(), FakeClaude()
    c = replace(cfg, checkins=("plan",))
    run_once(_ctx(c, store, slack=slack, claude=claude))
    st = store.load("MES-1")
    assert st.step == "plan_pending" and claude.calls[0]["prompt"].startswith("PLAN ONLY")
    assert any("carrier callbacks" in p[1] for p in slack.posts) and any("`ok`" in p[1] for p in slack.posts)
    run_once(_ctx(c, store, slack=slack, claude=claude, now=NOW + timedelta(minutes=30)))   # no reply yet
    assert store.load("MES-1").step == "plan_pending" and len(claude.calls) == 1
    slack.thread_replies = [{"ts": "9999.0", "user": "U1", "text": "ok"}]
    run_once(_ctx(c, store, slack=slack, claude=claude, now=NOW + timedelta(minutes=60)))
    st = store.load("MES-1")
    assert st.step == "gate1_pending" and st.plan_ok is True
    assert claude.calls[-1]["prompt"].startswith("Investigate") and st.gate1["ts"] == "2001.0"   # same thread


def test_plan_change_reworks_the_plan_and_skip_stops(cfg):
    from dataclasses import replace
    store = StateStore(cfg.state_dir)
    _seed(store)
    _classified(store)
    slack, claude = FakeSlack(), FakeClaude()
    c = replace(cfg, checkins=("plan",))
    run_once(_ctx(c, store, slack=slack, claude=claude))
    slack.thread_replies = [{"ts": "9999.0", "user": "U1", "text": "change: also check the webhook logs"}]
    run_once(_ctx(c, store, slack=slack, claude=claude, now=NOW + timedelta(minutes=30)))
    assert store.load("MES-1").step == "plan_pending"
    assert "also check the webhook logs" in claude.calls[-1]["prompt"] and claude.calls[-1]["prompt"].startswith("PLAN ONLY")
    slack.thread_replies.append({"ts": "99999.0", "user": "U1", "text": "skip"})
    run_once(_ctx(c, store, slack=slack, claude=claude, now=NOW + timedelta(minutes=60)))
    assert store.load("MES-1").step == "skipped_by_user"


def test_ask_when_unsure_posts_on_its_own_only_when_verified_and_high_confidence(cfg):
    from dataclasses import replace
    for confidence, unverified, posted in (("high", 0, True), ("high", 2, False), ("medium", 0, False)):
        store = StateStore(cfg.state_dir / f"{confidence}{unverified}")
        _seed(store)
        _classified(store)
        jira = FakeJira()
        run_once(_ctx(replace(cfg, attention={"jira_comment": "ask_when_unsure"}), store, jira=jira,
                      claude=FakeClaude(confidence=confidence, unverified=unverified)))
        st = store.load("MES-1")
        assert (len(jira.comments) == 1) is posted, (confidence, unverified)
        assert st.step == ("gate1_done" if posted else "gate1_pending")


def test_just_tell_me_posts_unless_confidence_is_low_and_says_so(cfg):
    from dataclasses import replace
    for confidence, posted in (("medium", True), ("low", False)):
        store = StateStore(cfg.state_dir / confidence)
        _seed(store)
        _classified(store)
        jira, slack = FakeJira(), FakeSlack()
        run_once(_ctx(replace(cfg, attention={"jira_comment": "just_tell_me"}), store, jira=jira, slack=slack,
                      claude=FakeClaude(confidence=confidence)))
        assert (len(jira.comments) == 1) is posted
        if posted:
            assert any("on its own" in p[1] for p in slack.posts)


def test_auto_post_in_dry_run_posts_nothing(cfg):
    from dataclasses import replace
    store = StateStore(cfg.state_dir)
    _seed(store)
    _classified(store)
    jira = FakeJira()
    run_once(_ctx(replace(cfg, attention={"jira_comment": "just_tell_me"}), store, jira=jira,
                  claude=FakeClaude(confidence="high", unverified=0), dry_run=True))
    assert jira.comments == [] and store.load("MES-1").step == "gate1_done_dry_run"


class SlowClaude(FakeClaude):
    """Investigations take a moment; records how many ran at the same time and the budget each was given."""

    def __init__(self, **kw):
        super().__init__(**kw)
        import threading
        self.lock, self.running, self.max_running, self.budgets = threading.Lock(), 0, 0, []

    def __call__(self, prompt, model, **kw):
        import time
        heavy = prompt.startswith("Investigate")
        if heavy:
            with self.lock:
                self.running += 1
                self.max_running = max(self.max_running, self.running)
                self.budgets.append(kw.get("max_budget_usd"))
            time.sleep(0.2)
        try:
            return super().__call__(prompt, model, **kw)
        finally:
            if heavy:
                with self.lock:
                    self.running -= 1


def test_up_to_max_parallel_investigations_run_at_once_and_share_the_budget(cfg):
    from dataclasses import replace
    store = StateStore(cfg.state_dir)
    _seed(store)
    for k in ("MES-1", "MES-2", "MES-3", "MES-4"):
        store.save(TicketState(k, step="classified", ticket_type="bug", summary="s"))
    claude, slack = SlowClaude(), FakeSlack()
    run_once(_ctx(replace(cfg, max_parallel=3), store, slack=slack, claude=claude))
    assert claude.max_running == 3
    assert all(store.load(k).step == "gate1_pending" for k in ("MES-1", "MES-2", "MES-3", "MES-4"))
    assert max(claude.budgets) <= cfg.daily_cap_usd / 3 + 1e-9          # each gets a share of what's left
    lines = (store.costs_path).read_text().splitlines()
    assert len(lines) == 4 and all(json.loads(l)["step"] == "investigate" for l in lines)
    assert len({p[0] for p in slack.posts if "Draft Jira comment" in p[1]}) == 1   # posts all went through


def test_max_parallel_1_keeps_investigations_one_at_a_time(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    for k in ("MES-1", "MES-2"):
        store.save(TicketState(k, step="classified", ticket_type="bug", summary="s"))
    claude = SlowClaude()
    run_once(_ctx(cfg, store, claude=claude))
    assert claude.max_running == 1


def _watch_cfg(cfg, monkeypatch):
    import dataclasses
    from pathlib import Path
    from cdo_agent.config import ValidationSettings
    cfg = dataclasses.replace(cfg, validation=ValidationSettings(
        canary_root=Path("."), projects={"hydra": {}, "messaging": {}}))
    store = StateStore(cfg.state_dir)
    monkeypatch.setattr(runner, "load_config", lambda root: cfg)
    monkeypatch.setattr(runner, "StateStore", lambda path: store)
    return store


def test_watch_cli_queues_a_ticket_with_its_check(tmp_path, monkeypatch, cfg):
    store = _watch_cfg(cfg, monkeypatch)
    assert runner.main(["--watch", "MES-1234", "--check", "backend:mes_1234_webhook", "--repo", "messaging"]) == 0
    st = store.load("MES-1234")
    assert st.step == "watching" and st.watch["check"] == "backend:mes_1234_webhook" and st.watch["repo"] == "messaging"
    assert runner.main(["--watch", "MES-1234", "--check", "nonsense"]) == 2


def test_watch_cli_needs_a_check_and_a_known_repo(monkeypatch, cfg):
    store = _watch_cfg(cfg, monkeypatch)
    assert runner.main(["--watch", "MES-1234"]) == 2
    assert runner.main(["--watch", "MES-1234", "--check", "backend:mes_1234_webhook", "--repo", "nope"]) == 2
    assert store.load("MES-1234") is None


def _auto_watch(cfg, on=True):
    import dataclasses
    return dataclasses.replace(cfg, validation=dataclasses.replace(cfg.validation, auto_watch=on))


def test_an_approved_fix_ticket_starts_watching_and_others_do_not(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="gate1_done", ticket_type="bug", needs_code_fix=True))
    store.save(TicketState("MES-2", step="gate1_done", ticket_type="question", needs_code_fix=False))
    run_once(_ctx(_auto_watch(cfg), store))
    assert store.load("MES-1").step == "watching" and store.load("MES-1").watch["check"] is None
    assert store.load("MES-2").step == "gate1_done"


def test_rewatch_updates_the_check_and_keeps_progress(monkeypatch, cfg, capsys):
    store = _watch_cfg(cfg, monkeypatch)
    st = TicketState("MES-1234", step="waiting_staging", source="manual")
    st.watch = {"since": "2026-01-01T00:00:00+00:00", "check": "backend:old", "repo": "hydra", "mr": {"iid": 7},
                "told": ["preview_green"], "runs": {"preview": "x"}, "failed": False}
    store.save(st)
    assert runner.main(["--watch", "MES-1234", "--check", "backend:new", "--repo", "messaging"]) == 0
    got = store.load("MES-1234")
    assert got.step == "waiting_staging"
    assert got.watch["check"] == "backend:new" and got.watch["repo"] == "messaging"
    assert got.watch["mr"] == {"iid": 7} and got.watch["told"] == ["preview_green"]
    assert got.watch["runs"] == {"preview": "x"} and got.watch["since"] == "2026-01-01T00:00:00+00:00"
    assert "MES-1234: check updated" in capsys.readouterr().out
    # repo omitted keeps the existing repo
    assert runner.main(["--watch", "MES-1234", "--check", "backend:newer"]) == 0
    got = store.load("MES-1234")
    assert got.watch["check"] == "backend:newer" and got.watch["repo"] == "messaging"


def test_watch_refuses_a_ticket_still_before_gate1(monkeypatch, cfg, capsys):
    store = _watch_cfg(cfg, monkeypatch)
    store.save(TicketState("MES-1234", step="investigating", source="manual"))
    assert runner.main(["--watch", "MES-1234", "--check", "backend:x"]) == 2
    got = store.load("MES-1234")
    assert got.step == "investigating" and not got.watch
    assert "MES-1234 is still in investigating; finish or skip it first" in capsys.readouterr().err


def test_check_or_repo_without_watch_is_an_error(monkeypatch, cfg, capsys):
    _watch_cfg(cfg, monkeypatch)
    assert runner.main(["--check", "backend:x"]) == 2
    assert "--watch" in capsys.readouterr().err
    assert runner.main(["--repo", "hydra"]) == 2


# --- final review fixes ----------------------------------------------------------------------------------------

def test_auto_watch_is_off_by_default(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="gate1_done", ticket_type="bug", needs_code_fix=True))
    run_once(_ctx(cfg, store))
    assert store.load("MES-1").step == "gate1_done" and not store.load("MES-1").watch


def test_gate1_approve_moves_the_reply_baseline_to_the_decision(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    slack = FakeSlack()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(cfg, store, FakeJira(), slack))
    assert float(store.load("MES-1").gate1["last_seen_ts"]) >= 1003.0


def test_rewatch_from_a_finished_step_starts_a_fresh_watch(monkeypatch, cfg, capsys):
    store = _watch_cfg(cfg, monkeypatch)
    for step in ("validated", "needs_you"):
        st = TicketState("MES-1234", step=step, source="manual")
        st.gate1 = {"channel": "D1", "ts": "100.0", "last_seen_ts": "110.0"}
        st.watch = {"since": "2026-01-01T00:00:00+00:00", "check": "backend:old", "repo": "messaging",
                    "mr": {"iid": 7}, "told": ["no_mr"], "runs": {"staging": "x"}, "posted": {"staging": "x"},
                    "failed": True}
        store.save(st)
        assert runner.main(["--watch", "MES-1234", "--check", "backend:new"]) == 0
        got = store.load("MES-1234")
        assert got.step == "watching" and got.watch["check"] == "backend:new" and got.watch["repo"] == "messaging"
        assert got.watch["mr"] is None and got.watch["told"] == [] and got.watch["failed"] is False
        assert got.watch["runs"] == {"staging": "x"} and got.watch["posted"] == {"staging": "x"}
        assert float(got.gate1["last_seen_ts"]) > 110.0


def test_status_leaves_out_validated_tickets(cfg):
    store = StateStore(cfg.state_dir)
    _seed_control(store)
    store.save(TicketState("MES-1", step="validated", ticket_type="bug"))
    store.save(TicketState("MES-2", step="watching", ticket_type="bug"))
    text = runner._status_text(_ctx(cfg, store), store.read_meta())
    assert "MES-1" not in text and "MES-2: watching" in text


def test_approve_is_retried_once_if_publish_fails_after_the_comment(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    jira, slack = FakeJira(), FakeSlack()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "approve"}]

    def broken(*a, **k):
        raise RuntimeError("Jira 503")
    real_assign, jira.assign = jira.assign, broken
    run_once(_ctx(cfg, store, jira, slack))
    st = store.load("MES-1")
    assert st.step == "gate1_pending" and st.gate1["last_seen_ts"] == "1002.0" and len(jira.comments) == 1

    jira.assign = real_assign
    run_once(_ctx(cfg, store, jira, slack))
    assert store.load("MES-1").step == "gate1_done" and len(jira.comments) == 1


def _data_change_ticket(jira, key, summary, description=""):
    jira.issues[key] = {"key": key, "fields": {"summary": summary, "description": description, "assignee": None,
                                               "status": {"name": "To Do"}, "issuetype": {"name": "CDO"}}}


def test_data_change_ticket_is_skipped_before_any_claude_call(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    jira, slack, claude = FakeJira(), FakeSlack(), FakeClaude()
    _data_change_ticket(jira, "MES-7", "Customer help", "Please delete all messages for this customer on staging")
    jira.search_results = [[], [{"key": "MES-7", "fields": {"assignee": None}}]]
    run_once(_ctx(cfg, store, jira, slack, claude))
    st = store.load("MES-7")
    assert st.step == "skipped_needs_human" and st.ticket_type == "data_change"
    assert "please delete" in st.reason.lower() and claude.calls == [] and jira.comments == []
    assert ":no_entry:" in slack.posts[0][1] and "*MES-7* asks for a customer data change" in slack.posts[0][1]
    text = slack.posts[0][1].removeprefix(AGENT_MARK)
    assert text.startswith(":no_entry: *MES-7* asks for a customer data change (")
    assert "). Only a human handles that, so I've skipped it." in text
    assert "the bot never does" not in text and ".)" not in text and ");" not in text


def test_data_change_message_cleans_the_reason(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    jira, slack = FakeJira(), FakeSlack()
    jira.search_results = [[], [{"key": "MES-8", "fields": {"assignee": None}}]]
    claude = FakeClaude(classify='{"type": "data_change", "reason": "asks to purge a contact, must be handled by a human."}')
    run_once(_ctx(cfg, store, jira, slack, claude))
    text = slack.posts[0][1].removeprefix(AGENT_MARK)
    assert text.startswith(":no_entry: *MES-8* asks for a customer data change (asks to purge a contact, "
                           "must be handled by a human). Only a human handles that, so I've skipped it.")


def test_haiku_data_change_classification_is_skipped_the_same_way(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    jira, slack = FakeJira(), FakeSlack()
    jira.search_results = [[], [{"key": "MES-8", "fields": {"assignee": None}}]]
    claude = FakeClaude(classify='{"type": "data_change", "reason": "asks to purge a contact"}')
    run_once(_ctx(cfg, store, jira, slack, claude))
    st = store.load("MES-8")
    assert st.step == "skipped_needs_human" and st.ticket_type == "data_change"
    assert ":no_entry:" in slack.posts[0][1] and jira.comments == []


def test_data_change_in_a_comment_is_also_caught(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    jira, claude = FakeJira(), FakeClaude()
    jira.issues["MES-9"] = {"key": "MES-9", "fields": {
        "summary": "Odd thing", "description": "x", "assignee": None, "status": {"name": "To Do"},
        "issuetype": {"name": "CDO"},
        "comment": {"total": 1, "comments": [{"author": {"displayName": "A"}, "created": "2026-10-01T10:00",
                                              "body": "Can you remove the conversations for line 123"}]}}}
    jira.search_results = [[], [{"key": "MES-9", "fields": {"assignee": None}}]]
    run_once(_ctx(cfg, store, jira, claude=claude))
    assert store.load("MES-9").step == "skipped_needs_human" and claude.calls == []


def test_change_reply_asking_for_a_data_change_is_not_reworked(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    slack, claude = FakeSlack(), FakeClaude()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "change: also delete the messages for line 5"}]
    run_once(_ctx(cfg, store, slack=slack, claude=claude))
    st = store.load("MES-1")
    assert st.step == "skipped_needs_human" and claude.calls == []
    assert "human-only" in slack.posts[-1][1] and slack.posts[-1][2] == "1001.0"
    assert any("data change" in h["event"] for h in st.history)


def test_plan_change_reply_asking_for_a_data_change_is_not_reworked(cfg):
    from dataclasses import replace
    store = StateStore(cfg.state_dir)
    _seed(store)
    _classified(store)
    slack, claude = FakeSlack(), FakeClaude()
    c = replace(cfg, checkins=("plan",))
    run_once(_ctx(c, store, slack=slack, claude=claude))
    n = len(claude.calls)
    slack.thread_replies = [{"ts": "9999.0", "user": "U1", "text": "change: please update the contact's number in prod"}]
    run_once(_ctx(c, store, slack=slack, claude=claude, now=NOW + timedelta(minutes=30)))
    assert store.load("MES-1").step == "skipped_needs_human" and len(claude.calls) == n
    assert "human-only" in slack.posts[-1][1]


def test_untracked_slack_request_for_a_data_change_is_marked(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    meta = store.read_meta()
    meta["last_slack_read_at"] = (NOW - timedelta(hours=3)).isoformat()
    store.write_meta(meta)
    items = [{"channel": "C1", "ts": "2.0", "jira_key": None, "summary": "please delete the messages for line 9",
              "permalink": "https://p"},
             {"channel": "C1", "ts": "3.0", "jira_key": None, "summary": "sms stuck pending", "permalink": "https://q"}]
    slack = FakeSlack()
    run_once(_ctx(cfg, store, slack=slack, claude=FakeClaude(slack=json.dumps(items))))
    texts = [p[1] for p in slack.posts]
    assert any("line 9" in t and "(data change: human only)" in t for t in texts)
    assert not any("sms stuck" in t and "data change" in t for t in texts)


def test_slack_intake_skips_release_bot_announcements(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    meta = store.read_meta()
    meta["last_slack_read_at"] = (NOW - timedelta(hours=3)).isoformat()
    store.write_meta(meta)
    items = [{"channel": "C1", "ts": "1.0", "user": "U0AF86JDNCE", "jira_key": "MES-7", "summary": "x", "permalink": ""},
             {"channel": "C1", "ts": "2.0", "user": "U9", "jira_key": None, "summary": "Releasing messaging to prod",
              "permalink": ""}]
    slack = FakeSlack()
    run_once(_ctx(cfg, store, slack=slack, claude=FakeClaude(slack=json.dumps(items))))
    assert not store.exists("MES-7")
    assert not any("Releasing messaging" in p[1] for p in slack.posts)


class UsageClaude(FakeClaude):
    def __call__(self, prompt, model, **kw):
        res = super().__call__(prompt, model, **kw)
        return ClaudeResult(res.text, res.cost_usd, res.denied_tools, input_tokens=100, output_tokens=20,
                            cache_read_input_tokens=300, cache_creation_input_tokens=40, num_turns=4,
                            model_usage={model: {"costUSD": res.cost_usd}})


def test_cost_line_has_route_usage_and_outcome_fields(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))
    run_once(_ctx(cfg, store, claude=UsageClaude()))
    line = json.loads(store.costs_path.read_text().splitlines()[0])
    assert line["step"] == "investigate" and line["outcome"] == "ok"
    assert line["budget_band"] == "normal" and line["budget_decision"] == "allowed"
    assert line["escalated"] is False and line["route_reason"] == "default"
    assert line["spent_before_usd"] == 0 and line["call_cap_usd"] > 0
    assert (line["input_tokens"], line["output_tokens"]) == (100, 20)
    assert (line["cache_read_input_tokens"], line["cache_creation_input_tokens"]) == (300, 40)
    assert line["num_turns"] == 4 and line["model_usage"] == {"opus": {"costUSD": 1.0}}


class BudgetSpy(FakeClaude):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.caps = []

    def __call__(self, prompt, model, **kw):
        self.caps.append(kw.get("max_budget_usd"))
        return super().__call__(prompt, model, **kw)


def test_each_call_gets_its_step_cap_not_the_whole_remaining_budget(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="new", ticket_type="bug"))
    spy = BudgetSpy()
    run_once(_ctx(cfg, store, claude=spy))
    run_once(_ctx(cfg, store, claude=spy, now=NOW + timedelta(minutes=30)))
    assert spy.caps[0] == 0.10 and spy.caps[1] == 4.0


def test_step_cap_is_limited_by_what_is_left_and_split_between_workers(cfg):
    from dataclasses import replace
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))
    spy = BudgetSpy()
    run_once(_ctx(replace(cfg, daily_cap_usd=3.0), store, claude=spy))   # 3.0 left, investigate cap 4.0
    assert spy.caps == [3.0]
    runner_ctx = _ctx(replace(cfg, daily_cap_usd=3.0), store, claude=spy)
    runner_ctx.budget_share = 3
    spy.caps.clear()
    runner._ask_claude(runner_ctx, "investigate", "MES-1", "p", store.dir("MES-1"), deny=("Bash",))
    assert spy.caps == [pytest.approx(2.0 / 3)]    # 3.0 cap - 1.0 spent by the first call, split 3 ways


def test_timeout_charges_the_step_cap_not_the_remaining_budget(cfg):
    import subprocess
    from cdo_agent.claude_call import ClaudeError, run_claude

    def slow(c, **k):
        raise subprocess.TimeoutExpired(c, 1)

    store = StateStore(cfg.state_dir)
    _seed(store)
    ctx = _ctx(cfg, store, claude=lambda *a, **k: run_claude(*a, runner=slow, **k))
    with pytest.raises(ClaudeError):
        runner._ask_claude(ctx, "classify", "MES-1", "p", store.dir("MES-1"), deny=("Bash",))
    line = json.loads(store.costs_path.read_text().splitlines()[0])
    assert line["cost_usd"] == 0.10 and line["outcome"] == "error" and line["call_cap_usd"] == 0.10


def _queued_ticket(cfg, monkeypatch):
    """A classified ticket whose investigation reaches _ask_claude while the day is over budget (the race the
    band pre-check can't see): route() says queued and _ask_claude raises BudgetQueued."""
    from cdo_agent import budget
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug", summary="s"))
    budget.record(store.costs_path, key="X", step="investigate", model="m", effort=None, cost_usd=19.0, now=NOW)
    monkeypatch.setattr(runner, "_band", lambda ctx: "normal")
    return store


def test_a_queued_call_is_not_a_failure_and_the_ticket_waits(cfg, monkeypatch):
    store = _queued_ticket(cfg, monkeypatch)
    claude = FakeClaude()
    for n in range(3):  # more runs than max_failures
        ctx = _ctx(cfg, store, claude=claude, now=NOW + timedelta(minutes=30 * n))
        run_once(ctx)
    st = store.load("MES-1")
    assert st.failures == 0 and st.step == "investigating" and claude.calls == []
    assert any("budget" in m and "waits" in m for m in ctx.log)
    assert not any("error" in h["event"] for h in st.history)


def test_a_queued_call_is_logged_once_in_the_ticket_history(cfg, monkeypatch):
    store = _queued_ticket(cfg, monkeypatch)
    for n in range(3):
        run_once(_ctx(cfg, store, now=NOW + timedelta(minutes=30 * n)))
    waits = [h for h in store.load("MES-1").history if "waits for budget" in h["event"]]
    assert len(waits) == 1


def test_a_queued_call_does_not_reset_earlier_failures(cfg, monkeypatch):
    store = _queued_ticket(cfg, monkeypatch)
    st = store.load("MES-1")
    st.failures = 2
    store.save(st)
    run_once(_ctx(cfg, store))
    assert store.load("MES-1").failures == 2 and store.load("MES-1").step == "investigating"


def test_the_repo_from_result_json_is_kept_in_the_state_and_a_rework_refreshes_it(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug"))
    slack, claude = FakeSlack(), FakeClaude(repo="messaging", rework_marker="NOTE", rework_repo="hydra")
    run_once(_ctx(cfg, store, slack=slack, claude=claude))
    st = store.load("MES-1")
    assert st.repo == "messaging" and st.needs_code_fix is True
    slack.thread_replies = [{"ts": "3000.0", "user": "U1", "text": "change: NOTE"}]
    run_once(_ctx(cfg, store, slack=slack, claude=claude, now=NOW + timedelta(minutes=30)))
    assert store.load("MES-1").repo == "hydra"


def test_phase2_flag_turns_phase2_on_in_memory_for_one_run(cfg, monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(runner, "load_config", lambda root: cfg)
    for name in ("JiraClient", "SlackClient"):
        monkeypatch.setattr(runner, name, lambda *a, **k: None)
    monkeypatch.setattr(runner, "run_once", lambda ctx: seen.setdefault("enabled", ctx.cfg.phase2.enabled))
    assert cfg.phase2.enabled is False
    assert runner.main(["--dry-run", "--phase2"]) == 0
    assert seen["enabled"] is True
    assert "phase 2 on for this run only" in capsys.readouterr().out.lower()
    assert cfg.phase2.enabled is False            # the loaded settings object is untouched


def test_without_the_phase2_flag_the_settings_value_stands(cfg, monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(runner, "load_config", lambda root: cfg)
    for name in ("JiraClient", "SlackClient"):
        monkeypatch.setattr(runner, name, lambda *a, **k: None)
    monkeypatch.setattr(runner, "run_once", lambda ctx: seen.setdefault("enabled", ctx.cfg.phase2.enabled))
    assert runner.main(["--dry-run"]) == 0
    assert seen["enabled"] is False
    assert "phase 2" not in capsys.readouterr().out.lower()


def test_phase2_flag_leaves_settings_yaml_unchanged(cfg, monkeypatch):
    import hashlib
    settings = runner.ROOT / "config" / "settings.yaml"
    before = hashlib.sha256(settings.read_bytes()).hexdigest() if settings.exists() else None
    monkeypatch.setattr(runner, "load_config", lambda root: cfg)
    for name in ("JiraClient", "SlackClient"):
        monkeypatch.setattr(runner, name, lambda *a, **k: None)
    monkeypatch.setattr(runner, "run_once", lambda ctx: None)
    assert runner.main(["--dry-run", "--phase2"]) == 0
    after = hashlib.sha256(settings.read_bytes()).hexdigest() if settings.exists() else None
    assert before == after


def test_the_scheduled_launchd_command_never_passes_phase2():
    from cdo_agent import install_launchd
    src = Path(install_launchd.__file__).read_text() + (runner.ROOT / "install.sh").read_text()
    assert "--phase2" not in src


def test_a_change_sent_while_the_investigation_ran_is_used_next_run(cfg):
    # The MES-5405 case: `ok` on the plan, then a change: while the investigation runs, then the draft goes out.
    from dataclasses import replace
    store = StateStore(cfg.state_dir)
    _seed(store)
    _classified(store)
    slack, claude = FakeSlack(), FakeClaude(rework_marker="the fix is already staged")
    c = replace(cfg, checkins=("plan",))
    run_once(_ctx(c, store, slack=slack, claude=claude))                                  # plan check-in: 2001
    slack.thread_replies = [{"ts": "2001.5", "user": "U1", "text": "ok"}]
    run_once(_ctx(c, store, slack=slack, claude=claude, now=NOW + timedelta(minutes=5)))  # investigates, posts the draft
    st = store.load("MES-1")
    draft_ts = st.gate1["shown_ts"]
    assert st.step == "gate1_pending" and st.gate1["last_seen_ts"] == "2001.5" and float(draft_ts) > 2002.5
    slack.thread_replies.append({"ts": "2002.5", "user": "U1", "text": "change: the fix is already staged"})
    run_once(_ctx(c, store, slack=slack, claude=claude, now=NOW + timedelta(minutes=10)))
    st = store.load("MES-1")
    assert "the fix is already staged" in claude.calls[-1]["prompt"]                      # not skipped
    assert (store.dir("MES-1") / "draft_comment.md").read_text().startswith("# Reworked draft")
    assert st.gate1["last_seen_ts"] == "2002.5" and float(st.gate1["shown_ts"]) > float(draft_ts)
    n = len(claude.calls)
    run_once(_ctx(c, store, slack=slack, claude=claude, now=NOW + timedelta(minutes=15)))
    assert len(claude.calls) == n                                                         # used once, not again


def test_an_approve_sent_before_the_new_draft_is_not_used_and_the_person_is_told_once(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)
    jira, slack, claude = FakeJira(), FakeSlack(), FakeClaude()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "change: add the Datadog link"}]
    run_once(_ctx(cfg, store, jira, slack, claude))                                       # reworked draft: 2001
    slack.thread_replies.append({"ts": "2000.5", "user": "U1", "text": "approve"})        # sent while it reworked
    for minutes in (5, 10):
        run_once(_ctx(cfg, store, jira, slack, claude, now=NOW + timedelta(minutes=minutes)))
    st = store.load("MES-1")
    assert st.step == "gate1_pending" and jira.comments == []
    assert len([p for p in slack.posts if "came before my latest post" in p[1]]) == 1
    slack.thread_replies.append({"ts": "3000.0", "user": "U1", "text": "approve"})
    run_once(_ctx(cfg, store, jira, slack, claude, now=NOW + timedelta(minutes=15)))
    assert store.load("MES-1").step == "gate1_done" and len(jira.comments) == 1


def test_state_from_before_shown_ts_still_reads_replies_after_last_seen(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _pending(store)                                                                       # no shown_ts
    jira, slack = FakeJira(), FakeSlack()
    slack.thread_replies = [{"ts": "1003.0", "user": "U1", "text": "approve"}]
    run_once(_ctx(cfg, store, jira, slack))
    assert store.load("MES-1").step == "gate1_done" and len(jira.comments) == 1
