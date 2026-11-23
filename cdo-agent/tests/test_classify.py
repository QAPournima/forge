from cdo_agent import classify
from cdo_agent.classify import build_prompt, parse


def test_prompt_contains_ticket_and_all_types():
    p = build_prompt("Summary: delete company data")
    assert "Summary: delete company data" in p
    for t in ("bug", "question", "operational", "unsure"):
        assert t in p


def test_parse_valid_json_even_with_extra_text():
    assert parse('Sure: {"type": "bug", "reason": "wrong id in webhook"}') == ("bug", "wrong id in webhook")


def test_parse_unknown_type_or_garbage_is_unsure():
    assert parse('{"type": "feature", "reason": "x"}')[0] == "unsure"
    assert parse("no json here") == ("unsure", "could not read the classification")


import pytest

from cdo_agent.classify import TYPES, data_change_request


@pytest.mark.parametrize("text", [
    "Please delete all messages for this customer on staging",
    "Can you update the contact's number in prod",
    "GDPR erasure request",
    "remove the conversations for line 123",
    "Could you update the",
    "We need to delete the thread from the customer's account",
    "Customer asked us to anonymise their data",
    "Summary: Restore the deleted conversations for account 42",
    "Right to be forgotten request from a user",
    "can you remove",
    "Wipe the test numbers on staging",
    "Export all messages for this account",
    "Please merge these two contacts",
    "need to erase everything for this user",
    "Data deletion request for company X",
    "The customer wants their conversation history deleted",
    "They requested the old messages removed on prod",
])
def test_data_change_request_flags_requests(text):
    assert data_change_request(text)


@pytest.mark.parametrize("text", [
    "Messages disappear from the conversation after a refresh",
    "A contact was deleted unexpectedly when the number was synced",
    "Delete button doesn't work in the conversation view",
    "The user cannot edit contact details after the update",
    "Sent messages stay in pending status for line 123",
    "Why does the thread show the wrong number?",
    "Export fails with a timeout for large accounts",
    "Users cannot delete messages",
    "The customer wants to know why messages were deleted",
])
def test_data_change_request_ignores_bug_reports(text):
    assert data_change_request(text) is None


def test_data_change_request_returns_the_matched_phrase_case_insensitively():
    assert data_change_request("PLEASE DELETE the messages").lower().startswith("please delete")


def test_prompt_and_types_know_data_change():
    assert "data_change" in TYPES and "data_change" in build_prompt("x")
    assert "Always handled by a human" in build_prompt("x")


def test_short_reason_strips_trailing_punctuation_and_unbalanced_parens():
    assert classify.short_reason("must be handled by a human.)") == "must be handled by a human"
    assert classify.short_reason("  asks to purge a contact. ") == "asks to purge a contact"
    assert classify.short_reason("delete (all) messages)") == "delete (all) messages"
    assert classify.short_reason("export contacts (CSV)") == "export contacts (CSV)"
    assert classify.short_reason("") == ""
