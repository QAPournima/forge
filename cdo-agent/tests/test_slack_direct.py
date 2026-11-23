"""Reading the team channels with the bot's own token (no Claude call)."""
from datetime import datetime, timedelta, timezone

import pytest

from cdo_agent.slack import SlackError
from cdo_agent.slack_intake import due, flatten, read_direct

NOW = datetime(2026, 10, 6, 12, 0, tzinfo=timezone.utc)
CH = (("qa-support", "C1"),)


class HistSlack:
    def __init__(self, pages=None, errors=None):
        self.pages = pages or {}  # channel -> list of pages (each a list of messages)
        self.errors = errors or {}
        self.calls = []

    def history(self, channel, oldest, cursor=None, limit=200, with_next=False):
        self.calls.append((channel, oldest, cursor))
        if channel in self.errors:
            raise SlackError(f"conversations.history: {self.errors[channel]}")
        pages = self.pages.get(channel, [[]])
        i = int(cursor or 0)
        nxt = str(i + 1) if i + 1 < len(pages) else None
        return (pages[i], nxt) if with_next else pages[i]

    def permalink(self, channel, ts):
        return f"https://x/{channel}/{ts}"


def msg(ts="1.0", text="hi", **kw):
    return {"ts": ts, "user": "U9", "text": text, **kw}


def read(slack, group=None, channels=CH):
    return read_direct(slack, channels, NOW, "U1", group)


def test_mention_in_plain_text_builds_the_item():
    s = HistSlack({"C1": [[msg("5.0", "<@U1> MES-12 webhook\nid wrong", user="U7"), msg("6.0", "no mention")]]})
    items, bad = read(s)
    assert bad == [] and items == [{"channel": "C1", "ts": "5.0", "user": "U7", "permalink": "https://x/C1/5.0",
                                    "jira_key": "MES-12", "summary": "<@U1> MES-12 webhook id wrong"}]
    assert s.calls[0][1] == f"{NOW.timestamp():.6f}"


def test_mention_in_blocks_and_attachments_and_bot_id():
    rich = {"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": [
        {"type": "text", "text": "New Bug reported ABC-5 please "}, {"type": "user", "user_id": "U1"}]}]}
    section = {"type": "section", "text": {"type": "mrkdwn", "text": "Please <@U1|me> look"}}
    att = {"pretext": "bug", "fields": [{"title": "Owner", "value": "<@U1>"}]}
    att2 = {"fallback": "ping <@U1> now"}
    s = HistSlack({"C1": [[{"ts": "1.0", "bot_id": "B1", "text": "", "blocks": [rich]},
                           msg("2.0", "", blocks=[section]), msg("3.0", "", attachments=[att]),
                           msg("4.0", "x", attachments=[att2])]]})
    items, _ = read(s)
    assert [i["ts"] for i in items] == ["1.0", "2.0", "3.0", "4.0"]
    assert items[0]["user"] == "B1" and items[0]["jira_key"] == "ABC-5"


def test_text_repeated_in_blocks_is_counted_once():
    m = msg("1.0", "<@U1> hello", blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": "<@U1> hello"}}])
    assert flatten(m) == "<@U1> hello"


def test_subteam_only_counts_in_rotation():
    s = HistSlack({"C1": [[msg("1.0", "<!subteam^S1|@cdo> bug")]]})
    assert read(s)[0] == []
    assert len(read(s, group="S1")[0]) == 1
    rich = {"type": "rich_text", "elements": [{"type": "usergroup", "usergroup_id": "S1"}]}
    assert len(read(HistSlack({"C1": [[msg("1.0", "", blocks=[rich])]]}), group="S1")[0]) == 1


def test_longer_user_ids_do_not_match():
    assert read(HistSlack({"C1": [[msg("1.0", "<@U12> x")]]}))[0] == []


def test_replies_and_release_messages_are_skipped():
    s = HistSlack({"C1": [[msg("2.0", "<@U1> reply", thread_ts="1.0"), msg("3.0", "<@U1> top", thread_ts="3.0"),
                           msg("4.0", "<@U1> Releasing messaging v1"), msg("5.0", "<@U1> x", user="U0AF86JDNCE")]]})
    assert [i["ts"] for i in read(s)[0]] == ["3.0"]


def test_no_key_gives_none_and_summary_is_cut_to_120():
    items, _ = read(HistSlack({"C1": [[msg("1.0", "<@U1> " + "a" * 300)]]}))
    assert items[0]["jira_key"] is None and len(items[0]["summary"]) == 120


def test_pagination_follows_the_cursor():
    s = HistSlack({"C1": [[msg("1.0", "<@U1> a")], [msg("2.0", "<@U1> b")]]})
    assert [i["ts"] for i in read(s)[0]] == ["1.0", "2.0"]
    assert [c[2] for c in s.calls] == [None, "1"]


def test_unreadable_channels_are_returned_not_raised():
    chans = (("a", "C1"), ("b", "C2"), ("c", "C3"), ("d", "C4"))
    s = HistSlack({"C4": [[msg("1.0", "<@U1> ok")]]},
                  {"C1": "not_in_channel", "C2": "channel_not_found", "C3": "missing_scope"})
    items, bad = read(s, channels=chans)
    assert bad == [("a", "C1"), ("b", "C2"), ("c", "C3")] and [i["channel"] for i in items] == ["C4"]


def test_other_slack_errors_still_raise():
    with pytest.raises(SlackError, match="ratelimited"):
        read(HistSlack(errors={"C1": "ratelimited"}))


def test_permalink_error_gives_empty_link():
    s = HistSlack({"C1": [[msg("1.0", "<@U1> a")]]})
    s.permalink = lambda c, t: (_ for _ in ()).throw(SlackError("x"))
    assert read(s)[0][0]["permalink"] == ""


def test_due_uses_the_direct_interval_only_after_a_direct_read():
    last = (NOW - timedelta(minutes=30)).isoformat()
    assert due({"last_slack_read_at": last, "slack_read_mode": "direct"}, NOW, 2, 0.5)
    assert not due({"last_slack_read_at": (NOW - timedelta(minutes=10)).isoformat(),
                    "slack_read_mode": "direct"}, NOW, 2, 0.5)
    assert not due({"last_slack_read_at": last, "slack_read_mode": "mixed"}, NOW, 2, 0.5)
    assert not due({"last_slack_read_at": last}, NOW, 2, 0.5)
    assert not due({"last_slack_read_at": last, "slack_read_mode": "direct",
                    "slack_retry_at": (NOW + timedelta(hours=1)).isoformat()}, NOW, 2, 0.5)
