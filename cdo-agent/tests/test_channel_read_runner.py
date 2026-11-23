"""Team channels read with the bot's own token; the claude.ai connector only for channels it is not in."""
import json
from dataclasses import replace
from datetime import timedelta

from cdo_agent.runner import run_once
from cdo_agent.slack import SlackError
from cdo_agent.state import StateStore
from tests.test_runner import NOW, FakeClaude, FakeJira, FakeSlack, _ctx, _seed


class ChannelSlack(FakeSlack):
    def __init__(self, readable=None):
        super().__init__()
        self.readable = readable or {}  # channel -> messages; any other channel is "not in channel"
        self.read_channels = []

    def history(self, channel, oldest, cursor=None, limit=200, with_next=False):
        if channel not in self.readable:
            if channel.startswith("C0REVIEW") or channel == "D1":
                return ([], None) if with_next else []
            raise SlackError("conversations.history: not_in_channel")
        self.read_channels.append(channel)
        return (self.readable[channel], None) if with_next else self.readable[channel]

    def permalink(self, channel, ts):
        return f"https://slack/{channel}/{ts}"


def _setup(cfg, channels=(("qa-support", "C1"),), mode=None, hours=3):
    c = replace(cfg, slack_channels=channels)
    store = StateStore(c.state_dir)
    _seed(store)
    meta = store.read_meta()
    meta["last_slack_read_at"] = (NOW - timedelta(hours=hours)).isoformat()
    if mode:
        meta["slack_read_mode"] = mode
    store.write_meta(meta)
    return c, store


def _tagged(ts, text):
    return {"ts": ts, "user": "U9", "text": f"<@U1> {text}"}


def _slack_calls(claude):
    return [c for c in claude.calls if c["prompt"].startswith("Read-only task")]


def test_all_channels_readable_means_no_claude_call_and_the_window_moves(cfg):
    c, store = _setup(cfg)
    slack, claude = ChannelSlack({"C1": [_tagged("1.0", "MES-5 stuck"), _tagged("2.0", "please check sms")]}), FakeClaude()
    run_once(_ctx(c, store, slack=slack, claude=claude))
    assert _slack_calls(claude) == []
    assert store.load("MES-5").source == "slack" and store.load("MES-5").source_link == "https://slack/C1/1.0"
    assert any("please check sms" in p[1] for p in slack.posts)
    meta = store.read_meta()
    assert meta["last_slack_read_at"] == NOW.isoformat() and meta["slack_read_mode"] == "direct"


def test_unreadable_channel_falls_back_to_the_connector_for_that_channel_only(cfg):
    c, store = _setup(cfg, (("qa-support", "C1"), ("eng-messaging", "C2")))
    slack = ChannelSlack({"C1": [_tagged("1.0", "MES-5 stuck")]})
    items = [{"channel": "C2", "ts": "3.0", "jira_key": "MES-6", "summary": "x", "permalink": ""}]
    claude = FakeClaude(slack=json.dumps(items))
    run_once(_ctx(c, store, slack=slack, claude=claude))
    calls = _slack_calls(claude)
    assert len(calls) == 1 and "C2" in calls[0]["prompt"] and "C1" not in calls[0]["prompt"]
    assert store.exists("MES-5") and store.exists("MES-6")
    assert store.read_meta()["slack_read_mode"] == "mixed"


def test_all_channels_unreadable_is_the_old_connector_path(cfg):
    c, store = _setup(cfg)
    claude = FakeClaude(slack="[]")
    run_once(_ctx(c, store, slack=ChannelSlack(), claude=claude))
    assert len(_slack_calls(claude)) == 1 and store.read_meta()["slack_read_mode"] == "connector"


def test_window_stays_when_the_fallback_fails_and_direct_items_are_not_lost(cfg):
    c, store = _setup(cfg, (("qa-support", "C1"), ("eng-messaging", "C2")))
    slack = ChannelSlack({"C1": [_tagged("1.0", "MES-5 stuck")]})
    run_once(_ctx(c, store, slack=slack, claude=FakeClaude(slack="the connector is not authorized")))
    meta = store.read_meta()
    assert meta["last_slack_read_at"] == (NOW - timedelta(hours=3)).isoformat()
    assert meta["slack_read_failures"] == 1 and "slack_retry_at" in meta
    assert not store.exists("MES-5")                    # read again with the whole window next time


def test_direct_read_runs_again_after_half_an_hour_but_a_connector_read_waits_two_hours(cfg):
    c, store = _setup(cfg, mode="direct", hours=0.5)
    slack, claude = ChannelSlack({"C1": []}), FakeClaude()
    run_once(_ctx(c, store, slack=slack, claude=claude))
    assert slack.read_channels == ["C1"]
    c, store2 = _setup(replace(cfg, root=cfg.root / "x"), mode="mixed", hours=0.5)
    slack2 = ChannelSlack({"C1": []})
    run_once(_ctx(c, store2, slack=slack2, claude=claude))
    assert slack2.read_channels == []
