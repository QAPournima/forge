"""A run cancelled part-way still shows what it did, read from the job log (GitLab keeps no artifacts)."""

import json
import logging

from test_canary_poc import selection
from test_live_page import NEW, PUBLIC, TRACE, LiveGitLab, client, live_service
from test_results_and_cancel import OLD

REASON = "2026-11-03T19:02:00.000000Z 01O FAILED tests/test_send_sms_live.py::test_send - AssertionError: not sent\n"


class CancelledGitLab(LiveGitLab):
    def __init__(self, trace=TRACE + REASON):
        super().__init__(index=[OLD, NEW], job_status="running", scripted=["running", "canceled"])
        self.trace = trace
        self.archive_reads = 0

    def get_job_artifacts_archive(self, project, job_id):
        self.archive_reads += 1
        return super().get_job_artifacts_archive(project, job_id)


def cancelled_run(tmp_path, gitlab=None):
    gitlab = gitlab or CancelledGitLab()
    svc, _, slack = live_service(tmp_path, gitlab)
    svc.run_from_form("U_REQ", svc.channel, svc.post_form(), selection())
    svc.poll()  # still running
    gitlab.job_status = "canceled"
    svc.poll()
    return svc, gitlab, slack


def test_cancelled_result_counts_come_from_the_log(tmp_path):
    svc, gitlab, _ = cancelled_run(tmp_path)
    result = svc.runner.result(101)
    assert (result.status, result.total, result.passed, result.failed, result.skipped) == ("cancelled", 3, 1, 1, 0)
    assert result.categories["SMS"] == {"total": 1, "passed": 0, "failed": 1, "skipped": 0}
    assert result.reason.startswith("Cancelled after 2 of 3 tests.")
    assert result.failures == [{"name": "Send", "reason": "AssertionError: not sent"}]


def test_cancelled_reply_shows_counts_failures_and_the_results_page(tmp_path):
    svc, gitlab, slack = cancelled_run(tmp_path)
    text = slack.replies[-1]["text"]
    assert "*1 passed · 1 failed · 0 skipped* (of 3)" in text
    assert "\nSMS " in text and "WhatsApp " in text
    assert "Cancelled after 2 of 3 tests." in text
    assert "❌ Send: AssertionError: not sent" in text
    assert f"<{PUBLIC}/r/QH-1001|View results>" in text
    assert "example.io" not in text and "View detailed report" not in text


def test_cancelled_card_keeps_the_counts(tmp_path):
    svc, gitlab, slack = cancelled_run(tmp_path)
    card = json.dumps(slack.updates[-1]["blocks"], ensure_ascii=False)
    assert "Cancelled · 2/3 done · 1 passed · 1 failed · 0 skipped" in card
    assert f"{PUBLIC}/r/QH-1001" in card


def test_cancelled_with_an_unreadable_log_keeps_the_plain_message(tmp_path):
    svc, gitlab, slack = cancelled_run(tmp_path, CancelledGitLab(trace=""))
    text = slack.replies[-1]["text"]
    assert "The canary job was cancelled." in text and "(of " not in text


def test_cancelled_page_shows_the_log_results_without_copying_a_report(tmp_path, caplog):
    svc, gitlab, _ = cancelled_run(tmp_path)
    with caplog.at_level(logging.INFO):
        page = client(svc).get("/r/QH-1001")
    assert page.status_code == 200 and 'class="test failed"' in page.text and "Cancelled" in page.text
    assert gitlab.archive_reads == 0
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
