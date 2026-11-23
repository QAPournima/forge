from cdo_agent.gate1 import (AGENT_MARK, is_ack, latest_decision, newest_ack, parse_reply, reaction_ack,
                             summary_text, unrecognised_replies)


def test_parse_reply_words():
    assert parse_reply("approve", plan=False) == ("approve", "")
    assert parse_reply("  Approve ✅", plan=False) == ("approve", "")
    assert parse_reply("change: add the Datadog link", plan=False) == ("change", "add the Datadog link")
    assert parse_reply("Change:shorter", plan=False) == ("change", "shorter")
    assert parse_reply("skip", plan=False) == ("skip", "")
    assert parse_reply("looks good I think", plan=False) == (None, "")
    assert parse_reply("change:", plan=False) == (None, "")


def test_latest_decision_only_counts_my_replies_after_the_draft():
    replies = [
        {"ts": "100.0", "user": "BOT", "bot_id": "B1", "text": "draft"},
        {"ts": "99.0", "user": "U1", "text": "approve"},              # before the draft
        {"ts": "101.0", "user": "U2", "text": "approve"},             # someone else
        {"ts": "102.0", "user": "U1", "text": "change: shorter"},
        {"ts": "103.0", "user": "U1", "text": "hmm"},                 # not a decision
    ]
    d = latest_decision(replies, "U1", after_ts="100.0", plan=False)
    assert (d.action, d.note, d.ts, d.text) == ("change", "shorter", "102.0", "change: shorter")
    assert latest_decision(replies[:3], "U1", after_ts="100.0", plan=False) is None


def test_summary_text_has_link_and_reply_options():
    t = summary_text("MES-1", "https://jira/browse/MES-1", "Webhook id", "bug", True)
    assert "MES-1" in t and "https://jira/browse/MES-1" in t
    assert "approve" in t and "change:" in t and "skip" in t


def test_parse_reply_keyword_must_be_the_whole_reply():
    for ok, action in [("Approve ✅", "approve"), ("approve!", "approve"), (" skip ", "skip"),
                       ("approve?", "approve"), ("SKIP.", "skip")]:
        assert parse_reply(ok, plan=False) == (action, "")
    for text in ["approve? not yet, change the title",
                 "approved the wording but drop the last line",
                 "skipping lunch, will review later",
                 "approved"]:
        assert parse_reply(text, plan=False) == (None, "")


def test_latest_decision_fails_closed_without_a_user_id():
    no_user = [{"ts": "101.0", "text": "approve"}]
    assert latest_decision(no_user, "", after_ts="100.0", plan=False) is None
    assert latest_decision(no_user, None, after_ts="100.0", plan=False) is None
    assert latest_decision(no_user, "U1", after_ts="100.0", plan=False) is None


def test_latest_decision_ignores_bot_replies_from_my_user():
    replies = [{"ts": "101.0", "user": "U1", "bot_id": "B9", "text": "approve"}]
    assert latest_decision(replies, "U1", after_ts="100.0", plan=False) is None


def test_slack_emoji_shortcodes_count_as_emoji():
    for ok, action in [("approve :white_check_mark:", "approve"), ("Approve :+1::skin-tone-2:", "approve"),
                       ("skip :no_entry_sign:", "skip"), ("approve :white_check_mark: !", "approve")]:
        assert parse_reply(ok, plan=False) == (action, ""), ok
    for text in ["approve :x: but change the title", "approve :white_check_mark: thanks",
                 "skip :wave: for now"]:
        assert parse_reply(text, plan=False) == (None, ""), text


def test_long_colon_underscore_reply_returns_fast():
    import time
    for text in ["approve " + ":_" * 28 + "x", "approve " + ":_" * 5000 + "x", "approve" + " :_:" * 5000]:
        t = time.perf_counter()
        parse_reply(text, plan=False)
        assert time.perf_counter() - t < 0.05, text[:20]
    assert parse_reply("approve" + " :_:" * 5000, plan=False) == ("approve", "")


def test_reply_pattern_accepts_the_same_replies_as_the_old_backtracking_one():
    import random
    import re
    from cdo_agent.gate1 import _WORD
    old = re.compile(r"^(approve|skip)(?::[a-z0-9_+\-]+:|[\W_])*$", re.IGNORECASE)
    rng = random.Random(7)
    for _ in range(20000):
        tail = "".join(rng.choice(":_+-aX9 !✅é") for _ in range(rng.randint(0, 9)))
        text = rng.choice(["approve", "skip", "Approve"]) + tail
        assert bool(_WORD.match(text)) == bool(old.match(text)), text


def test_latest_decision_ignores_the_agents_own_posts_in_the_self_dm():
    # In the self-DM the agent posts as the person, so its messages carry the same user id.
    replies = [{"ts": "101.0", "user": "U1", "text": f"{AGENT_MARK} skip"},
               {"ts": "102.0", "user": "U1", "text": f"{AGENT_MARK}[DRY RUN] approve"}]
    assert latest_decision(replies, "U1", after_ts="100.0", plan=False) is None


def test_draft_is_shown_as_slack_formatting_not_a_code_block():
    from cdo_agent.gate1 import draft_messages
    md = ("The error comes from **T-Mobile**, not QualityHub.\n\n## Details\n"
          "- Seen in [Datadog](https://app.datadoghq.com/logs?a=1&b=2) and [mapper.ts#L312](https://ci.example.com/x/-/blob/s/m.ts#L312)\n"
          "- Uses `rate_limit_exceeded`\n")
    [msg] = draft_messages(md)
    assert "```" not in msg
    assert "*T-Mobile*" in msg and "**" not in msg
    assert "*Details*" in msg and "## " not in msg
    assert "[<https://app.datadoghq.com/logs?a=1&b=2|Datadog>]" in msg   # shows as [Datadog], link on the word
    assert "[<https://ci.example.com/x/-/blob/s/m.ts#L312|mapper.ts#L312>]" in msg
    assert "https://app.datadoghq.com" not in msg.replace("<https://app.datadoghq.com", "")  # no bare URL text
    assert "• Seen in" in msg and "`rate_limit_exceeded`" in msg


def test_a_long_draft_is_split_at_paragraphs_and_every_part_is_labelled():
    from cdo_agent.gate1 import draft_messages
    para = ("word " * 150).strip()
    msgs = draft_messages("\n\n".join([para] * 8), limit=2000)
    assert len(msgs) > 1 and all(len(m) <= 2100 for m in msgs)
    assert msgs[0].startswith("*Draft Jira comment") and "(1/" in msgs[0]
    assert "".join(msgs).count("word") == 8 * 150


def test_parse_check_reply():
    from cdo_agent.gate1 import parse_check_reply
    assert parse_check_reply("check: backend:mes_1234_webhook") == "backend:mes_1234_webhook"
    assert parse_check_reply("Check:frontend:tmp/checks/a.py ") == "frontend:tmp/checks/a.py"
    assert parse_check_reply("check this please") is None


def test_parse_check_reply_slack_formatting_and_case():
    from cdo_agent.gate1 import parse_check_reply
    assert parse_check_reply("check: `backend:x`") == "backend:x"
    assert parse_check_reply("check: <backend:x>") == "backend:x"
    assert parse_check_reply("CHECK: backend:x") == "backend:x"
    assert parse_check_reply("check: backend:x please") is None


def test_ok_means_go_ahead_on_a_plan_but_only_acknowledges_on_a_draft():
    assert parse_reply("ok", plan=True) == ("approve", "")
    assert parse_reply("OK 👍", plan=True) == ("approve", "")
    assert parse_reply("ok", plan=False) == (None, "")
    assert parse_reply("OK!", plan=False) == (None, "")
    for plan in (True, False):                                   # the other words never change
        assert parse_reply("approve", plan=plan) == ("approve", "")
        assert parse_reply("skip", plan=plan) == ("skip", "")
        assert parse_reply("change: x", plan=plan) == ("change", "x")
    replies = [{"ts": "101.0", "user": "U1", "text": "ok"}]
    assert latest_decision(replies, "U1", after_ts="100.0", plan=True).action == "approve"
    assert latest_decision(replies, "U1", after_ts="100.0", plan=False) is None
    assert unrecognised_replies(replies, "U1", after_ts="100.0", plan=True) == []
    assert unrecognised_replies(replies, "U1", after_ts="100.0", plan=False) == replies


def test_is_ack_words_emoji_and_shortcodes():
    for text in ["looks good", "Looks good!", "LGTM", "thanks", "Thank you :pray:", "thx", "great", "cool 👍", "perfect.",
                 "nice", "all good", "sounds good, thanks", "done", "👍", "✅", "✔️", "👌", ":+1:",
                 ":thumbsup:", ":white_check_mark:", ":heavy_check_mark:", ":ok_hand:", ":+1::skin-tone-2:",
                 "looks good 👍"]:
        assert is_ack(text, ok_ack=True), text
        assert is_ack(text, ok_ack=False) or ":pray:" in text, text
    assert is_ack("ok", ok_ack=True) and is_ack("ok 👍", ok_ack=True)
    assert not is_ack("ok", ok_ack=False)
    for text in ["", "approve", "looks good but change the title", "thanks, can you add the link?", "why is this a bug?",
                 "change: thanks", "not done yet", "greatly confused"]:
        assert not is_ack(text, ok_ack=True), text


def test_ack_check_is_fast_on_long_replies():
    import time
    for text in ["thanks " * 3000 + "?", "ok" * 5000 + "x", "👍" * 5000 + "x"]:
        t = time.perf_counter()
        is_ack(text, ok_ack=True)
        assert time.perf_counter() - t < 0.05


def test_newest_ack_is_the_newest_own_reply_and_a_later_question_cancels_it():
    replies = [{"ts": "101.0", "user": "U1", "text": "thanks"},
               {"ts": "102.0", "user": "U2", "text": "why?"},
               {"ts": "103.0", "user": "U1", "bot_id": "B9", "text": "thanks"},
               {"ts": "104.0", "user": "BOT", "text": AGENT_MARK + "thanks"}]
    assert newest_ack(replies, "U1", "100.0", ok_ack=False)["ts"] == "101.0"
    assert newest_ack(replies, "U1", "101.0", ok_ack=False) is None
    assert newest_ack(replies + [{"ts": "105.0", "user": "U1", "text": "wait, why?"}], "U1", "100.0", ok_ack=False) is None
    assert newest_ack(replies, "", "100.0", ok_ack=False) is None


def test_reaction_ack_needs_the_persons_own_thumbs_up_on_an_agent_message():
    agent = {"ts": "110.0", "user": "BOT", "bot_id": "B1", "text": AGENT_MARK + "draft",
             "reactions": [{"name": "+1", "users": ["U2"], "count": 1}]}
    assert reaction_ack([agent], "U1", "110.0", "0") is None                     # someone else's thumbs-up
    agent["reactions"].append({"name": "white_check_mark", "users": ["U1"], "count": 1})
    assert reaction_ack([agent], "U1", "110.0", "0") == "110.0"                   # the last agent message counts
    assert reaction_ack([agent], "U1", "111.0", "0") is None                      # an older message does not
    assert reaction_ack([agent], "U1", "110.0", "110.0") is None                  # already acknowledged
    assert reaction_ack([agent], "", "110.0", "0") is None
    own = {"ts": "112.0", "user": "U1", "text": "hello", "reactions": [{"name": "+1", "users": ["U1"]}]}
    assert reaction_ack([own], "U1", "110.0", "0") is None                        # not an agent message
    other = {"ts": "113.0", "user": "BOT", "bot_id": "B1", "text": "x", "reactions": [{"name": "eyes", "users": ["U1"]}]}
    assert reaction_ack([other], "U1", "110.0", "0") is None                      # not an ack reaction
    skin = {"ts": "114.0", "user": "BOT", "bot_id": "B1", "text": "x", "reactions": [{"name": "+1::skin-tone-3", "users": ["U1"]}]}
    assert reaction_ack([skin], "U1", "110.0", "0") == "114.0"


def test_a_change_keeps_the_persons_other_free_text_replies():
    from cdo_agent.gate1 import with_followups
    replies = [{"ts": "101.0", "user": "U1", "text": "change: drop the name"},
               {"ts": "102.0", "user": "U1", "text": "also answer only questions 1 and 5"},
               {"ts": "103.0", "user": "U1", "text": "thanks"},
               {"ts": "104.0", "user": "U2", "text": "not mine"}]
    d = latest_decision(replies, "U1", after_ts="100.0", plan=False)
    out = with_followups(d, replies, "U1", "100.0", plan=False)
    assert out.note == "drop the name\nalso answer only questions 1 and 5" and out.ts == "102.0"  # newest folded in: used once
    approve = latest_decision([{"ts": "101.0", "user": "U1", "text": "approve"}] + replies[1:], "U1", "100.0", plan=False)
    assert with_followups(approve, replies, "U1", "100.0", plan=False) is approve


def test_an_approve_counts_only_after_the_post_but_a_change_or_skip_before_it_still_counts():
    replies = [{"ts": "101.0", "user": "U1", "text": "change: also the logs"},
               {"ts": "102.0", "user": "U1", "text": "approve"}]
    d = latest_decision(replies, "U1", after_ts="100.0", plan=False, shown_ts="150.0")
    assert d.action == "change" and d.ts == "101.0"                    # the early approve is passed over
    assert latest_decision(replies[1:], "U1", after_ts="100.0", plan=False, shown_ts="150.0") is None
    assert latest_decision(replies[1:], "U1", after_ts="100.0", plan=False).action == "approve"   # no shown_ts: as before
    skip = [{"ts": "101.0", "user": "U1", "text": "skip"}]
    assert latest_decision(skip, "U1", after_ts="100.0", plan=False, shown_ts="150.0").action == "skip"
    ok = [{"ts": "101.0", "user": "U1", "text": "ok"}]
    assert latest_decision(ok, "U1", after_ts="100.0", plan=True, shown_ts="150.0") is None    # a plan ok too


def test_early_approve_finds_only_an_approve_between_the_last_used_reply_and_the_post():
    from cdo_agent.gate1 import early_approve
    replies = [{"ts": "99.0", "user": "U1", "text": "approve"}, {"ts": "120.0", "user": "U1", "text": "approve"},
               {"ts": "130.0", "user": "U2", "text": "approve"}, {"ts": "160.0", "user": "U1", "text": "approve"}]
    assert early_approve(replies, "U1", "100.0", "150.0", plan=False)["ts"] == "120.0"
    assert early_approve(replies, "U1", "100.0", None, plan=False) is None
    assert early_approve(replies, "U1", "150.0", "150.0", plan=False) is None


def test_two_changes_sent_while_working_are_both_used_and_used_once():
    from cdo_agent.gate1 import with_followups
    replies = [{"ts": "101.0", "user": "U1", "text": "change: check every button"},
               {"ts": "102.0", "user": "U1", "text": "approve"},
               {"ts": "103.0", "user": "U1", "text": "change: allow (c) and TM"}]
    d = latest_decision(replies, "U1", after_ts="100.0", plan=False, shown_ts="150.0")
    out = with_followups(d, replies, "U1", "100.0", plan=False)
    assert out.note == "check every button\nallow (c) and TM" and out.ts == "103.0"
