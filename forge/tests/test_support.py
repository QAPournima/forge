"""A support agent pastes a customer problem and the thread replays it."""

import time

from ondemand.app import handle_interaction
from ondemand.bugfix import DUMMY_BUGS
from ondemand.catalog import REVIEW_CHANNEL_ID
from ondemand.service import Service
from ondemand.store import Store

from test_canary_poc import FakeGitLab
from test_keyword import ChannelSlack


def _service(tmp_path):
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    svc.watch_channel()
    svc._last_seen = "100.000000"
    return svc, slack


def _ask(svc, slack, text, ts="101.000001", user="U_ANA"):
    slack.inbox.append({"ts": ts, "user": user, "text": text})
    svc.watch_channel()


def test_a_thin_customer_note_is_not_reproduced_and_asks_for_details(tmp_path):
    svc, slack = _service(tmp_path)
    _ask(svc, slack, "qualityhub support The customer says checkout is broken.")
    assert any("Not reproduced" in reply["text"] for reply in slack.replies)
    assert any("Steps to reproduce" in reply["text"] and "Log" in reply["text"] and "AI notes" in reply["text"]
               for reply in slack.replies)
    blocks = slack.posts[-1]["blocks"]
    assert "Add details" in str(blocks)
    assert "Create bug" not in str(blocks)
    assert svc.store.queued_jobs(svc.suite.pool) == []


def test_a_complete_customer_note_is_reproduced_and_can_file_a_bug(tmp_path):
    svc, slack = _service(tmp_path)
    _ask(
        svc, slack,
        "qualityhub support The customer cannot pay.\n"
        "account: ada@shop.test\n"
        "data: visa ending 4242\n"
        "Open the cart.\n"
        "The card is declined.",
    )
    finding = next(reply["text"] for reply in slack.replies if "Reproduced" in reply["text"])
    assert "Not reproduced" not in finding
    assert "ada@shop.test" in finding
    assert "visa ending 4242" in finding
    assert "declined" in finding
    card = slack.posts[-1]
    assert "Create bug" in str(card["blocks"])
    public_id = card["blocks"][1]["elements"][0]["value"]
    error = handle_interaction(svc, {
        "user": {"id": "U_ANA"},
        "channel": {"id": REVIEW_CHANNEL_ID},
        "message": {"ts": card["ts"]},
        "actions": [{"action_id": "create_jira_bug", "value": public_id}],
        "response_url": "https://hooks.slack.test/support",
    }, lambda *_: {})
    assert error is None
    assert "Filed <https://jira.example.com/browse/NOR-" in slack.replies[-1]["text"]
    filed = list(DUMMY_BUGS.glob("NOR-*.yaml"))
    created = [path for path in filed if public_id in path.read_text()]
    for path in created:
        path.unlink()


def test_more_details_run_the_case_again(tmp_path):
    svc, slack = _service(tmp_path)
    _ask(svc, slack, "qualityhub support Checkout is broken.")
    card = slack.posts[-1]
    case_id = card["blocks"][1]["elements"][0]["value"]
    error = handle_interaction(svc, {
        "user": {"id": "U_BEN"},
        "channel": {"id": REVIEW_CHANNEL_ID},
        "message": {"ts": card["ts"]},
        "actions": [{"action_id": "support_more", "value": case_id}],
    }, lambda *_: {})
    assert error == "Only <@U_ANA> can add details."
    assert handle_interaction(svc, {
        "user": {"id": "U_ANA"},
        "channel": {"id": REVIEW_CHANNEL_ID},
        "message": {"ts": card["ts"]},
        "actions": [{"action_id": "support_more", "value": case_id}],
    }, lambda *_: {}) is None
    assert any("account to use" in reply["text"] for reply in slack.replies)
    slack.threads.append({
        "ts": f"{time.time() + 5:.6f}", "user": "U_ANA",
        "text": "account: ada@shop.test\ndata: one baby walker\nOpen the cart.\nThe card is declined.",
    })
    svc.read_reviews()
    assert any(reply["text"].startswith("<@U_ANA>\n*QH-") and "Reproduced" in reply["text"] and "Not reproduced" not in reply["text"]
               for reply in slack.replies)
    assert "Create bug" in str(slack.posts[-1]["blocks"])


def test_an_empty_support_command_explains_itself(tmp_path):
    svc, slack = _service(tmp_path)
    _ask(svc, slack, "qualityhub support")
    assert "qualityhub support <what the customer hit>" in slack.replies[-1]["text"]
    assert slack.posts == []
