"""Cancel request on the summary card is a signed link, so it works without Slack Interactivity."""

from fastapi.testclient import TestClient

from ondemand.app import create_app, run_key_for
from ondemand.catalog import REVIEW_CHANNEL_ID

from test_canary_poc import fill_qa_pool, selection, service

SECRET = "run-secret"


def setup(tmp_path):
    svc, gitlab, slack = service(tmp_path)
    svc.cancel_link = lambda request: f"http://x/cancel?id={request.public_id}&key=k"
    client = TestClient(create_app(svc, signing_secret="s", run_secret=SECRET, requester_id="U9"))
    return svc, gitlab, slack, client


def start(svc):
    # force skips the duplicate offer, so a second call queues its own request
    return svc.run_from_form("U1", REVIEW_CHANNEL_ID, svc.post_form(requester="U1"), selection(), force=True).public_id


def cancel(client, public_id, key=None):
    return client.post("/cancel", data={"id": public_id, "key": key or run_key_for(SECRET, f"cancel:{public_id}")})


def card_button(slack, public_id):
    for update in reversed(slack.updates):
        if update["text"].startswith(public_id):
            for block in update["blocks"]:
                for element in block.get("elements", []):
                    if element.get("action_id") == "cancel_request":
                        return element
    return None


def test_only_the_requester_gets_the_cancel_link(tmp_path):
    svc, _, slack, _ = setup(tmp_path)
    first = start(svc)
    assert "url" not in card_button(slack, first)  # the public card's button does nothing for others
    [offer] = slack.ephemerals
    assert offer["user"] == "U1" and offer["thread_ts"] == svc.store.get_public(first).form_message_ts
    assert f"http://x/cancel?id={first}&key=k" in str(offer["blocks"])
    assert "Only you can see this" in str(offer["blocks"])


def test_without_a_link_nobody_gets_an_offer(tmp_path):
    svc, _, slack = service(tmp_path)
    start(svc)
    assert slack.ephemerals == []


def test_a_failed_offer_does_not_stop_the_run(tmp_path):
    svc, _, slack, _ = setup(tmp_path)

    def fail(*args, **kwargs):
        raise RuntimeError("slack down")

    slack.post_ephemeral = fail
    assert svc.store.get_public(start(svc)).status == "running"


def test_link_cancels_a_queued_request_and_leaves_the_running_one(tmp_path):
    svc, gitlab, slack, client = setup(tmp_path)
    first = start(svc)
    fill_qa_pool(svc, running=1)
    waiting = start(svc)
    page = cancel(client, waiting)
    assert page.status_code == 200 and f"{waiting} cancelled" in page.text
    assert svc.store.get_public(waiting).status == "cancelled"
    assert svc.store.get_public(first).status == "running"


def test_link_stops_a_running_request(tmp_path):
    svc, gitlab, slack, client = setup(tmp_path)
    first = start(svc)
    stopped = []
    svc.runner.cancel = stopped.append
    page = cancel(client, first)
    assert page.status_code == 200 and stopped
    assert any("Cancelling QH-1001" in r["text"] for r in slack.replies)


def test_a_link_for_one_request_cannot_cancel_another(tmp_path):
    svc, _, _, client = setup(tmp_path)
    first = start(svc)
    fill_qa_pool(svc, running=1)
    waiting = start(svc)
    assert cancel(client, waiting, key=run_key_for(SECRET, f"cancel:{first}")).status_code == 403
    assert cancel(client, waiting, key="nope").status_code == 403
    assert svc.store.get_public(waiting).status == "queued"


def test_notify_key_is_not_a_cancel_key(tmp_path):
    svc, _, _, client = setup(tmp_path)
    first = start(svc)
    ts = svc.store.get_public(first).form_message_ts
    assert cancel(client, first, key=run_key_for(SECRET, f"{ts}:{first}")).status_code == 403


def test_link_on_a_cancelled_request_says_so(tmp_path):
    svc, _, _, client = setup(tmp_path)
    start(svc)
    fill_qa_pool(svc, running=1)
    waiting = start(svc)
    cancel(client, waiting)
    page = cancel(client, waiting)
    assert page.status_code == 400 and "already cancelled" in page.text


def test_opening_the_cancel_link_only_asks_to_confirm(tmp_path):
    svc, _, _, client = setup(tmp_path)
    first = start(svc)
    page = client.get(f"/cancel?id={first}&key={run_key_for(SECRET, f'cancel:{first}')}")
    assert page.status_code == 200 and 'method="post"' in page.text and f"Cancel {first}" in page.text
    assert svc.store.get_public(first).status == "running"  # a link preview stops nothing
    assert client.get(f"/cancel?id={first}&key=nope").status_code == 403


def test_a_slack_failure_after_cancelling_still_says_cancelled(tmp_path):
    svc, _, slack, client = setup(tmp_path)
    start(svc)
    fill_qa_pool(svc, running=1)
    waiting = start(svc)

    def fail(*args, **kwargs):
        raise RuntimeError("slack down")

    slack.update_message = fail
    page = cancel(client, waiting)
    assert page.status_code == 200 and "Slack was not updated" in page.text
    assert svc.store.get_public(waiting).status == "cancelled"
