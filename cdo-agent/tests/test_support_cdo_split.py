"""Support work is always on in working hours; CDO work has its own switch (`stop CDO` / `resume CDO`).
`stop all` / `resume all` freeze everything, as `stop CDO` used to."""
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from cdo_agent import control, daily_status, intake
from cdo_agent.config import ConfigError, load_config
from cdo_agent.runner import Ctx, run_once
from cdo_agent.state import StateStore, TicketState
from tests.test_config import ENV, _root
from tests.test_runner import NOW, FakeClaude, FakeJira, FakeSlack, _control_ctx, _ctx, _seed, _seed_control
from tests.test_channel_read_runner import ChannelSlack, _tagged

SINCE = datetime(2026, 10, 6, 8, 0, tzinfo=timezone.utc)


# --- commands ---

@pytest.mark.parametrize("text,cmd", [
    ("stop CDO", "stop_cdo"), ("Resume cdo", "resume_cdo"), ("status CDO", "status"),
    ("stop all", "stop_all"), ("Resume ALL!", "resume_all"), ("status all", "status"),
    ("stop CDO :pause:", "stop_cdo"), ("stop everything", None), ("should we stop all today?", None),
    ("stop", None), ("stop support", None)])
def test_parse_command(text, cmd):
    assert control.parse_command(text) == cmd


def test_my_commands_returns_the_new_names():
    msgs = [{"ts": "2.0", "user": "U1", "text": "stop all"}, {"ts": "3.0", "user": "U1", "text": "resume CDO"}]
    assert control.my_commands(msgs, "U1", "1.0") == [("stop_all", "2.0"), ("resume_cdo", "3.0")]


@pytest.mark.parametrize("meta,text", [
    ({}, "Support: running, CDO: running"),
    ({"cdo_paused": True}, "Support: running, CDO: stopped"),
    ({"paused": True}, "Support: stopped (stop all), CDO: stopped (stop all)"),
    ({"paused": True, "cdo_paused": True}, "Support: stopped (stop all), CDO: stopped (stop all)")])
def test_switches_text(meta, text):
    assert control.switches_text(meta) == text


# --- config: which channel is for what ---

def test_channels_default_to_cdo_and_split_by_use(cfg):
    c = replace(cfg, slack_channels=(("qa-support", "S1"), ("eng-messaging", "C2"), ("other", "C3")),
                channel_use={"S1": "support", "C2": "cdo"})
    assert c.support_channels == (("qa-support", "S1"),)
    assert c.cdo_channels == (("eng-messaging", "C2"), ("other", "C3"))


def test_profile_use_marks_are_loaded_and_checked(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    c = load_config(root)
    assert [n for n, _ in c.support_channels] == ["qa-support"]
    assert [n for n, _ in c.cdo_channels] == ["eng-messaging", "eng-messaging-support"]
    p = root / "config" / "profile.yaml"
    p.write_text(p.read_text().replace("{name: qa-support, id: CC23SB3SS}",
                                       "{name: qa-support, id: CC23SB3SS, use: support}", 1)
                 .replace("use: support}", "use: sales}"))
    with pytest.raises(ConfigError, match="use"):
        load_config(root)


def test_a_profile_without_use_marks_treats_every_channel_as_cdo(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    p = root / "config" / "profile.yaml"
    p.write_text(p.read_text().replace(", use: support", ""))
    assert load_config(root).support_channels == ()


# --- Jira pickup ---

class QJira:
    def __init__(self, results):
        self.results, self.queries = results, []

    def search(self, jql):
        self.queries.append(jql)
        return self.results.pop(0)


def test_support_tickets_only_when_assigned_to_me_cdo_unassigned_or_mine(cfg):
    jira = QJira([
        [{"key": "MES-1", "fields": {"assignee": None}}, {"key": "MES-2", "fields": {"assignee": {"accountId": "me"}}},
         {"key": "MES-3", "fields": {"assignee": {"accountId": "x"}}}],
        [{"key": "MES-4", "fields": {"assignee": None}}, {"key": "MES-5", "fields": {"assignee": {"accountId": "x"}}}]])
    assert intake.collect_jira(jira, cfg, SINCE, True, "me") == ["MES-2", "MES-4"]


def test_the_cdo_query_is_left_out_when_cdo_is_off(cfg):
    jira = QJira([[{"key": "MES-2", "fields": {"assignee": {"accountId": "me"}}}]])
    assert intake.collect_jira(jira, cfg, SINCE, False, "me") == ["MES-2"]
    assert len(jira.queries) == 1 and "Support Ticket" in jira.queries[0]


def test_tickets_remember_their_issue_type(cfg):
    jira = QJira([[{"key": "MES-2", "fields": {"assignee": {"accountId": "me"}}}],
                  [{"key": "MES-4", "fields": {"assignee": None}}]])
    assert intake.collect_jira_typed(jira, cfg, SINCE, True, "me") == {"MES-2": "Support Ticket", "MES-4": "CDO"}


def test_run_adds_the_issue_type_to_the_state(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    jira = FakeJira()
    jira.search_results = [[{"key": "MES-2", "fields": {"assignee": {"accountId": "me"}}}],
                           [{"key": "MES-4", "fields": {"assignee": None}}]]
    run_once(_ctx(cfg, store, jira=jira))
    assert store.load("MES-2").issue_type == "Support Ticket" and store.load("MES-4").issue_type == "CDO"


def _cdo_off(store):
    meta = store.read_meta()
    meta["cdo_paused"] = True
    store.write_meta(meta)


def test_cdo_stopped_run_searches_support_only_and_still_picks_support_up(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    _cdo_off(store)
    jira, queries = FakeJira(), []
    jira.search = lambda jql: queries.append(jql) or [{"key": "MES-2", "fields": {"assignee": {"accountId": "me"}}}]
    run_once(_ctx(cfg, store, jira=jira))
    assert len(queries) == 1 and "Support Ticket" in queries[0]
    assert store.exists("MES-2")


# --- commands in the review channel ---

def _say(cfg, store, text, claude=None, ts="1001.0"):
    slack = FakeSlack()
    slack.channel_messages = [{"ts": ts, "user": "U1", "text": text}]
    run_once(_control_ctx(cfg, store, slack, claude or FakeClaude()))
    return slack


def test_stop_cdo_stops_only_cdo_and_support_keeps_going(cfg):
    store = StateStore(cfg.state_dir)
    _seed_control(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug", issue_type="CDO"))
    store.save(TicketState("MES-2", step="classified", ticket_type="bug", issue_type="Support Ticket"))
    claude = FakeClaude()
    slack = _say(cfg, store, "stop CDO", claude)
    meta = store.read_meta()
    assert meta["cdo_paused"] is True and not meta.get("paused")
    assert store.load("MES-1").step == "classified"          # frozen
    assert store.load("MES-2").step == "gate1_pending"       # advanced
    reply = [p for p in slack.posts if p[2] == "1001.0"][0][1]
    assert "CDO" in reply and "Support" in reply and "resume CDO" in reply


def test_resume_cdo_starts_cdo_again_in_the_same_run(cfg):
    store = StateStore(cfg.state_dir)
    _seed_control(store)
    _cdo_off(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug", issue_type="CDO"))
    slack = _say(cfg, store, "resume CDO")
    assert store.read_meta()["cdo_paused"] is False
    assert store.load("MES-1").step == "gate1_pending"
    assert any("resumed" in p[1].lower() for p in slack.posts)


def test_resume_cdo_while_stopped_by_stop_all_says_so_and_changes_nothing_else(cfg):
    store = StateStore(cfg.state_dir)
    _seed_control(store)
    meta = store.read_meta(); meta.update(paused=True, cdo_paused=True); store.write_meta(meta)
    slack = _say(cfg, store, "resume CDO")
    meta = store.read_meta()
    assert meta["paused"] is True and meta["cdo_paused"] is False
    reply = [p for p in slack.posts if p[2] == "1001.0"][0][1]
    assert "resume all" in reply


def test_stop_all_freezes_everything_support_too_but_direct_asks_still_run(cfg):
    store = StateStore(cfg.state_dir)
    _seed_control(store)
    store.save(TicketState("MES-2", step="classified", ticket_type="bug", issue_type="Support Ticket"))
    store.save(TicketState("MES-3", step="classified", ticket_type="bug", issue_type="Support Ticket", asked=True,
                           source="ask"))
    claude = FakeClaude()
    slack = _say(cfg, store, "stop all", claude)
    assert store.read_meta()["paused"] is True
    assert store.load("MES-2").step == "classified"
    assert store.load("MES-3").step != "classified"      # the direct ask moved
    reply = [p for p in slack.posts if p[2] == "1001.0"][0][1]
    assert "resume all" in reply and "still run" in reply


def test_resume_all_clears_the_all_stop_and_keeps_the_cdo_switch(cfg):
    store = StateStore(cfg.state_dir)
    _seed_control(store)
    meta = store.read_meta(); meta.update(paused=True, cdo_paused=True); store.write_meta(meta)
    slack = _say(cfg, store, "resume all")
    meta = store.read_meta()
    assert meta["paused"] is False and meta["cdo_paused"] is True
    reply = [p for p in slack.posts if p[2] == "1001.0"][0][1]
    assert "Support: running, CDO: stopped" in reply


def test_status_cdo_reports_both_switches(cfg):
    store = StateStore(cfg.state_dir)
    _seed_control(store)
    _cdo_off(store)
    slack = _say(cfg, store, "status CDO")
    reply = [p for p in slack.posts if p[2] == "1001.0"][0][1]
    assert "Support: running, CDO: stopped" in reply
    assert store.read_meta()["cdo_paused"] is True


# --- migration: the old `paused` key is the all-stop ---

def test_an_old_state_with_paused_true_stays_fully_stopped_after_the_upgrade(cfg):
    store = StateStore(cfg.state_dir)
    _seed_control(store)
    meta = store.read_meta(); meta["paused"] = True; store.write_meta(meta)   # no cdo_paused key, as on the live state
    store.save(TicketState("MES-2", step="classified", ticket_type="bug", issue_type="Support Ticket"))
    jira, queries = FakeJira(), []
    jira.search = lambda jql: queries.append(jql) or []
    slack, claude = FakeSlack(), FakeClaude()
    run_once(Ctx(cfg=replace(cfg, review_channel_id="C0REVIEW"), store=store, jira=jira, slack=slack, claude=claude,
                 now=NOW, dry_run=False))
    assert queries == [] and claude.calls == [] and store.load("MES-2").step == "classified"
    assert control.switches_text(store.read_meta()).startswith("Support: stopped")


# --- in-progress tickets while CDO is stopped ---

def _frozen_run(cfg, store, jira=None):
    _cdo_off(store)
    run_once(_ctx(cfg, store, jira=jira))


def test_a_cdo_ticket_in_progress_freezes_and_a_support_ticket_advances(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug", issue_type="CDO"))
    store.save(TicketState("MES-2", step="classified", ticket_type="bug", issue_type="Support Ticket"))
    _frozen_run(cfg, store)
    assert store.load("MES-1").step == "classified" and store.load("MES-2").step == "gate1_pending"


def test_an_unknown_type_is_looked_up_once_and_remembered(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-2", step="classified", ticket_type="bug"))      # a state from before issue_type
    jira = FakeJira()
    jira.issues["MES-2"] = {"key": "MES-2", "fields": {"summary": "s", "assignee": None, "status": {"name": "To Do"},
                                                       "issuetype": {"name": "Support Ticket"}}}
    _frozen_run(cfg, store, jira)
    st = store.load("MES-2")
    assert st.issue_type == "Support Ticket" and st.step == "gate1_pending"


def test_an_unknown_type_that_cannot_be_looked_up_counts_as_cdo(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-2", step="classified", ticket_type="bug"))

    class Down(FakeJira):
        def get_issue(self, key):
            raise RuntimeError("jira down")
    _frozen_run(cfg, store, Down())
    assert store.load("MES-2").step == "classified"


def test_a_cdo_ticket_the_person_asked_for_still_runs_before_gate1_while_cdo_is_stopped(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    store.save(TicketState("MES-1", step="classified", ticket_type="bug", issue_type="CDO", asked=True, source="ask"))
    _frozen_run(cfg, store)
    assert store.load("MES-1").step == "gate1_pending"


def test_tasks_are_not_cdo_work(cfg):
    store = StateStore(cfg.state_dir)
    _seed(store)
    st = TicketState("T-20261006-1", step="task_new", source="task", asked=True, summary="x")
    st.task = {"ask": "check sms"}
    st.gate1 = {"channel": "C0REVIEW", "ts": "999.0", "last_seen_ts": "999.0"}
    store.save(st)
    _cdo_off(store)
    claude = FakeClaude()
    run_once(_ctx(cfg, store, claude=claude))
    assert claude.calls                      # the task was worked on although CDO is stopped


# --- Slack intake ---

def _slack_window(store, hours=3):
    _seed(store)
    meta = store.read_meta()
    meta["last_slack_read_at"] = (NOW - timedelta(hours=hours)).isoformat()
    store.write_meta(meta)


CHANNELS = (("qa-support", "S1"), ("eng-messaging", "C2"))


def _split_cfg(cfg):
    return replace(cfg, slack_channels=CHANNELS, channel_use={"S1": "support"})


def test_support_reads_only_the_support_channel_and_cdo_the_rest(cfg):
    c = _split_cfg(cfg)
    store = StateStore(c.state_dir)
    _slack_window(store)
    slack = ChannelSlack({"S1": [_tagged("1.0", "MES-5 a")], "C2": [_tagged("2.0", "MES-6 b")]})
    run_once(_ctx(c, store, slack=slack))
    assert sorted(slack.read_channels) == ["C2", "S1"]
    assert store.exists("MES-5") and store.exists("MES-6")


def test_support_channel_ignores_the_cdo_group_tag_and_the_cdo_channel_takes_it(cfg):
    c = _split_cfg(cfg)
    store = StateStore(c.state_dir)
    _slack_window(store)
    group = {"ts": "1.0", "user": "U9", "text": f"<!subteam^{c.cdo_usergroup_id}> MES-5 a"}
    slack = ChannelSlack({"S1": [group], "C2": [dict(group, ts="2.0", text=group["text"].replace("MES-5", "MES-6"))]})
    run_once(_ctx(c, store, slack=slack))
    assert not store.exists("MES-5") and store.exists("MES-6")


def test_cdo_stopped_reads_only_the_support_channel_and_keeps_the_cdo_window(cfg):
    c = _split_cfg(cfg)
    store = StateStore(c.state_dir)
    _slack_window(store)
    old = store.read_meta()["last_slack_read_at"]
    _cdo_off(store)
    slack = ChannelSlack({"S1": [_tagged("1.0", "MES-5 a")], "C2": [_tagged("2.0", "MES-6 b")]})
    jira = FakeJira()
    jira.issues["MES-5"] = _issue("Support Ticket", {"accountId": "me"})
    run_once(_ctx(c, store, jira=jira, slack=slack))
    assert slack.read_channels == ["S1"] and store.exists("MES-5") and not store.exists("MES-6")
    meta = store.read_meta()
    assert meta["last_slack_read_at"] == NOW.isoformat() and meta["last_cdo_slack_read_at"] == old


def test_resume_cdo_reads_what_the_cdo_channels_got_while_stopped(cfg):
    c = _split_cfg(cfg)
    store = StateStore(c.state_dir)
    _slack_window(store, hours=3)
    old = store.read_meta()["last_slack_read_at"]
    meta = store.read_meta(); meta["last_cdo_slack_read_at"] = old; store.write_meta(meta)   # was stopped since then
    slack = ChannelSlack({"S1": [], "C2": [_tagged(f"{(NOW - timedelta(hours=2)).timestamp():.1f}", "MES-6 b")]})
    run_once(_ctx(c, store, slack=slack, now=NOW))
    assert store.exists("MES-6")
    assert store.read_meta()["last_cdo_slack_read_at"] == NOW.isoformat()


def _issue(kind, assignee=None, status="To Do"):
    return {"key": "MES-5", "fields": {"summary": "s", "assignee": assignee, "status": {"name": status},
                                       "issuetype": {"name": kind}}}


def _tagged_run(cfg, store, issue, cdo_stopped=False):
    c = _split_cfg(cfg)
    _slack_window(store)
    if cdo_stopped:
        _cdo_off(store)
    jira = FakeJira()
    jira.issues["MES-5"] = issue
    run_once(_ctx(c, store, jira=jira, slack=ChannelSlack({"S1": [_tagged("1.0", "MES-5 a")], "C2": []})))


def test_a_support_ticket_tagged_in_slack_is_added_only_when_assigned_to_me(cfg, tmp_path):
    s1 = StateStore(cfg.state_dir)
    _tagged_run(cfg, s1, _issue("Support Ticket", {"accountId": "me"}))
    assert s1.load("MES-5").issue_type == "Support Ticket"
    c2 = replace(cfg, root=tmp_path / "two")
    s2 = StateStore(c2.state_dir)
    _tagged_run(c2, s2, _issue("Support Ticket", None))
    assert not s2.exists("MES-5")


def test_a_cdo_ticket_tagged_in_slack_is_skipped_while_cdo_is_stopped(cfg):
    store = StateStore(cfg.state_dir)
    _tagged_run(cfg, store, _issue("CDO"), cdo_stopped=True)
    assert not store.exists("MES-5")


def test_a_person_not_in_the_cdo_group_gets_support_only(cfg):
    c = _split_cfg(cfg)
    store = StateStore(c.state_dir)
    _slack_window(store)
    slack = ChannelSlack({"S1": [_tagged("1.0", "MES-5 a")], "C2": [_tagged("2.0", "MES-6 b")]})
    slack.members = ["U2"]
    jira = FakeJira()
    jira.issues["MES-5"] = _issue("Support Ticket", {"accountId": "me"})
    run_once(_ctx(c, store, jira=jira, slack=slack))
    assert slack.read_channels == ["S1"] and store.exists("MES-5") and not store.exists("MES-6")


# --- daily status ---

def test_daily_status_still_goes_out_when_only_cdo_is_stopped_and_shows_both_switches(cfg):
    assert daily_status._due(cfg, {"cdo_paused": True}, NOW.replace(hour=23, minute=59))
    assert not daily_status._due(cfg, {"paused": True}, NOW.replace(hour=23, minute=59))
    msg = daily_status.build_message(cfg, [], StateStore(cfg.state_dir), "me", NOW,
                                     switches="Support: running, CDO: stopped")
    assert "Support: running, CDO: stopped" in msg
    msg = daily_status.build_message(cfg, [{"key": "MES-1", "fields": {"summary": "s", "assignee": None,
                                                                       "comment": {"comments": []}}}],
                                     StateStore(cfg.state_dir), "me", NOW, switches="Support: running, CDO: running")
    assert "Support: running, CDO: running" in msg


# --- wake while CDO is stopped ---

def _dormant(cfg, issue_type):
    from tests.test_idle_runner import TUE_0900, icfg, pending, reply, ts
    c = icfg(cfg)
    store = StateStore(c.state_dir)
    _seed_control(store)
    meta = store.read_meta(); meta["cdo_paused"] = True; store.write_meta(meta)
    pending(store, TUE_0900)
    st = store.load("MES-1")
    st.step, st.issue_type = "dormant", issue_type
    st.gate1["dormant_from"] = "gate1_pending"
    store.save(st)
    slack = FakeSlack()
    slack.channel_messages = [{"ts": ts(TUE_0900), "user": "U1", "text": "wake MES-1"}]
    run_once(_control_ctx(c, store, slack, now=TUE_0900 + timedelta(minutes=5)))
    return slack


def test_wake_of_a_cdo_ticket_says_it_waits_for_resume_cdo(cfg):
    assert any("resume CDO" in p[1] for p in _dormant(cfg, "CDO").posts)


def test_wake_of_a_support_ticket_has_no_stopped_note(cfg):
    assert not any("I'm stopped" in p[1] for p in _dormant(cfg, "Support Ticket").posts)
