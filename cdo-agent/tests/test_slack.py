import pytest

from cdo_agent.slack import SlackClient, SlackError
from tests.fakes import FakeResponse, FakeSession


def _client(*responses):
    s = FakeSession(responses)
    return SlackClient("xoxb-1", session=s), s


def test_lookup_and_usergroup():
    c, s = _client(FakeResponse(payload={"ok": True, "user": {"id": "U1"}}),
                   FakeResponse(payload={"ok": True, "users": ["U1", "U2"]}))
    assert c.lookup_user_id("me@qualityhub.io") == "U1"
    assert c.usergroup_members("S1") == ["U1", "U2"]
    assert s.headers["Authorization"] == "Bearer xoxb-1"
    assert s.calls[1][2]["params"] == {"usergroup": "S1"}


def test_post_dm_returns_channel_and_ts_and_threads():
    c, s = _client(FakeResponse(payload={"ok": True, "channel": "D9", "ts": "5.5"}))
    assert c.post_dm("D9", "hi", thread_ts="1.0") == ("D9", "5.5")
    body = s.calls[0][2]["json"]
    assert body["thread_ts"] == "1.0" and body["text"] == "hi" and s.calls[0][0] == "POST"


def test_slack_error_raises_with_method_name():
    c, _ = _client(FakeResponse(payload={"ok": False, "error": "channel_not_found"}))
    with pytest.raises(SlackError, match="conversations.replies: channel_not_found"):
        c.replies("D1", "1.0")


def test_history_is_backward_compatible_and_can_page():
    c, s = _client(FakeResponse(payload={"ok": True, "messages": [{"ts": "1"}]}),
                   FakeResponse(payload={"ok": True, "messages": [{"ts": "2"}], "has_more": True,
                                         "response_metadata": {"next_cursor": "abc"}}),
                   FakeResponse(payload={"ok": True, "messages": [], "has_more": False}))
    assert c.history("C1", "0") == [{"ts": "1"}]
    assert s.calls[0][2]["params"] == {"channel": "C1", "oldest": "0", "limit": 200}
    assert c.history("C1", "0", cursor="x", limit=1, with_next=True) == ([{"ts": "2"}], "abc")
    assert s.calls[1][2]["params"]["cursor"] == "x" and s.calls[1][2]["params"]["limit"] == 1
    assert c.history("C1", "0", with_next=True) == ([], None)


def test_channel_name():
    c, _ = _client(FakeResponse(payload={"ok": True, "channel": {"name": "qa-support"}}))
    assert c.channel_name("C1") == "qa-support"
