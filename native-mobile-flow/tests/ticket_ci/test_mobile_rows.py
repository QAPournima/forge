from ticket_ci.mobile_rows import route_row


def test_a_covered_journey_stays_a_behave_tag():
    row = route_row({"title": "Send an SMS", "test": "@messaging"}, {"@messaging"}, ["MESSAGE_AVATAR"])
    assert row.kind == "behave" and row.tag == "@messaging"


def test_any_other_row_is_an_ai_scenario_with_the_areas_key():
    row = route_row({"title": "React to a message"}, set(), ["MESSAGE_AVATAR"])
    assert row.kind == "ai" and row.account_key == "MESSAGE_AVATAR"


def test_several_keys_require_the_row_to_name_one():
    skipped = route_row({"title": "Send"}, set(), ["MESSAGE_AVATAR", "MMS_MESSAGE_MOBILE"])
    assert skipped.kind == "skipped" and "account key" in skipped.reason
    named = route_row({"title": "Send", "account_key": "MMS_MESSAGE_MOBILE"}, set(),
                      ["MESSAGE_AVATAR", "MMS_MESSAGE_MOBILE"])
    assert named.kind == "ai" and named.account_key == "MMS_MESSAGE_MOBILE"


def test_a_row_with_no_key_is_skipped():
    row = route_row({"title": "Send"}, set(), [])
    assert row.kind == "skipped"
