"""Proof of concept: one suite, the frontend messaging canary, in one review channel."""

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qs

from fastapi.testclient import TestClient

from ondemand.app import create_app, run_key_for
from ondemand.catalog import REVIEW_CHANNEL_ID, REVIEW_CHANNEL_NAME, canary_suite
from ondemand.gitlab import GitLabError
from ondemand.service import Service
from ondemand.slack_api import verify_signature
from ondemand.slack_ui import build_form, build_summary
from ondemand.store import Store


class FakeGitLab:
    def __init__(self, create_status=201, scripted=None):
        self.create_status = create_status
        self.created = []
        self.status = {}
        self.scripted = list(scripted or [])
        self._n = 100

    def create_pipeline(self, project, ref, variables):
        self.created.append({"project": project, "ref": ref, "variables": variables})
        if self.create_status >= 400:
            raise GitLabError(self.create_status, "gitlab rejected the pipeline")
        self._n += 1
        self.status[self._n] = "running"
        return {
            "id": self._n,
            "web_url": f"https://ci.example.com/example/group/checks/-/pipelines/{self._n}",
            "status": "pending",
        }

    def get_pipeline(self, project, pipeline_id):
        if self.scripted:
            self.status[pipeline_id] = self.scripted.pop(0)
        return {
            "id": pipeline_id,
            "web_url": f"https://ci.example.com/example/group/checks/-/pipelines/{pipeline_id}",
            "status": self.status[pipeline_id],
        }


    def get_pipeline_jobs(self, project, pipeline_id):
        return [{
            "id": 900 + pipeline_id,
            "name": "qualityhub-run",
            "status": self.status[pipeline_id],
            "started_at": "2026-10-30T10:00:00Z",
            "web_url": f"https://ci.example.com/example/group/checks/-/jobs/{900 + pipeline_id}",
        }]

    def get_job_trace(self, project, job_id):
        return ""

    def get_job_artifact(self, project, job_id, path):
        failed = 0 if self.status[job_id - 900] == "success" else 1
        return json.dumps([{
            "run_id": "20261030T101500Z", "recorded_at": "2026-10-30T10:15:00+00:00",
            "total": 10, "passed": 10 - failed, "failed": failed, "skipped": 0, "categories": {},
        }]).encode()


class FakeSlack:
    def __init__(self):
        self.posts = []
        self.updates = []
        self.replies = []
        self.responses = []
        self.ephemerals = []
        self.threads = []
        self._n = 0

    def post_ephemeral(self, channel, user, text, blocks, thread_ts=None):
        self.ephemerals.append({"channel": channel, "user": user, "text": text, "blocks": blocks,
                                "thread_ts": thread_ts})

    def respond(self, response_url, text, replace=False):
        self.responses.append({"response_url": response_url, "text": text, "replace": replace})

    def post_message(self, channel, text, blocks, thread_ts=None):
        self._n += 1
        ts = f"170000000{self._n}.000100"
        self.posts.append({"channel": channel, "text": text, "blocks": blocks, "thread_ts": thread_ts, "ts": ts})
        return ts

    def update_message(self, channel, ts, text, blocks):
        self.updates.append({"channel": channel, "ts": ts, "text": text, "blocks": blocks})

    def reply(self, channel, thread_ts, text):
        self.replies.append({"channel": channel, "thread_ts": thread_ts, "text": text})
        return "reply.ts"

    def thread_replies(self, channel, thread_ts, oldest):
        return [m for m in self.threads if float(m["ts"]) > float(oldest or 0)]

    def permalink(self, channel, ts):
        return f"https://slack.com/archives/{channel}/p{ts.replace('.', '')}"


def run_now(work):
    work()


def service(tmp_path, gitlab=None, slack=None):
    gitlab = gitlab or FakeGitLab()
    slack = slack or FakeSlack()
    store = Store(tmp_path / "poc.sqlite")
    return Service(store=store, gitlab=gitlab, slack=slack), gitlab, slack


def fill_qa_pool(svc, running=0):
    """Start runs until 3 QA sessions are in progress. The next one stays queued."""
    from ondemand.catalog import QA_POOL_LIMIT
    for n in range(QA_POOL_LIMIT - running):
        svc.run_from_form(f"U_POOL{n}", svc.channel, svc.post_form(), selection(), force=True)


def selection(**overrides):
    base = {
        "team": "messaging",
        "application": "storefront",
        "platforms": ["web"],
        "environment": "staging",
        "test_type": "full-messaging",
    }
    base.update(overrides)
    return base


def test_catalog_is_only_the_frontend_test():
    suite = canary_suite()
    assert suite.gitlab_project == "example/group/checks"
    assert suite.gitlab_ref == "main"
    assert suite.platform == "web"
    assert suite.area_id == "messaging"
    assert REVIEW_CHANNEL_NAME and REVIEW_CHANNEL_ID


def test_form_offers_only_the_canary_and_posts_in_the_review_channel(tmp_path):
    svc, _, slack = service(tmp_path)
    ts = svc.post_form()
    form = build_form()
    assert slack.posts[0]["channel"] == REVIEW_CHANNEL_ID
    assert slack.posts[0]["ts"] == ts
    assert "Please configure your test execution." in slack.posts[0]["text"]
    encoded = json.dumps(form)
    assert "Storefront" in encoded
    assert "Full non-regression" in encoded
    platforms = next(b for b in form if b.get("block_id") == "platforms")["element"]
    assert [o["value"] for o in platforms["options"]] == ["web", "ios", "android", "desktop"]
    assert [o["value"] for o in platforms["initial_options"]] == ["web"]
    desktop = next(o for o in platforms["options"] if o["value"] == "desktop")
    assert "description" not in desktop
    button = form[-1]["elements"][0]
    assert button["action_id"] == "run_tests"
    assert button["style"] == "primary"
    assert button["text"]["text"] == "Run Tests"


def test_run_triggers_the_canary_pipeline_and_keeps_updates_in_the_thread(tmp_path):
    svc, gitlab, slack = service(tmp_path)
    form_ts = svc.post_form()
    result = svc.run_from_form("U123", REVIEW_CHANNEL_ID, form_ts, selection())

    assert result.public_id == "QH-1001"
    assert result.status == "running"
    assert gitlab.created == [{
        "project": "example/group/checks",
        "ref": "main",
        "variables": {"QH_REQUEST_ID": "QH-1001", "QH_TITLE": "Storefront"},
    }]
    assert slack.updates[0]["ts"] == form_ts
    assert "QH-1001" in slack.updates[0]["text"]
    assert "Running" in slack.updates[0]["text"]
    assert all(reply["thread_ts"] == form_ts for reply in slack.replies)
    queued = slack.replies[0]["text"]
    started = slack.replies[1]["text"]
    assert "<@U123>" not in queued
    assert "<@U123>" in started
    assert "pipelines/101" in started
    stored = svc.store.get_public("QH-1001")
    assert stored.slack_channel == REVIEW_CHANNEL_ID
    assert stored.form_message_ts == form_ts
    assert stored.permalink.startswith(f"https://slack.com/archives/{REVIEW_CHANNEL_ID}/p")


def test_a_second_click_does_not_start_a_second_pipeline(tmp_path):
    svc, gitlab, slack = service(tmp_path)
    form_ts = svc.post_form()
    first = svc.run_from_form("U123", REVIEW_CHANNEL_ID, form_ts, selection())
    second = svc.run_from_form("U123", REVIEW_CHANNEL_ID, form_ts, selection())
    assert second.public_id == first.public_id
    assert len(gitlab.created) == 1
    assert len(slack.replies) == 2


def test_three_qa_sessions_run_together_and_the_fourth_waits(tmp_path):
    svc, gitlab, slack = service(tmp_path)
    forms = [svc.post_form() for _ in range(4)]
    results = [
        svc.run_from_form(f"U{index}", REVIEW_CHANNEL_ID, form_ts, selection(), force=index > 0)
        for index, form_ts in enumerate(forms)
    ]

    assert [result.status for result in results] == ["running", "running", "running", "queued"]
    assert results[3].public_id == "QH-1004"
    assert len(gitlab.created) == 3
    assert "Up to 3 QA sessions run at once." in slack.replies[-1]["text"]

    gitlab.status[101] = "success"
    svc.poll()
    assert svc.store.get_public("QH-1001").status == "passed"
    assert svc.store.get_public("QH-1004").status == "running"
    assert len(gitlab.created) == 4
    started = [reply for reply in slack.replies if reply["thread_ts"] == forms[3]][-1]
    assert "<@U3>" in started["text"]


def test_a_failed_pipeline_is_not_reported_as_passed(tmp_path):
    gitlab = FakeGitLab()
    svc, gitlab, slack = service(tmp_path, gitlab)
    form_ts = svc.post_form()
    svc.run_from_form("U1", REVIEW_CHANNEL_ID, form_ts, selection())
    gitlab.status[101] = "failed"
    svc.poll()
    stored = svc.store.get_public("QH-1001")
    assert stored.status == "failed"
    summary = build_summary(stored, svc.store.jobs(stored.id))
    assert "Passed" not in json.dumps(summary)
    assert "Failed" in json.dumps(summary)


def test_unconfigured_selection_does_not_trigger_gitlab(tmp_path):
    svc, gitlab, slack = service(tmp_path)
    form_ts = svc.post_form()
    result = svc.run_from_form("U1", REVIEW_CHANNEL_ID, form_ts, selection(platforms=["desktop"]))
    assert result.error == "That selection is not configured. This proof of concept runs the Frontend Test on Web only."
    assert gitlab.created == []
    assert svc.store.get_public("QH-1001") is None


def test_gitlab_outage_stays_queued_then_fails_after_the_retry_budget(tmp_path):
    gitlab = FakeGitLab(create_status=503)
    svc, gitlab, slack = service(tmp_path, gitlab)
    form_ts = svc.post_form()
    result = svc.run_from_form("U1", REVIEW_CHANNEL_ID, form_ts, selection())
    assert result.status == "queued"
    assert svc.store.jobs_for_public("QH-1001")[0].retry_count == 1

    svc.dispatch()
    assert svc.store.jobs_for_public("QH-1001")[0].retry_count == 2
    assert svc.store.get_public("QH-1001").status == "queued"

    svc.dispatch()
    stored = svc.store.get_public("QH-1001")
    assert stored.status == "failed"
    assert "gitlab" in svc.store.jobs_for_public("QH-1001")[0].failure_reason.lower()
    assert "<@U1>" in slack.replies[-1]["text"]


def test_missing_gitlab_token_is_a_failure_not_a_pass(tmp_path):
    class Denied(FakeGitLab):
        def create_pipeline(self, project, ref, variables):
            raise GitLabError(401, "GITLAB_TOKEN is not set")

    svc, _, slack = service(tmp_path, Denied())
    form_ts = svc.post_form()
    svc.run_from_form("U1", REVIEW_CHANNEL_ID, form_ts, selection())
    # 401 is not retried
    assert svc.store.get_public("QH-1001").status == "failed"
    assert "Passed" not in slack.replies[-1]["text"]


def test_requests_from_another_channel_are_accepted(tmp_path):
    svc, gitlab, slack = service(tmp_path)
    form_ts = svc.post_form(requester="U1", channel="C0OTHER")
    result = svc.run_from_form("U1", "C0OTHER", form_ts, selection())
    assert result.error is None
    assert result.public_id == "QH-1001"
    assert gitlab.created
    assert slack.posts[0]["channel"] == "C0OTHER"


def test_slack_signature(tmp_path):
    body = f"command=%2Frun-tests&user_id=U1&channel_id={REVIEW_CHANNEL_ID}".encode()
    secret = "signing-secret"
    stamp = str(int(time.time()))
    digest = hmac.new(secret.encode(), f"v0:{stamp}:".encode() + body, hashlib.sha256).hexdigest()
    assert verify_signature(body, stamp, f"v0={digest}", secret)
    assert not verify_signature(body, stamp, "v0=nope", secret)
    assert not verify_signature(body, "1", f"v0={digest}", secret)

    gitlab = FakeGitLab()
    slack = FakeSlack()
    svc, _, _ = service(tmp_path, gitlab, slack)
    app = create_app(svc, signing_secret=secret, background=run_now)
    client = TestClient(app)
    bad = client.post("/slack/commands", content=body, headers={
        "X-Slack-Request-Timestamp": stamp,
        "X-Slack-Signature": "v0=nope",
        "Content-Type": "application/x-www-form-urlencoded",
    })
    assert bad.status_code == 401

    ok = client.post("/slack/commands", content=body, headers={
        "X-Slack-Request-Timestamp": stamp,
        "X-Slack-Signature": f"v0={digest}",
        "Content-Type": "application/x-www-form-urlencoded",
    })
    assert ok.status_code == 200
    assert slack.posts[0]["channel"] == REVIEW_CHANNEL_ID
    payload = ok.json()
    assert payload["response_type"] == "ephemeral"
    assert payload["text"] == "Configure the Frontend Test in this Slack channel."


def test_interaction_runs_the_selection_from_the_message_state(tmp_path):
    svc, gitlab, slack = service(tmp_path)
    form_ts = svc.post_form()
    secret = "signing-secret"
    app = create_app(svc, signing_secret=secret, background=run_now)
    client = TestClient(app)
    payload = {
        "type": "block_actions",
        "user": {"id": "U123"},
        "channel": {"id": REVIEW_CHANNEL_ID},
        "message": {"ts": form_ts},
        "actions": [{"action_id": "run_tests", "value": "run"}],
        "state": {"values": {
            "team": {"team": {"selected_option": {"value": "messaging"}}},
            "application": {"application": {"selected_option": {"value": "storefront"}}},
            "platforms": {"platforms": {"selected_options": [{"value": "web"}]}},
            "environment": {"environment": {"selected_option": {"value": "staging"}}},
            "test_type": {"test_type": {"selected_option": {"value": "full-messaging"}}},
        }},
    }
    from urllib.parse import urlencode
    body = urlencode({"payload": json.dumps(payload)}).encode()
    stamp = str(int(time.time()))
    digest = hmac.new(secret.encode(), f"v0:{stamp}:".encode() + body, hashlib.sha256).hexdigest()
    response = client.post("/slack/interactions", content=body, headers={
        "X-Slack-Request-Timestamp": stamp,
        "X-Slack-Signature": f"v0={digest}",
        "Content-Type": "application/x-www-form-urlencoded",
    })
    assert response.status_code == 200
    assert gitlab.created[0]["variables"]["QH_REQUEST_ID"] == "QH-1001"
    assert parse_qs(body.decode())["payload"][0]


def test_run_tests_link_starts_once_without_a_second_click(tmp_path):
    svc, gitlab, _ = service(tmp_path)
    form_ts = svc.post_form()
    secret = "run-secret"
    app = create_app(svc, signing_secret="signing-secret", run_secret=secret, requester_id="U123")
    client = TestClient(app)
    key = run_key_for(secret, form_ts)

    page = client.post("/run", data={"ts": form_ts, "key": key, "platforms": "web"})
    assert page.status_code == 200
    assert "QH-1001 started" in page.text
    assert len(gitlab.created) == 1

    reopened = client.get(f"/run?ts={form_ts}&key={key}")
    assert "QH-1001" in reopened.text
    assert len(gitlab.created) == 1

    again = client.get("/run", params={"ts": form_ts, "key": "nope"})
    assert again.status_code == 403



def test_form_lists_applications_and_both_environments():
    form = build_form()
    application = next(b for b in form if b.get("block_id") == "application")
    assert application["dispatch_action"] is True
    assert [o["text"]["text"] for o in application["element"]["options"]] == [
        "Storefront",
        "Overview (not configured yet)",
        "Settings Hub (not configured yet)",
        "Amazon (not configured yet)",
        "Google (not configured yet)",
        "Apple (not configured yet)",
        "Netflix (not configured yet)",
    ]
    assert application["element"]["initial_option"]["value"] == "storefront"
    environment = next(b for b in form if b.get("block_id") == "environment")["element"]
    assert [o["value"] for o in environment["options"]] == ["staging", "production"]
    assert environment["initial_option"]["value"] == "staging"


def test_overview_and_settings_hub_offer_web_only():
    for application in ("overview", "settings-hub"):
        form = build_form("http://x/run", application)
        platforms = next(b for b in form if b.get("block_id") == "platforms")["element"]
        assert [o["value"] for o in platforms["options"]] == ["web"]
        assert "initial_options" not in platforms
        assert "url" not in form[-1]["elements"][0]


def test_production_selection_is_rejected(tmp_path):
    svc, _, _ = service(tmp_path)
    ts = svc.post_form()
    selection = {"team": "messaging", "application": "storefront", "platforms": ["web"],
                 "environment": "production", "test_type": "full-messaging"}
    assert svc.run_from_form("U1", REVIEW_CHANNEL_ID, ts, selection).error


def test_choosing_overview_redraws_the_form_with_web_only_and_keeps_the_link(tmp_path):
    svc, gitlab, slack = service(tmp_path)
    form_ts = svc.post_form()
    secret = "signing-secret"
    client = TestClient(create_app(svc, signing_secret=secret, background=run_now))
    payload = {
        "type": "block_actions",
        "user": {"id": "U123"},
        "channel": {"id": REVIEW_CHANNEL_ID},
        "message": {"ts": form_ts, "blocks": build_form("http://x/run?ts=1")},
        "actions": [{"action_id": "application", "selected_option": {"value": "overview"}}],
    }
    from urllib.parse import urlencode
    body = urlencode({"payload": json.dumps(payload)}).encode()
    stamp = str(int(time.time()))
    digest = hmac.new(secret.encode(), f"v0:{stamp}:".encode() + body, hashlib.sha256).hexdigest()
    response = client.post("/slack/interactions", content=body, headers={
        "X-Slack-Request-Timestamp": stamp,
        "X-Slack-Signature": f"v0={digest}",
        "Content-Type": "application/x-www-form-urlencoded",
    })
    assert response.status_code == 200
    assert gitlab.created == []
    blocks = slack.updates[-1]["blocks"]
    platforms = next(b for b in blocks if b.get("block_id") == "platforms")["element"]
    assert [o["value"] for o in platforms["options"]] == ["web"]
    assert blocks[-1]["elements"][0]["action_id"] == "run_tests"
    assert "url" not in blocks[-1]["elements"][0]


def test_the_form_has_no_team_dropdown():
    from ondemand.catalog import load_catalog, teams
    form = build_form()
    assert not any(b.get("block_id") == "team" for b in form)
    assert [t for t, _, runnable in teams(load_catalog()) if runnable] == [
        "messaging", "calls-routing", "numbers-aima"]


def test_numbers_team_opens_on_overview_web_not_configured():
    form = build_form(team="numbers")
    application = next(b for b in form if b.get("block_id") == "application")["element"]
    assert application["initial_option"]["value"] == "overview"
    assert not any(b.get("block_id") == "areas" for b in form)
    platforms = next(b for b in form if b.get("block_id") == "platforms")["element"]
    assert [o["description"]["text"] for o in platforms["options"]] == ["Not configured yet"]


def test_the_runnable_catalog_sources_are_the_canary_and_the_phone_tags():
    from ondemand.catalog import areas, canary_suite, load_catalog
    suite = canary_suite()
    runnable = [(a.id, p) for a in areas(load_catalog(), suite.team_id, suite.application_id)
                for p in a.sources if a.runnable_on(p)]
    assert runnable == [
        (suite.area_id, suite.platform),
        ("messaging", "mobile"),
        ("conversations", "mobile"),
    ]


def test_catalog_labels_fit_slack_limits():
    from ondemand.catalog import areas, applications, load_catalog
    catalog = load_catalog()
    for team_id, team in catalog["teams"].items():
        assert len(team["name"]) + 22 <= 75
        for app in applications(catalog, team_id):
            found = areas(catalog, team_id, app)
            assert 0 < len(found) <= 10
            assert all(len(a.name) <= 75 for a in found)


def test_test_types_are_grouped_and_only_messaging_runs():
    test_type = next(b for b in build_form() if b.get("block_id") == "test_type")["element"]
    groups = {g["label"]["text"]: [o["text"]["text"] for o in g["options"]] for g in test_type["option_groups"]}
    assert groups == {
        "Fixed coverage": [
            "Full non-regression",
            "Full regression (not configured yet)",
            "Complete app (not configured yet)",
        ],
        "Targeted": [
            "MR (not configured yet)",
            "Ticket (not configured yet)",
        ],
    }
    assert test_type["initial_option"]["value"] == "full-messaging"
