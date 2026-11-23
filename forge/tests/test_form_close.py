"""The form's Cancel button closes the form when nobody wants to run the tests."""

from fastapi.testclient import TestClient

from ondemand.app import create_app, run_key_for
from ondemand.catalog import REVIEW_CHANNEL_ID
from ondemand.slack_ui import build_form

from test_canary_poc import selection, service

SECRET = "run-secret"


def client_for(svc):
    return TestClient(create_app(svc, signing_secret="s", run_secret=SECRET, requester_id="U9"))


def form(svc):
    return svc.post_form(requester="U1")


def test_form_has_a_cancel_button_next_to_run_tests():
    buttons = build_form()[-1]["elements"]
    assert [b["text"]["text"] for b in buttons] == ["Run Tests", "Cancel"]
    assert [b["action_id"] for b in buttons] == ["run_tests", "close_form"]
    assert all("url" not in b for b in buttons)
    assert buttons[1]["confirm"]["confirm"]["text"] == "Close form"
    assert "Enable auto mode" in str(build_form())


def test_cancel_closes_a_fresh_form(tmp_path):
    svc, _, slack = service(tmp_path)
    ts = form(svc)
    page = client_for(svc).post("/close", data={"ts": ts, "key": run_key_for(SECRET, ts)})
    assert page.status_code == 200 and "Form closed" in page.text
    card = slack.updates[-1]
    assert card["ts"] == ts and card["text"] == "Test request closed"
    text = str(card["blocks"])
    assert "Test request for <@U1>" in text and "No test was run" in text
    assert "actions" not in text  # no buttons left
    assert svc.store.form_closed(REVIEW_CHANNEL_ID, ts)


def test_run_tests_is_refused_after_closing(tmp_path):
    svc, gitlab, _ = service(tmp_path)
    ts = form(svc)
    assert svc.close_form(REVIEW_CHANNEL_ID, ts) is None
    result = svc.run_from_form("U1", REVIEW_CHANNEL_ID, ts, selection())
    assert result.error and "closed" in result.error
    assert svc.store.get_public("QH-1001") is None and not gitlab.created


def test_cancel_is_refused_once_a_run_started(tmp_path):
    svc, _, slack = service(tmp_path)
    ts = form(svc)
    svc.run_from_form("U1", REVIEW_CHANNEL_ID, ts, selection())
    updates = len(slack.updates)
    page = client_for(svc).post("/close", data={"ts": ts, "key": run_key_for(SECRET, ts)})
    assert page.status_code == 400 and "QH-1001 already started" in page.text
    assert len(slack.updates) == updates  # the summary card stays
    assert svc.store.get_public("QH-1001").status != "cancelled"


def test_cancel_with_a_forged_key_does_nothing(tmp_path):
    svc, _, slack = service(tmp_path)
    ts = form(svc)
    updates = len(slack.updates)
    assert client_for(svc).post("/close", data={"ts": ts, "key": "nope"}).status_code == 403
    assert len(slack.updates) == updates and not svc.store.form_closed(REVIEW_CHANNEL_ID, ts)


def test_closing_twice_keeps_it_closed(tmp_path):
    svc, _, _ = service(tmp_path)
    ts = form(svc)
    svc.close_form(REVIEW_CHANNEL_ID, ts)
    assert svc.close_form(REVIEW_CHANNEL_ID, ts) is None
    assert svc.store.form_closed(REVIEW_CHANNEL_ID, ts)


def test_closing_one_form_leaves_other_forms_open(tmp_path):
    svc, _, _ = service(tmp_path)
    first, second = form(svc), form(svc)
    svc.close_form(REVIEW_CHANNEL_ID, first)
    assert not svc.store.form_closed(REVIEW_CHANNEL_ID, second)
    assert svc.run_from_form("U1", REVIEW_CHANNEL_ID, second, selection()).public_id == "QH-1001"


def test_a_close_between_the_checks_and_the_create_still_wins(tmp_path):
    svc, gitlab, _ = service(tmp_path)
    ts = form(svc)
    real_validate = svc._validate

    def close_meanwhile(selection):
        svc.store.close_form(REVIEW_CHANNEL_ID, ts)  # Cancel lands after run_from_form's first check
        return real_validate(selection)

    svc._validate = close_meanwhile
    result = svc.run_from_form("U1", REVIEW_CHANNEL_ID, ts, selection())
    assert result.error and "closed" in result.error and not gitlab.created


def test_a_redraw_does_not_bring_a_closed_form_back(tmp_path):
    svc, _, slack = service(tmp_path)
    ts = form(svc)
    svc.close_form(REVIEW_CHANNEL_ID, ts)
    updates = len(slack.updates)
    svc.redraw_form(REVIEW_CHANNEL_ID, ts, "messaging", None, "http://x/run?ts=1&key=k")
    assert len(slack.updates) == updates


def test_a_slack_failure_says_to_click_cancel_again_and_the_retry_works(tmp_path):
    svc, _, slack = service(tmp_path)
    ts = form(svc)
    real_update = slack.update_message

    def fail(*args):
        raise RuntimeError("slack down")

    slack.update_message = fail
    assert "Click Cancel again" in svc.close_form(REVIEW_CHANNEL_ID, ts)
    assert svc.store.form_closed(REVIEW_CHANNEL_ID, ts)
    slack.update_message = real_update
    assert svc.close_form(REVIEW_CHANNEL_ID, ts) is None
    assert slack.updates[-1]["text"] == "Test request closed"


def test_opening_the_close_link_only_asks_to_confirm(tmp_path):
    svc, _, slack = service(tmp_path)
    ts = form(svc)
    updates = len(slack.updates)
    page = client_for(svc).get(f"/close?ts={ts}&key={run_key_for(SECRET, ts)}")
    assert page.status_code == 200 and 'method="post"' in page.text and "Close form" in page.text
    assert len(slack.updates) == updates and not svc.store.form_closed(REVIEW_CHANNEL_ID, ts)
    assert client_for(svc).get(f"/close?ts={ts}&key=nope").status_code == 403


def test_a_form_closed_during_a_redraw_gets_its_closed_card_back(tmp_path):
    svc, _, slack = service(tmp_path)
    ts = form(svc)
    real_update = slack.update_message

    def close_meanwhile(channel, message_ts, text, blocks):
        slack.update_message = real_update
        svc.close_form(channel, message_ts)  # Cancel lands while the redraw is on its way to Slack
        real_update(channel, message_ts, text, blocks)

    slack.update_message = close_meanwhile
    svc.redraw_form(REVIEW_CHANNEL_ID, ts, "messaging", None, "http://x/run?ts=1&key=k")
    assert slack.updates[-1]["text"] == "Test request closed"
