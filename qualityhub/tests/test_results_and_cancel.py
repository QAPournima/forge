"""Results come from the canary job's own history/index.json, not the pipeline status."""

import json

from ondemand.gitlab import GitLabError
from ondemand.results import _artifacts_url, read_canary_result
from ondemand.slack_ui import build_summary

from test_canary_poc import FakeGitLab, FakeSlack, fill_qa_pool, run_now, selection, service

PROJECT = "example/group/checks"
JOB_URL = "https://ci.example.com/example/group/checks/-/jobs/900"
ARTIFACTS = "https://ci.example.com/-/qa/Frontend_Test/-/jobs/900/artifacts"


def entry(run_id, recorded_at, passed, failed, skipped=0, categories=None):
    return {
        "run_id": run_id,
        "recorded_at": recorded_at,
        "total": passed + failed + skipped,
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "duration_seconds": 600,
        "categories": categories or {},
    }


class ResultGitLab(FakeGitLab):
    """A pipeline whose canary job ran at 10:00 and wrote index.json."""

    def __init__(self, index=None, job_status="success", jobs=None, report=True, **kwargs):
        super().__init__(**kwargs)
        self.index = index
        self.report = report
        self.job_status = job_status
        self.jobs = jobs
        self.cancelled = []

    def get_pipeline_jobs(self, project, pipeline_id):
        if self.jobs is not None:
            return self.jobs
        return [
            {"id": 901, "name": "pages", "status": "success", "web_url": JOB_URL.replace("900", "901")},
            {
                "id": 900,
                "name": "qualityhub-run",
                "status": self.job_status,
                "started_at": "2026-10-30T10:00:00.000Z",
                "web_url": JOB_URL,
            },
        ]

    def get_job_artifact(self, project, job_id, path):
        if path.endswith("/report/index.html"):
            if not self.report:
                raise GitLabError(404, "404 Not found")
            return b"<html></html>"
        assert path == "history/index.json"
        if self.index is None:
            raise GitLabError(404, "404 Not found")
        return json.dumps(self.index).encode()

    def cancel_pipeline(self, project, pipeline_id):
        self.cancelled.append(pipeline_id)
        self.status[pipeline_id] = "canceled"
        return {"id": pipeline_id, "status": "canceled"}


OLD = entry("20261029T090000Z", "2026-10-29T09:00:00+00:00", passed=20, failed=0)


def test_failed_scenarios_fail_the_request_even_when_the_pipeline_is_green():
    # allow_failure: true keeps the pipeline "success" while the job fails.
    new = entry("20261030T101500Z", "2026-10-30T10:15:00+00:00", passed=18, failed=2, skipped=1,
                categories={"whatsapp": {"total": 5, "passed": 3, "failed": 2, "skipped": 0}})
    gitlab = ResultGitLab(index=[OLD, new], job_status="failed")
    result = read_canary_result(gitlab, PROJECT, 101)
    assert result.status == "failed"
    assert (result.passed, result.failed, result.skipped, result.total) == (18, 2, 1, 21)
    assert result.categories["whatsapp"]["failed"] == 2
    assert result.report_url == ARTIFACTS + "/history/20261030T101500Z/report/index.html"
    assert result.job_url == JOB_URL


def test_report_link_falls_back_to_the_canary_page_without_the_qualityhub_report():
    new = entry("20261030T101500Z", "2026-10-30T10:15:00+00:00", passed=21, failed=0)
    result = read_canary_result(ResultGitLab(index=[OLD, new], report=False), PROJECT, 101)
    assert result.report_url == ARTIFACTS + "/history/20261030T101500Z/report.html"


def test_all_scenarios_passing_is_passed():
    new = entry("20261030T101500Z", "2026-10-30T10:15:00+00:00", passed=21, failed=0)
    result = read_canary_result(ResultGitLab(index=[OLD, new]), PROJECT, 101)
    assert result.status == "passed"


def test_only_restored_history_is_not_a_pass():
    # The job restores yesterday's index.json. Without a new entry nothing ran.
    result = read_canary_result(ResultGitLab(index=[OLD]), PROJECT, 101)
    assert result.status == "failed"
    assert "no results" in result.reason.lower()


def test_missing_artifact_is_not_a_pass():
    result = read_canary_result(ResultGitLab(index=None), PROJECT, 101)
    assert result.status == "failed"
    assert "no results" in result.reason.lower()


def test_failed_job_with_clean_counts_is_still_failed():
    new = entry("20261030T101500Z", "2026-10-30T10:15:00+00:00", passed=21, failed=0)
    result = read_canary_result(ResultGitLab(index=[OLD, new], job_status="failed"), PROJECT, 101)
    assert result.status == "failed"
    assert "job failed" in result.reason.lower()


def test_all_skipped_is_skipped_not_passed():
    new = entry("20261030T101500Z", "2026-10-30T10:15:00+00:00", passed=0, failed=0, skipped=4)
    result = read_canary_result(ResultGitLab(index=[OLD, new]), PROJECT, 101)
    assert result.status == "skipped"


def test_pipeline_without_the_canary_job_is_not_configured():
    gitlab = ResultGitLab(jobs=[{"id": 901, "name": "pages", "status": "success", "web_url": ""}])
    result = read_canary_result(gitlab, PROJECT, 101)
    assert result.status == "not_configured"


def test_cancelled_job_is_cancelled():
    result = read_canary_result(ResultGitLab(index=[OLD], job_status="canceled"), PROJECT, 101)
    assert result.status == "cancelled"


def _run(tmp_path, gitlab):
    svc, _, slack = service(tmp_path, gitlab=gitlab)
    ts = svc.post_form()
    svc.run_from_form("U_REQ", svc.channel, ts, selection())
    return svc, slack, ts


def test_final_reply_has_counts_areas_and_report_link(tmp_path):
    new = entry("20261030T101500Z", "2026-10-30T10:15:00+00:00", passed=18, failed=2, skipped=1,
                categories={"whatsapp": {"total": 5, "passed": 3, "failed": 2, "skipped": 0},
                            "sms": {"total": 16, "passed": 15, "failed": 0, "skipped": 1}})
    gitlab = ResultGitLab(index=[OLD, new], job_status="failed", scripted=["success"])
    svc, slack, ts = _run(tmp_path, gitlab)
    svc.poll()

    request = svc.store.get_public("QH-1001")
    assert request.status == "failed"
    final = slack.replies[-1]
    assert final["thread_ts"] == ts
    text = final["text"]
    assert "<@U_REQ>" in text
    assert "18 passed" in text and "2 failed" in text and "1 skipped" in text
    assert "Whatsapp" in text and "Sms" in text
    assert "report/index.html" in text
    assert JOB_URL in text
    job = svc.store.jobs(request.id)[0]
    assert job.report_url.endswith("report/index.html")
    assert json.loads(job.result_json)["failed"] == 2


def test_green_pipeline_with_no_new_results_is_reported_failed(tmp_path):
    gitlab = ResultGitLab(index=[OLD], scripted=["success"])
    svc, slack, _ = _run(tmp_path, gitlab)
    svc.poll()
    assert svc.store.get_public("QH-1001").status == "failed"
    assert "Passed" not in slack.replies[-1]["text"]


def test_parent_message_shows_status_config_queue_and_cancel(tmp_path):
    gitlab = ResultGitLab(index=[OLD])
    svc, slack, _ = _run(tmp_path, gitlab)
    # The fourth request waits. The first three fill the QA pool.
    fill_qa_pool(svc, running=1)
    ts2 = svc.post_form()
    svc.run_from_form("U_TWO", svc.channel, ts2, selection(), force=True)
    request = svc.store.get_public("QH-1004")
    blocks = build_summary(request, svc.store.jobs(request.id), queue_position=1)
    encoded = json.dumps(blocks)
    assert "QH-1004" in encoded
    assert "Requested by <@U_TWO>" in encoded
    assert "Queue position: 1" in encoded
    assert "Staging" in encoded
    buttons = [e for b in blocks if b["type"] == "actions" for e in b["elements"]]
    assert buttons[0]["action_id"] == "cancel_request"
    assert buttons[0]["style"] == "danger"


def test_finished_request_has_no_cancel_button(tmp_path):
    new = entry("20261030T101500Z", "2026-10-30T10:15:00+00:00", passed=21, failed=0)
    gitlab = ResultGitLab(index=[OLD, new], scripted=["success"])
    svc, slack, _ = _run(tmp_path, gitlab)
    svc.poll()
    blocks = slack.updates[-1]["blocks"]
    assert "cancel_request" not in json.dumps(blocks)
    assert "Passed" in json.dumps(blocks)


def test_requester_cancels_a_queued_request_without_touching_gitlab(tmp_path):
    gitlab = ResultGitLab(index=[OLD])
    svc, slack, _ = _run(tmp_path, gitlab)
    fill_qa_pool(svc, running=1)
    ts2 = svc.post_form()
    svc.run_from_form("U_TWO", svc.channel, ts2, selection(), force=True)
    message = svc.cancel("U_TWO", svc.channel, ts2)
    assert message is None
    assert svc.store.get_public("QH-1004").status == "cancelled"
    assert gitlab.cancelled == []
    assert len(gitlab.created) == 3
    assert slack.replies[-1]["thread_ts"] == ts2
    assert "cancelled" in slack.replies[-1]["text"].lower()
    # Freed slot: when the first finishes, the cancelled one never starts.
    gitlab.scripted = ["success"]
    svc.poll()
    assert len(gitlab.created) == 3


def test_requester_cancels_a_running_request_by_cancelling_the_pipeline(tmp_path):
    gitlab = ResultGitLab(index=[OLD], job_status="canceled")
    svc, slack, ts = _run(tmp_path, gitlab)
    assert svc.cancel("U_REQ", svc.channel, ts) is None
    assert gitlab.cancelled == [101]
    svc.poll()
    assert svc.store.get_public("QH-1001").status == "cancelled"
    assert "cancelled" in slack.replies[-1]["text"].lower()


def test_only_the_requester_can_cancel(tmp_path):
    gitlab = ResultGitLab(index=[OLD])
    svc, _, ts = _run(tmp_path, gitlab)
    message = svc.cancel("U_SOMEONE_ELSE", svc.channel, ts)
    assert "only" in message.lower()
    assert gitlab.cancelled == []
    assert svc.store.get_public("QH-1001").status == "running"


def _click(client, secret, payload):
    import hashlib
    import hmac
    import time
    from urllib.parse import urlencode

    body = urlencode({"payload": json.dumps(payload)}).encode()
    stamp = str(int(time.time()))
    digest = hmac.new(secret.encode(), f"v0:{stamp}:".encode() + body, hashlib.sha256).hexdigest()
    return client.post("/slack/interactions", content=body, headers={
        "X-Slack-Request-Timestamp": stamp,
        "X-Slack-Signature": f"v0={digest}",
        "Content-Type": "application/x-www-form-urlencoded",
    })


def test_cancel_button_from_someone_else_answers_them_privately(tmp_path):
    from fastapi.testclient import TestClient

    from ondemand.app import create_app

    gitlab = ResultGitLab(index=[OLD])
    svc, slack, ts = _run(tmp_path, gitlab)
    client = TestClient(create_app(svc, signing_secret="s", background=run_now))
    response = _click(client, "s", {
        "type": "block_actions",
        "user": {"id": "U_OTHER"},
        "channel": {"id": svc.channel},
        "message": {"ts": ts},
        "response_url": "https://hooks.slack.com/actions/x",
        "actions": [{"action_id": "cancel_request", "value": "QH-1001"}],
    })
    assert response.status_code == 200
    assert gitlab.cancelled == []
    assert slack.responses[-1]["response_url"] == "https://hooks.slack.com/actions/x"
    assert "Only <@U_REQ>" in slack.responses[-1]["text"]


def test_cancel_button_from_the_requester_cancels(tmp_path):
    from fastapi.testclient import TestClient

    from ondemand.app import create_app

    gitlab = ResultGitLab(index=[OLD])
    svc, slack, ts = _run(tmp_path, gitlab)
    client = TestClient(create_app(svc, signing_secret="s", background=run_now))
    _click(client, "s", {
        "type": "block_actions",
        "user": {"id": "U_REQ"},
        "channel": {"id": svc.channel},
        "message": {"ts": ts},
        "response_url": "https://hooks.slack.com/actions/x",
        "actions": [{"action_id": "cancel_request", "value": "QH-1001"}],
    })
    assert gitlab.cancelled == [101]
    assert slack.responses == []


def test_permalink_uses_a_get_request():
    from unittest.mock import patch

    from ondemand.slack_api import SlackClient

    client = SlackClient("xoxb-test")
    with patch.object(client, "_api", return_value={"permalink": "https://x"}) as api:
        assert client.permalink("C1", "1.2") == "https://x"
    assert api.call_args.kwargs == {"method_http": "GET"}


def test_click_is_acknowledged_before_the_work_finishes(tmp_path):
    import threading

    from fastapi.testclient import TestClient

    from ondemand.app import create_app

    gitlab = ResultGitLab(index=[OLD])
    svc, slack, ts = _run(tmp_path, gitlab)
    release = threading.Event()
    done = threading.Event()
    original = svc.cancel

    def slow_cancel(*args):
        release.wait(5)
        result = original(*args)
        done.set()
        return result

    svc.cancel = slow_cancel
    client = TestClient(create_app(svc, signing_secret="s"))
    response = _click(client, "s", {
        "type": "block_actions",
        "user": {"id": "U_REQ"},
        "channel": {"id": svc.channel},
        "message": {"ts": ts},
        "actions": [{"action_id": "cancel_request", "value": "QH-1001"}],
    })
    assert response.status_code == 200
    assert gitlab.cancelled == []
    release.set()
    assert done.wait(5)
    assert gitlab.cancelled == [101]


def test_gitlab_refusing_the_cancel_is_told_to_the_requester(tmp_path):
    gitlab = ResultGitLab(index=[OLD])
    svc, _, ts = _run(tmp_path, gitlab)

    def refuse(project, pipeline_id):
        raise GitLabError(403, "403 Forbidden")

    gitlab.cancel_pipeline = refuse
    message = svc.cancel("U_REQ", svc.channel, ts)
    assert "could not cancel" in message.lower()
    assert svc.store.get_public("QH-1001").status == "running"


def test_final_result_is_posted_even_if_the_parent_update_fails(tmp_path):
    new = entry("20261030T101500Z", "2026-10-30T10:15:00+00:00", passed=21, failed=0)
    gitlab = ResultGitLab(index=[OLD, new], scripted=["success"])
    svc, slack, ts = _run(tmp_path, gitlab)

    def broken_update(*args):
        raise RuntimeError("message_not_found")

    slack.update_message = broken_update
    svc.poll()
    assert "21 passed" in slack.replies[-1]["text"]
    assert svc.store.get_public("QH-1001").status == "passed"


def test_form_gets_a_signed_start_link_for_its_own_message(tmp_path):
    svc, _, slack = service(tmp_path)
    ts = svc.post_form(link_for=lambda t: f"http://127.0.0.1:8000/run?ts={t}&key={run_key_for('sec', t)}")
    update = slack.updates[-1]
    assert update["ts"] == ts
    button = update["blocks"][-1]["elements"][0]
    assert button["action_id"] == "run_tests"
    assert "url" not in button


def test_report_link_keeps_the_gitlab_file_page_on_self_hosted_gitlab():
    assert _artifacts_url("https://git.example.com/team/repo/-/jobs/5", "history/r/report/index.html") == \
        "https://git.example.com/team/repo/-/jobs/5/artifacts/file/history/r/report/index.html"
