"""A plain 'qualityhub' message in the channel posts a form for that person."""

from fastapi.testclient import TestClient

from ondemand.app import create_app, run_key_for
from ondemand.catalog import REVIEW_CHANNEL_ID

from test_canary_poc import FakeSlack, service


class ChannelSlack(FakeSlack):
    def __init__(self):
        super().__init__()
        self.inbox = []
        self.reactions = []

    def history(self, channel, oldest):
        return [m for m in self.inbox if float(m["ts"]) > float(oldest)]

    def add_reaction(self, channel, ts, name):
        self.reactions.append((ts, name))


def watching(tmp_path):
    slack = ChannelSlack()
    svc, gitlab, _ = service(tmp_path, slack=slack)
    svc.watch_channel()  # first call only marks "now"
    svc._last_seen = "100.000000"
    return svc, gitlab, slack


def test_keyword_posts_a_form_for_the_person_and_reacts(tmp_path):
    svc, _, slack = watching(tmp_path)
    slack.inbox = [
        {"ts": "101.000001", "user": "U_ANA", "text": "qualityhub"},
        {"ts": "102.000001", "user": "U_BEN", "text": " /QualityHub "},
        {"ts": "103.000001", "user": "U_CAT", "text": "what is qualityhub?"},
        {"ts": "104.000001", "user": "U_BOT", "bot_id": "B1", "text": "qualityhub"},
        {"ts": "105.000001", "user": "U_DAN", "subtype": "channel_join", "text": "qualityhub"},
    ]
    svc.watch_channel(lambda ts: f"http://x/run?ts={ts}")
    assert [ts for ts, _ in slack.reactions] == ["101.000001", "102.000001"]
    forms = [p for p in slack.posts if "Please configure" in p["text"]]
    assert len(forms) == 2
    assert "for <@U_ANA>" in str(forms[0]["blocks"])
    assert svc.store.form_requester(REVIEW_CHANNEL_ID, forms[1]["ts"]) == "U_BEN"
    assert "http://x/run?ts=" in str(slack.updates[-1]["blocks"])


def test_each_message_is_handled_once(tmp_path):
    svc, _, slack = watching(tmp_path)
    slack.inbox = [{"ts": "101.000001", "user": "U_ANA", "text": "qualityhub"}]
    svc.watch_channel()
    svc.watch_channel()
    assert len(slack.posts) == 1


def test_first_watch_ignores_older_messages(tmp_path):
    slack = ChannelSlack()
    slack.inbox = [{"ts": "101.000001", "user": "U_ANA", "text": "qualityhub"}]
    svc, _, _ = service(tmp_path, slack=slack)
    svc.watch_channel()
    svc.watch_channel()
    assert slack.posts == []


def test_run_link_uses_the_person_who_asked_for_the_form(tmp_path):
    svc, gitlab, slack = watching(tmp_path)
    slack.inbox = [{"ts": "101.000001", "user": "U_ANA", "text": "qualityhub"}]
    svc.watch_channel()
    form_ts = slack.posts[0]["ts"]
    secret = "run-secret"
    client = TestClient(create_app(svc, signing_secret="s", run_secret=secret, requester_id="U_ENV"))
    client.post("/run", data={"ts": form_ts, "key": run_key_for(secret, form_ts), "platforms": "web"})
    assert svc.store.get_public("QH-1001").requester == "U_ANA"
