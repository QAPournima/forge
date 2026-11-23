"""Restarts, Slack errors and odd canary output do not lose or misreport requests."""

import json

from ondemand.catalog import canary_suite
from ondemand.progress import area_progress
from ondemand.runners import _newest
from ondemand.store import Store

from test_keyword import watching
from test_canary_poc import service
from test_local_runner import runner


def test_watch_resumes_after_a_restart(tmp_path):
    svc, _, slack = watching(tmp_path)
    svc.store.set_watch_cursor(svc.channel, "100.000000")
    slack.inbox = [{"ts": "101.000001", "user": "U_ANA", "text": "qualityhub"}]
    restarted, _, _ = service(tmp_path, slack=slack)
    restarted.watch_channel()
    assert len(slack.posts) == 1


def test_failed_form_post_is_retried(tmp_path):
    svc, _, slack = watching(tmp_path)
    slack.inbox = [{"ts": "101.000001", "user": "U_ANA", "text": "qualityhub"}]
    post = slack.post_message
    slack.post_message = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("slack down"))
    svc.watch_channel()
    assert slack.posts == []
    slack.post_message = post
    svc.watch_channel()
    assert len(slack.posts) == 1


def test_claimed_job_that_never_started_goes_back_to_the_queue(tmp_path):
    store = Store(tmp_path / "poc.sqlite")
    suite = canary_suite()
    store.create("U_ANA", "C1", "1.0", "", suite)
    job = store.claim_next(suite.pool, 1)
    assert store.claim_next(suite.pool, 1) is None
    assert store.requeue_unstarted() == 1
    assert store.claim_next(suite.pool, 1).id == job.id


def test_newest_history_entry_compares_real_times(tmp_path):
    index = tmp_path / "index.json"
    index.write_text(json.dumps([
        {"run_id": "new", "recorded_at": "2026-11-02T18:51:37+00:00"},
        {"run_id": "old", "recorded_at": "2026-11-02T20:00:00+02:00"},
    ]))
    assert _newest(index)["run_id"] == "new"


def test_all_skipped_run_without_history_is_skipped(tmp_path, monkeypatch):
    local = runner(tmp_path, monkeypatch)
    folder = tmp_path / "runs" / "9"
    folder.mkdir(parents=True)
    (folder / "exit_code").write_text("0")
    (folder / "pytest.log").write_text("============= 4 skipped in 1.00s =============\n")
    result = local.result(9)
    assert result.status == "skipped"
    assert result.reason is None


def test_setup_error_reason_is_read():
    log = """tests/test_send_sms_live.py::test_send_sms ERROR [100%]

==================================== ERRORS ====================================
_______________________ ERROR at setup of test_send_sms ________________________
E       RuntimeError: login failed
=========================== short test summary info ============================
ERROR tests/test_send_sms_live.py::test_send_sms
"""
    rows = area_progress(["tests/test_send_sms_live.py"], log, finished=True)
    assert rows[0]["tests"][0]["reason"] == "RuntimeError: login failed"
