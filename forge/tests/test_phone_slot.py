import json
from datetime import datetime, timedelta, timezone

import pytest

from ondemand.catalog import canary_suite
from ondemand.gitlab import GitLabError
from ondemand.mobile_gate import JobPlan
from ondemand.phone import FakePhone, Phone
from ondemand.phone_session import InstallError, PhoneRunner, PhoneSession
from ondemand.results import CanaryResult
from ondemand.store import Store, parent_status
from test_canary_poc import selection, service
from test_results_and_cancel import OLD, ResultGitLab, entry


def suite():
    return canary_suite()


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "qh.sqlite")


def test_parent_is_partially_passed_when_one_job_failed_and_one_passed():
    assert parent_status(["passed", "failed"]) == "partially_passed"
    assert parent_status(["passed", "passed"]) == "passed"
    assert parent_status(["failed"]) == "failed"
    assert parent_status(["queued", "passed"]) is None


def test_a_second_mobile_job_stays_queued_while_web_can_run(tmp_path, store):
    jobs = (
        JobPlan("web", "web", "queued"),
        JobPlan("ios", "phone", "queued"),
    )
    first = store.create("U1", "C1", "1.1", "http://slack", suite(), jobs=jobs)
    second = store.create("U1", "C1", "1.2", "http://slack", suite(),
                          jobs=(JobPlan("android", "phone", "queued"),))
    phone = store.claim_next("phone", 1)
    assert phone.request_id == first.id
    assert store.claim_next("phone", 1) is None
    web = store.claim_next("web", 1)
    assert web is not None and web.platform == "web"
    waiting = [j for j in store.jobs(second.id) if j.platform == "android"][0]
    assert waiting.status == "queued"


def web_and_phone(tmp_path, gitlab):
    svc, gitlab, slack = service(tmp_path, gitlab)
    svc.phone = FakePhone(Phone("ios", "iPhone"))
    ts = svc.post_form()
    result = svc.run_from_form("U_REQ", svc.channel, ts, selection(platforms=["web", "ios"]))
    assert result.error is None
    request = svc.store.get_public("QH-1001")
    jobs = {job.platform: job for job in svc.store.jobs(request.id)}
    return svc, gitlab, slack, ts, request, jobs


class RecordingRunner:
    def __init__(self, done=False):
        self.calls = []
        self.done = done

    def finished(self, run_id):
        self.calls.append(("finished", run_id))
        return self.done

    def result(self, run_id, tests=()):
        self.calls.append(("result", run_id))
        raise AssertionError(run_id)

    def live_counts(self, run_id, tests=()):
        self.calls.append(("live_counts", run_id))
        return None

    def hard_cancel(self, run_id):
        self.calls.append(("hard_cancel", run_id))


def test_cancel_stops_a_running_web_job_and_drops_the_queued_phone_job(tmp_path):
    gitlab = ResultGitLab(index=[OLD], job_status="canceled")
    svc, gitlab, _, ts, request, jobs = web_and_phone(tmp_path, gitlab)
    assert jobs["web"].status == "running"
    assert jobs["ios"].pool == "phone" and jobs["ios"].status == "queued"

    assert svc.cancel("U_REQ", svc.channel, ts) is None

    jobs = {job.platform: job for job in svc.store.jobs(request.id)}
    assert jobs["web"].status == "running" and jobs["web"].cancel_requested_at
    assert jobs["ios"].status == "cancelled"
    assert gitlab.cancelled == [jobs["web"].pipeline_id]
    assert svc.store.get(request.id).status == "running"

    svc.poll()
    jobs = {job.platform: job for job in svc.store.jobs(request.id)}
    assert jobs["web"].status == "cancelled"
    assert jobs["ios"].status == "cancelled"
    assert svc.store.get(request.id).status == "cancelled"


def test_web_completion_while_phone_is_queued_does_not_say_the_request_finished(tmp_path):
    new = entry("20261030T101500Z", "2026-10-30T10:15:00+00:00", passed=21, failed=0)
    gitlab = ResultGitLab(index=[OLD, new], scripted=["success"])
    svc, _, slack, _, request, _ = web_and_phone(tmp_path, gitlab)

    svc.poll()

    text = slack.replies[-1]["text"]
    assert "still open" in text.lower()
    assert "has finished" not in text.lower()
    assert "execution" not in text.lower()
    request = svc.store.get(request.id)
    assert request.status == "running"
    jobs = {job.platform: job for job in svc.store.jobs(request.id)}
    assert jobs["web"].status == "passed"
    assert jobs["ios"].status == "queued"


def test_gitlab_failure_while_a_phone_job_is_queued_leaves_the_request_open(tmp_path):
    svc, _, slack, _, request, jobs = web_and_phone(tmp_path, ResultGitLab(index=[OLD]))
    svc._gitlab_failed(jobs["web"], GitLabError(400, "gitlab rejected the pipeline"))

    request = svc.store.get(request.id)
    assert request.status == "running"
    text = slack.replies[-1]["text"]
    assert "still open" in text.lower()
    assert f"{request.public_id} failed" not in text
    jobs = {job.platform: job for job in svc.store.jobs(request.id)}
    assert jobs["web"].status == "failed"
    assert jobs["ios"].status == "queued"


def test_poll_does_not_call_the_web_runner_for_a_phone_job_without_a_phone_runner(tmp_path):
    svc, _, _, _, _, jobs = web_and_phone(tmp_path, ResultGitLab(index=[OLD]))
    phone = svc.store.claim_next("phone", 1)
    assert phone.id == jobs["ios"].id
    svc.store.attach_pipeline(phone.id, 501, "http://phone/501")
    assert svc.phone_runner is None
    seen = []
    svc.runner.finished = lambda run_id: seen.append(("finished", run_id)) or False
    svc.runner.result = lambda run_id, tests=(): seen.append(("result", run_id))
    svc.runner.live_counts = lambda run_id, tests=(): seen.append(("live_counts", run_id))
    svc.runner.hard_cancel = lambda run_id: seen.append(("hard_cancel", run_id))

    svc.poll()

    assert ("finished", jobs["web"].pipeline_id) in seen
    assert all(run_id != 501 for _, run_id in seen)
    assert svc.store.job(phone.id).status == "running"


def test_poll_progress_and_hard_cancel_use_the_phone_runner(tmp_path):
    svc, _, _, _, _, jobs = web_and_phone(tmp_path, ResultGitLab(index=[OLD]))
    phone = svc.store.claim_next("phone", 1)
    svc.store.attach_pipeline(phone.id, 501, "http://phone/501")
    old = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
    svc.store.conn.execute("UPDATE jobs SET cancel_requested_at = ? WHERE id = ?", (old, phone.id))
    svc.store.conn.commit()
    phone_runner = RecordingRunner()
    web_runner = RecordingRunner()
    svc.phone_runner = phone_runner
    svc.runner.finished = web_runner.finished
    svc.runner.result = web_runner.result
    svc.runner.live_counts = web_runner.live_counts
    svc.runner.hard_cancel = web_runner.hard_cancel

    svc.poll()

    assert ("finished", 501) in phone_runner.calls
    assert ("live_counts", 501) in phone_runner.calls
    assert ("hard_cancel", 501) in phone_runner.calls
    assert all(run_id != 501 for _, run_id in web_runner.calls)
    assert ("finished", jobs["web"].pipeline_id) in web_runner.calls
    assert svc.store.job(phone.id).status == "running"


def test_one_running_cancel_refused_and_one_accepted_reports_the_refusal(tmp_path):
    gitlab = ResultGitLab(index=[OLD])
    svc, gitlab, slack, ts, request, jobs = web_and_phone(tmp_path, gitlab)
    phone = svc.store.claim_next("phone", 1)
    svc.store.attach_pipeline(phone.id, 501, "http://phone/501")

    class Refusing:
        def cancel(self, run_id):
            raise GitLabError(403, "403 Forbidden")

    svc.phone_runner = Refusing()
    replies = len(slack.replies)
    message = svc.cancel("U_REQ", svc.channel, ts)

    assert message is not None
    assert "could not cancel" in message.lower()
    assert "ios job" in message.lower()
    assert "403" in message
    assert len(slack.replies) == replies
    assert "stopping" not in message.lower()
    jobs = {job.platform: job for job in svc.store.jobs(request.id)}
    assert jobs["web"].status == "running" and jobs["web"].cancel_requested_at
    assert jobs["ios"].status == "running" and not jobs["ios"].cancel_requested_at
    assert gitlab.cancelled == [jobs["web"].pipeline_id]


def test_cancelling_a_queued_phone_after_web_passed_is_not_cancelled_before_it_started(tmp_path):
    new = entry("20261030T101500Z", "2026-10-30T10:15:00+00:00", passed=21, failed=0)
    gitlab = ResultGitLab(index=[OLD, new], scripted=["success"])
    svc, _, slack, ts, request, _ = web_and_phone(tmp_path, gitlab)
    svc.poll()

    assert svc.cancel("U_REQ", svc.channel, ts) is None
    text = slack.replies[-1]["text"]
    assert "cancelled before it started" not in text.lower()
    assert "dropped the queued ios job" in text.lower()
    assert "Partially Passed" in text
    assert svc.store.get(request.id).status == "partially_passed"
    jobs = {job.platform: job for job in svc.store.jobs(request.id)}
    assert jobs["web"].status == "passed"
    assert jobs["ios"].status == "cancelled"


class PassedPhone:
    def finished(self, run_id):
        return True

    def result(self, run_id, tests=()):
        return CanaryResult("passed", total=1, passed=1)

    def live_counts(self, run_id, tests=()):
        return None


def test_closing_reply_for_a_passed_job_and_a_failed_job_badges_partially_passed(tmp_path):
    svc, _, slack, _, request, jobs = web_and_phone(tmp_path, ResultGitLab(index=[OLD]))
    assert svc.store.complete(jobs["web"].id, "failed", reason="web failed")
    phone = svc.store.claim_next("phone", 1)
    svc.store.attach_pipeline(phone.id, 501, "http://phone/501")
    svc.phone_runner = PassedPhone()

    svc.poll()

    text = slack.replies[-1]["text"]
    assert "has finished: :large_orange_circle: Partially Passed" in text
    assert ":large_green_circle: Passed" not in text
    assert "*Platform:* iOS" in text
    assert svc.store.get(request.id).status == "partially_passed"
    jobs = {job.platform: job for job in svc.store.jobs(request.id)}
    assert jobs["web"].status == "failed"
    assert jobs["ios"].status == "passed"


def test_transient_failure_requeues_one_job_and_leaves_the_running_parent(tmp_path):
    svc, _, slack, _, request, jobs = web_and_phone(tmp_path, ResultGitLab(index=[OLD]))
    assert svc.store.get(request.id).status == "running"
    phone = svc.store.claim_next("phone", 1)
    replies = len(slack.replies)

    svc._gitlab_failed(phone, GitLabError(503, "unavailable"))

    assert len(slack.replies) == replies
    phone = svc.store.job(phone.id)
    assert phone.status == "queued" and phone.retry_count == 1
    assert svc.store.job(jobs["web"].id).status == "running"
    assert svc.store.get(request.id).status == "running"


class Boom:
    def install(self, platform: str) -> None:
        raise InstallError("install failed")


def test_a_failed_install_raises_and_names_no_passed_scenario():
    session = PhoneSession(FakePhone(Phone("ios", "iPhone")), Boom())
    with pytest.raises(InstallError, match="install failed"):
        session.prepare("ios")


def test_prepare_refuses_a_different_platform_before_install():
    called = []

    class Record:
        def install(self, platform: str) -> None:
            called.append(platform)

    session = PhoneSession(FakePhone(Phone("ios", "iPhone")), Record())
    with pytest.raises(InstallError, match="android"):
        session.prepare("android")
    assert called == []


def test_a_failed_install_fails_the_job_and_passes_no_scenario(tmp_path):
    svc, _, _, _, _, jobs = web_and_phone(tmp_path, ResultGitLab(index=[OLD]))
    svc.phone = FakePhone(Phone("ios", "iPhone"))
    svc.phone_runner = PhoneRunner(PhoneSession(svc.phone, Boom()))
    svc.dispatch()

    phone = svc.store.job(jobs["ios"].id)
    assert phone.status == "failed"
    assert phone.failure_reason == "install failed"
    result = json.loads(phone.result_json)
    assert result == {"passed": 0, "scenarios": []}
    assert all(scenario.get("status") != "passed" for scenario in result["scenarios"])
