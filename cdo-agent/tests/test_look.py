from cdo_agent import control


def test_look_phrases_give_the_content():
    for text, want in [
        ("can you take a look on this - MES-1234", "MES-1234"),
        ("Can you take a look at this: MES-1234", "MES-1234"),
        ("could you take a look on these — MES-1 and MES-2", "MES-1 and MES-2"),
        ("take a look MES-9", "MES-9"),
        ("Take a look: https://chat.example.com/archives/C1/p1759830000123456", "https://chat.example.com/archives/C1/p1759830000123456"),
        ("have a look at this group not sending", "group not sending"),
        ("pls look at AW-12", "AW-12"),
        ("please look at this - ADP-7", "ADP-7"),
        ("can you please take a look at <https://x.atlassian.net/browse/MES-5|MES-5>", "<https://x.atlassian.net/browse/MES-5|MES-5>"),
        ("can you take a look on this -\nline one\nline two", "line one\nline two"),
    ]:
        assert control.parse_look(text) == want, text


def test_not_a_look_ask():
    for text in ["", "can you take a look", "can you take a look on this", "take a look at this?",
                 "I can take a look later - MES-1", "stop CDO", "task: MES-1", "can you take a lookup MES-1",
                 "how do I take a look at MES-1"]:
        assert control.parse_look(text) is None, text


def test_my_looks_only_my_top_level_messages_after_the_read_point():
    msgs = [
        {"ts": "999.0", "user": "U1", "text": "take a look MES-1"},
        {"ts": "1001.0", "user": "U2", "text": "take a look MES-2"},
        {"ts": "1002.0", "user": "U1", "bot_id": "B", "text": "take a look MES-3"},
        {"ts": "1003.0", "user": "U1", "thread_ts": "900.0", "text": "take a look MES-4"},
        {"ts": "1005.0", "user": "U1", "text": "take a look MES-6"},
        {"ts": "1004.0", "user": "U1", "thread_ts": "1004.0", "text": "take a look MES-5"},
    ]
    assert control.my_looks(msgs, "U1", "1000.0") == [("MES-5", "1004.0"), ("MES-6", "1005.0")]


def test_find_keys_any_project_in_order_without_duplicates():
    assert control.find_keys("see <https://x.atlassian.net/browse/AW-1234|AW-1234>, also MES-5, ADP-1234 and MES-5") \
        == ["AW-1234", "MES-5", "ADP-1234"]
    assert control.find_keys("https://x.atlassian.net/browse/MES-77?focusedCommentId=1") == ["MES-77"]
    assert control.find_keys("no key, UTF-8 and ISO-8601 and mes-1 and XMES-12abc") == []


def test_parse_wake_takes_a_ticket_key_or_task_id():
    from cdo_agent.control import my_wakes, parse_wake
    assert parse_wake("wake MES-123") == "MES-123"
    assert parse_wake("  Wake mes-123 :+1:") == "MES-123"
    assert parse_wake("wake `AW-9`.") == "AW-9"
    assert parse_wake("wake T-20261006-2") == "T-20261006-2"
    for text in ["wake", "wake up MES-1", "please wake MES-1", "wake MES-1 now", "wake MES-1 and MES-2", "wake 123", "wakeMES-1"]:
        assert parse_wake(text) is None, text
    msgs = [{"ts": "5.0", "user": "U1", "text": "wake MES-1"}, {"ts": "6.0", "user": "U2", "text": "wake MES-2"},
            {"ts": "7.0", "user": "U1", "bot_id": "B", "text": "wake MES-3"}, {"ts": "1.0", "user": "U1", "text": "wake MES-4"}]
    assert my_wakes(msgs, "U1", "2.0") == [("MES-1", "5.0")]
