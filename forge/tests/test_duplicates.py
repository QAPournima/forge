"""The same request within the window is offered the existing run first."""

import hashlib
import hmac
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from ondemand.app import create_app, run_key_for
from ondemand.catalog import REVIEW_CHANNEL_ID

from test_canary_poc import fill_qa_pool, selection, service

LINKS = {"progress": "http://x/status/1", "notify": "http://x/follow", "run_anyway": "http://x/run?force=1"}


def links(message_ts, request):
    return LINKS


def started(tmp_path):
    svc, gitlab, slack = service(tmp_path)
    svc.run_from_form("U1", REVIEW_CHANNEL_ID, svc.post_form(), selection())
    return svc, gitlab, slack


def test_same_request_while_running_offers_the_existing_run(tmp_path):
    svc, gitlab, slack = started(tmp_path)
    result = svc.run_from_form("U2", REVIEW_CHANNEL_ID, svc.post_form(), selection(), links=links)
    assert result.duplicate and result.public_id == "QH-1001"
    assert svc.store.get_public("QH-1002") is None
    assert len(gitlab.created) == 1
    text = str(slack.updates[-1]["blocks"])  # the duplicate card replaces the form
    assert "<@U2>" in text and "already running as *QH-1001*" in text and "requested by <@U1>" in text
    assert "Live progress" in text and "Notify me when it ends" in text and "Run anyway" in text


def test_run_anyway_button_starts_in_slack(tmp_path):
    from ondemand.app import handle_interaction
    svc, _, slack = started(tmp_path)
    ts = svc.post_form()
    assert svc.run_from_form("U2", REVIEW_CHANNEL_ID, ts, selection(), links=links).duplicate
    button = next(e for b in slack.updates[-1]["blocks"] if b["type"] == "actions"
                  for e in b["elements"] if e["text"]["text"] == "Run anyway")
    assert button["action_id"] == "run_anyway" and "url" not in button
    error = handle_interaction(svc, {
        "user": {"id": "U2"},
        "channel": {"id": REVIEW_CHANNEL_ID},
        "message": {"ts": ts},
        "actions": [{"action_id": "run_anyway", "value": button["value"]}],
    }, links)
    assert error is None
    assert svc.store.get_public("QH-1002").status == "running"


def test_run_anyway_queues_a_new_request(tmp_path):
    svc, _, _ = started(tmp_path)
    fill_qa_pool(svc, running=1)
    result = svc.run_from_form("U2", REVIEW_CHANNEL_ID, svc.post_form(), selection(), force=True)
    assert not result.duplicate and result.public_id == "QH-1004"
    assert result.status == "queued"


def finish(svc, minutes_ago):
    at = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()
    svc.store.conn.execute("UPDATE requests SET status = 'passed', finished_at = ?", (at,))
    svc.store.conn.execute("UPDATE jobs SET status = 'passed', finished_at = ?", (at,))
    svc.store.conn.commit()


def test_finished_within_the_window_offers_its_result_without_notify(tmp_path):
    svc, _, slack = started(tmp_path)
    finish(svc, minutes_ago=20)
    result = svc.run_from_form("U2", REVIEW_CHANNEL_ID, svc.post_form(), selection(), links=links)
    assert result.duplicate
    text = str(slack.updates[-1]["blocks"])
    assert "finished" in text and "Report" in text and "Run anyway" in text
    assert "Notify me" not in text


def test_finished_outside_the_window_runs_again(tmp_path):
    svc, _, _ = started(tmp_path)
    finish(svc, minutes_ago=90)
    result = svc.run_from_form("U2", REVIEW_CHANNEL_ID, svc.post_form(), selection(), links=links)
    assert not result.duplicate and result.public_id == "QH-1002"


def test_followers_are_mentioned_once_and_finished_requests_refuse_new_ones(tmp_path):
    svc, _, _ = started(tmp_path)
    assert svc.follow("QH-1001", "U2") is None
    assert svc.follow("QH-1001", "U2") is None
    assert svc.store.followers(svc.store.get_public("QH-1001").id) == ["U2"]
    finish(svc, minutes_ago=1)
    assert "already finished" in svc.follow("QH-1001", "U3")


def test_run_link_shows_the_choices_and_follow_link_works(tmp_path):
    svc, _, _ = started(tmp_path)
    form_ts = svc.post_form()
    secret = "run-secret"
    client = TestClient(create_app(svc, signing_secret="s", run_secret=secret, requester_id="U9"))
    key = run_key_for(secret, form_ts)
    page = client.get(f"/run?ts={form_ts}&key={key}")
    assert "Already running: QH-1001" in page.text
    assert "Notify me when it ends" in page.text and "Run anyway" in page.text
    assert client.get(f"/follow?ts={form_ts}&key={key}&id=QH-1001").status_code == 403  # form key alone
    follow_key = run_key_for(secret, f"{form_ts}:QH-1001")
    assert client.get(f"/follow?ts={form_ts}&key={follow_key}&id=QH-9999").status_code == 403  # id swapped
    followed = client.get(f"/follow?ts={form_ts}&key={follow_key}&id=QH-1001")
    assert followed.status_code == 200
    assert svc.store.followers(svc.store.get_public("QH-1001").id) == ["U9"]
    assert client.get(f"/follow?ts={form_ts}&key=nope&id=QH-1001").status_code == 403
    anyway = client.post("/run", data={"ts": form_ts, "key": key, "platforms": "web", "force": "1"})
    assert "QH-1002 started" in anyway.text


def test_notify_me_replaces_the_duplicate_form_with_a_following_card(tmp_path):
    svc, _, slack = started(tmp_path)
    first_form = svc.store.get_public("QH-1001").form_message_ts
    form_ts = svc.post_form()
    assert svc.follow("QH-1001", "U2", form_ts=form_ts, progress_url="http://x/status/1") is None
    card = slack.updates[-1]
    assert card["ts"] == form_ts and card["text"] == "Following QH-1001"
    assert "<@U2> will be mentioned" in str(card["blocks"]) and "http://x/status/1" in str(card["blocks"])
    updates = len(slack.updates)
    svc.follow("QH-1001", "U3", form_ts=first_form)
    assert len(slack.updates) == updates  # a form that owns a request keeps its summary


def test_report_details_match_the_slack_summary(tmp_path):
    svc, _, slack = started(tmp_path)
    slack.user_name = lambda user_id: "Pournima"
    run_id = svc.store.jobs(svc.store.get_public("QH-1001").id)[0].pipeline_id
    lines = svc.report_details(run_id)
    assert "Storefront – Public shop · Requested by Pournima" in lines[0]
    assert lines[1] == "Application: Storefront · Platforms: Web · Coverage: Public shop · Environment: Staging"
    assert svc.report_details(999) is None


def test_report_names_the_application_under_test(tmp_path):
    svc, _, slack = service(tmp_path)
    slack.user_name = lambda user_id: "Pournima"
    svc.run_from_form("U1", REVIEW_CHANNEL_ID, svc.post_form(), selection(application="overview"))
    request = svc.store.get_public("QH-1001")
    assert request.application == "overview"
    run_id = svc.store.jobs(request.id)[0].pipeline_id
    lines = svc.report_details(run_id)
    assert "Overview – Public shop · Requested by Pournima" in lines[0]
    assert lines[1].startswith("Application: Overview · ")


def test_ios_only_submit_is_not_a_duplicate_of_a_recent_web_request(tmp_path):
    from ondemand.phone import FakePhone, Phone

    svc, _, _ = started(tmp_path)
    svc.phone = FakePhone(Phone("ios", "iPhone"))
    result = svc.run_from_form("U2", REVIEW_CHANNEL_ID, svc.post_form(), selection(platforms=["ios"]))
    assert not result.duplicate and result.public_id == "QH-1002"
    assert svc.store.get_public("QH-1002").platforms == ("ios",)
    again = svc.run_from_form("U3", REVIEW_CHANNEL_ID, svc.post_form(), selection(platforms=["ios"]))
    assert again.duplicate and again.public_id == "QH-1002"


def test_summary_keeps_a_logs_link_next_to_live_progress():
    from types import SimpleNamespace
    from ondemand.slack_ui import build_summary
    request = SimpleNamespace(public_id="QH-1002", status="failed", requester="U1")
    job = SimpleNamespace(platform="web", status="failed", report_url=None, failure_reason=None,
                          pipeline_url="http://x/status/2")
    text = str(build_summary(request, [job]))
    assert "<http://x/status/2|Report>" in text and "<http://x/runs/2/pytest.log|Logs>" in text
    request.status = job.status = "running"
    assert "<http://x/status/2|Live progress>" in str(build_summary(request, [job]))
