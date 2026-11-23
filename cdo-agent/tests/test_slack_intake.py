from datetime import datetime, timedelta, timezone

from cdo_agent.slack_intake import build_prompt, connector_down, due, is_release_message, parse_items, ticket_key, tools

NOW = datetime(2026, 10, 6, 12, 0, tzinfo=timezone.utc)


def test_due_every_interval():
    assert due({}, NOW, 2)
    assert not due({"last_slack_read_at": (NOW - timedelta(hours=1)).isoformat()}, NOW, 2)
    assert due({"last_slack_read_at": (NOW - timedelta(hours=2)).isoformat()}, NOW, 2)


def test_prompt_names_channels_user_and_group_only_in_rotation():
    p = build_prompt((("qa-support", "CC23SB3SS"),), NOW, "U1", "S016HH7GA02")
    assert "CC23SB3SS" in p and "<@U1>" in p and "S016HH7GA02" in p and str(int(NOW.timestamp())) in p
    assert "subteam" not in build_prompt((("qa-support", "C1"),), NOW, "U1", None)


def test_parse_items_finds_json_array_in_text():
    text = 'Here you go:\n[{"channel":"C1","ts":"1.2","permalink":"https://x","jira_key":"MES-9","summary":"s"}]'
    assert parse_items(text) == [{"channel": "C1", "ts": "1.2", "permalink": "https://x", "jira_key": "MES-9", "summary": "s"}]
    assert parse_items("[]") == [] and parse_items("None found: []") == []   # a real, empty answer


def test_parse_items_returns_none_when_there_is_no_valid_array():
    for text in ("nothing new", "[not json", "", '{"channel": "C1"}', "[1] and [2]", "I could not read [the channel]"):
        assert parse_items(text) is None, text


def test_ticket_key_only_for_this_project():
    assert ticket_key({"jira_key": "MES-12"}, "MES") == "MES-12"
    assert ticket_key({"jira_key": "AW-1"}, "MES") is None
    assert ticket_key({"jira_key": None}, "MES") is None


def test_tools_and_prompt_use_the_configured_slack_prefix():
    assert tools("mcp__S") == ("mcp__S__slack_read_channel", "mcp__S__slack_read_thread")
    p = build_prompt((("qa-support", "C1"),), NOW, "U1", None, slack_prefix="mcp__S")
    assert "mcp__S__slack_read_channel" in p and "mcp__claude_ai_Slack" not in p


def test_prompt_skips_release_bot_messages_and_asks_for_the_poster():
    p = build_prompt((("eng-messaging-devs", "C1"),), NOW, "U1", "S1")
    assert "Releasing messaging" in p and "U0AF86JDNCE" in p and '"user"' in p


def test_release_messages_are_recognised_by_poster_or_text():
    assert is_release_message({"user": "U0AF86JDNCE", "summary": "anything"})
    assert is_release_message({"user": "U9", "summary": "Releasing messaging v2026.10.07 to production"})
    assert is_release_message({"summary": "Release Bot: releasing Messaging, please @messaging-cdo check"})
    assert not is_release_message({"user": "U9", "summary": "Messages stuck in pending after the release"})
    assert not is_release_message({"summary": "MES-12 webhook id is wrong"})


ITEM = '{"channel":"C1","ts":"1.2","permalink":"","jira_key":null,"summary":"s"}'


def test_parse_items_reads_fenced_arrays_and_prose_with_brackets():
    assert parse_items("```json\n[]\n```") == []
    assert parse_items(f"```json\n[{ITEM}]\n```")[0]["ts"] == "1.2"
    assert parse_items(f"I checked [the channels] and found:\n[{ITEM}]\nDone [ok].")[0]["channel"] == "C1"
    assert parse_items("The Slack MCP server requires authentication. [see settings]") is None
    assert parse_items("") is None and parse_items(None) is None


def test_parse_items_takes_the_last_valid_list_and_ignores_lists_inside_items():
    nested = '[{"channel":"C1","ts":"1.2","tags":[]}]'
    assert [i["ts"] for i in parse_items(f"first [] then {nested}")] == ["1.2"]
    assert parse_items(f'{nested} and then []') == []


def test_connector_down_spots_a_connector_that_is_not_working():
    for text in ("The Slack MCP server requires authentication.", "The slack tool failed to respond",
                 "I am not authorized to read this channel", "Please authorize the connector",
                 "There is a connection issue with Slack"):
        assert connector_down(text), text
    assert not connector_down("[]") and not connector_down("Sorry, I could not read the channels.")


def test_due_waits_for_the_retry_time():
    old = (NOW - timedelta(hours=5)).isoformat()
    meta = {"last_slack_read_at": old, "slack_retry_at": (NOW + timedelta(hours=1)).isoformat()}
    assert not due(meta, NOW, 2)
    assert due({**meta, "slack_retry_at": (NOW - timedelta(minutes=1)).isoformat()}, NOW, 2)
