"""The card shows Cancelling at once, instead of waiting for GitLab to finish cancelling."""

import logging

from ondemand.catalog import REVIEW_CHANNEL_ID

from test_canary_poc import selection, service


def running(tmp_path):
    svc, gitlab, slack = service(tmp_path)
    public_id = svc.run_from_form("U1", REVIEW_CHANNEL_ID, svc.post_form(requester="U1"), selection()).public_id
    stopped = []
    svc.runner.cancel = stopped.append
    request = svc.store.get_public(public_id)
    return svc, gitlab, slack, request, stopped


def cancel(svc, request):
    return svc.cancel(request.requester, request.slack_channel, request.form_message_ts)


def card(slack, request):
    return [u for u in slack.updates if u["ts"] == request.form_message_ts][-1]


def test_card_says_cancelling_and_drops_the_button_right_away(tmp_path):
    svc, _, slack, request, stopped = running(tmp_path)
    assert cancel(svc, request) is None and stopped
    text = str(card(slack, request)["blocks"])
    assert "Cancelling" in text and "cancel_request" not in text
    assert svc.store.get_public(request.public_id).status == "running"  # GitLab still has to confirm


def test_a_second_cancel_while_stopping_sends_nothing(tmp_path):
    svc, _, _, request, stopped = running(tmp_path)
    cancel(svc, request)
    assert cancel(svc, request) == f"{request.public_id} is already stopping."
    assert len(stopped) == 1


def test_cancel_after_it_ended_says_already_cancelled(tmp_path):
    svc, gitlab, slack, request, _ = running(tmp_path)
    cancel(svc, request)
    gitlab.status[svc.store.jobs(request.id)[0].pipeline_id] = "canceled"
    svc.poll()
    assert svc.store.get_public(request.public_id).status == "cancelled"
    assert "Cancelling" not in str(card(slack, request)["blocks"])
    assert cancel(svc, request) == f"{request.public_id} is already cancelled."


def test_a_cancelled_run_without_a_report_is_not_an_error(tmp_path, caplog):
    svc, gitlab, _, request, _ = running(tmp_path)
    svc.reports_dir = str(tmp_path / "reports")

    tried = []
    svc.runner.save_report = lambda *args: tried.append(args)
    cancel(svc, request)
    gitlab.status[svc.store.jobs(request.id)[0].pipeline_id] = "canceled"
    with caplog.at_level(logging.INFO, logger="ondemand"):
        svc.poll()
    assert tried == []  # GitLab keeps no artifacts for a cancelled job
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
