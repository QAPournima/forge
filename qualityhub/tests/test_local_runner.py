"""The local runner starts the canary on this machine and reads its own history folder."""

import json
import os
import sys
import time

from ondemand.runners import LocalRunner, RunnerError
from ondemand.service import Service
from ondemand.store import Store

from test_canary_poc import FakeGitLab, FakeSlack, fill_qa_pool, selection

# Stands in for `pytest tests/ -v`: writes one index.json entry the way the canary does.
FAKE_CANARY = """
import json, os, sys, time
time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
history = os.environ["CANARY_HISTORY_DIR"]
os.makedirs(os.path.join(history, "20261030T101500Z"), exist_ok=True)
failed = int(os.environ.get("FAKE_FAILED", "0"))
entry = {"run_id": "20261030T101500Z", "recorded_at": "2026-10-30T10:15:00+00:00",
         "total": 5, "passed": 5 - failed, "failed": failed, "skipped": 0,
         "duration_seconds": 300, "categories": {"sms": {"total": 5, "passed": 5 - failed,
         "failed": failed, "skipped": 0}}}
if os.environ.get("FAKE_NO_RESULTS") != "1":
    with open(os.path.join(history, "index.json"), "w") as f:
        json.dump([entry], f)
print("ran with", os.environ.get("QH_REQUEST_ID"), "CI=", os.environ.get("CI"))
sys.exit(1 if failed else 0)
"""


class Job:
    def __init__(self, job_id):
        self.id = job_id


class Request:
    public_id = "QH-1001"


def runner(tmp_path, monkeypatch, **env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("CI", "true")
    return LocalRunner(
        canary_dir=str(tmp_path),
        runs_dir=str(tmp_path / "runs"),
        base_url="http://127.0.0.1:8000",
        command=[sys.executable, "-c", FAKE_CANARY],
    )


def wait(local, run_id):
    deadline = time.time() + 10
    while not local.finished(run_id):
        assert time.time() < deadline
        time.sleep(0.05)


def test_run_reads_its_own_history_and_links_the_report(tmp_path, monkeypatch):
    local = runner(tmp_path, monkeypatch, FAKE_FAILED="1")
    run_id, url = local.start(Job(7), Request())
    assert run_id == 7
    assert url == "http://127.0.0.1:8000/status/7"
    wait(local, run_id)
    result = local.result(run_id)
    assert result.status == "failed"
    assert (result.passed, result.failed) == (4, 1)
    assert result.categories["sms"]["failed"] == 1
    assert result.report_url == "http://127.0.0.1:8000/report/7"
    assert result.job_url == "http://127.0.0.1:8000/runs/7/pytest.log"
    log = (tmp_path / "runs" / "7" / "pytest.log").read_text()
    # The canary must not post its own Slack report: CI is removed for local runs.
    assert "ran with QH-1001 CI= None" in log


def test_clean_run_passes(tmp_path, monkeypatch):
    local = runner(tmp_path, monkeypatch)
    run_id, _ = local.start(Job(8), Request())
    wait(local, run_id)
    assert local.result(run_id).status == "passed"


def test_shop_run_links_the_html_report_not_the_status_page(tmp_path):
    from types import SimpleNamespace
    from ondemand.slack_ui import format_result

    local = LocalRunner(canary_dir=str(tmp_path), runs_dir=str(tmp_path / "runs"),
                        base_url="http://127.0.0.1:8010")
    folder = tmp_path / "runs" / "5"
    folder.mkdir(parents=True)
    (folder / "exit_code").write_text("1")
    (folder / "pytest.log").write_text(
        "tests/test_amazon_shop_live.py::test_open_the_store_and_explore_the_home_page PASSED\n")
    (folder / "title.txt").write_text("QH-1005 · Storefront")
    (folder / "evidence.json").write_text(json.dumps([{
        "nodeid": "tests/test_amazon_shop_live.py::test_open_the_store_and_explore_the_home_page",
        "passed": True,
    }]))
    result = local.result(5)
    report = "http://127.0.0.1:8010/runs/5/report/index.html"
    assert result.report_url == report
    assert (folder / "report" / "index.html").is_file()
    text = format_result(SimpleNamespace(public_id="QH-1005", requester="U1"), result,
                         "http://127.0.0.1:8010/status/5")
    assert f"<{report}|Report>" in text
    assert "/status/" not in text


def test_no_results_is_failed_not_passed(tmp_path, monkeypatch):
    local = runner(tmp_path, monkeypatch, FAKE_NO_RESULTS="1")
    run_id, _ = local.start(Job(9), Request())
    wait(local, run_id)
    result = local.result(run_id)
    assert result.status == "failed"
    assert "no results" in result.reason.lower()


def test_cancel_stops_the_run(tmp_path, monkeypatch):
    local = runner(tmp_path, monkeypatch, FAKE_SLEEP="30")
    run_id, _ = local.start(Job(10), Request())
    local.cancel(run_id)
    wait(local, run_id)
    assert local.result(run_id).status == "cancelled"


def test_missing_canary_folder_fails_to_start(tmp_path, monkeypatch):
    local = LocalRunner(canary_dir=str(tmp_path / "nope"), runs_dir=str(tmp_path / "runs"),
                        base_url="http://127.0.0.1:8000", command=[sys.executable, "-c", "pass"])
    try:
        local.start(Job(11), Request())
    except RunnerError as exc:
        assert "nope" in str(exc)
    else:
        raise AssertionError("expected RunnerError")


def test_service_runs_a_request_through_the_local_runner(tmp_path, monkeypatch):
    local = runner(tmp_path, monkeypatch)
    slack = FakeSlack()
    gitlab = FakeGitLab()
    svc = Service(store=Store(tmp_path / "poc.sqlite"), gitlab=gitlab, slack=slack, runner=local)
    ts = svc.post_form()
    svc.run_from_form("U_REQ", svc.channel, ts, selection())
    assert gitlab.created == []
    job = svc.store.jobs(1001)[0]
    wait(local, job.pipeline_id)
    svc.poll()
    assert svc.store.get_public("QH-1001").status == "passed"
    final = slack.replies[-1]["text"]
    assert "5 passed" in final
    assert "/report/" in final and "|Report>" in final
    assert "/status/" not in final


def test_server_serves_run_files_but_nothing_outside(tmp_path):
    from fastapi.testclient import TestClient

    from ondemand.app import create_app

    runs = tmp_path / "runs"
    (runs / "7").mkdir(parents=True)
    (runs / "7" / "pytest.log").write_text("hello log")
    (tmp_path / "secret.txt").write_text("nope")
    svc = Service(store=Store(tmp_path / "poc.sqlite"), gitlab=FakeGitLab(), slack=FakeSlack())
    client = TestClient(create_app(svc, signing_secret="s", runs_dir=str(runs)))
    assert client.get("/runs/7/pytest.log").text == "hello log"
    assert client.get("/runs/../secret.txt").status_code == 404


def test_default_command_runs_only_storefront_live_scenarios(tmp_path):
    (tmp_path / "tests" / "overview").mkdir(parents=True)
    for name in ("test_send_sms_live.py", "test_runner.py", "overview/test_crud_live.py"):
        (tmp_path / "tests" / name).write_text("")
    local = LocalRunner(canary_dir=str(tmp_path), runs_dir=str(tmp_path / "runs"), base_url="http://x")
    command = local._canary_command()
    assert command[0] == str(tmp_path / ".venv" / "bin" / "python")
    assert command[3:] == ["tests/test_send_sms_live.py", "-v"]


def test_local_run_links_say_log_not_pipeline():
    from types import SimpleNamespace
    from ondemand.slack_ui import format_result
    log = "http://localhost:8010/runs/2/pytest.log"
    result = SimpleNamespace(status="passed", total=1, passed=1, failed=0, skipped=0, duration_seconds=60,
                             report_url=None, job_url=log, categories=None, reason=None)
    request = SimpleNamespace(public_id="QH-1002", requester="U1")
    text = format_result(request, result, log)
    assert "|View logs>" in text
    assert "|Pipeline>" not in text


def test_status_page_from_a_finished_run(tmp_path):
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from ondemand.app import create_app
    local = LocalRunner(canary_dir=str(tmp_path), runs_dir=str(tmp_path / "runs"), base_url="http://x")
    folder = tmp_path / "runs" / "5"
    folder.mkdir(parents=True)
    (folder / "pid").write_text("1")
    (folder / "tests.txt").write_text("tests/test_send_sms_live.py\ntests/test_send_whatsapp_live.py")
    (folder / "pytest.log").write_text(
        "tests/test_send_sms_live.py::test_send_sms PASSED [ 50%]\n"
        "tests/test_send_whatsapp_live.py::test_send_whatsapp FAILED [100%]\n"
        "FAILED tests/test_send_whatsapp_live.py::test_send_whatsapp - AssertionError: no Sent tick\n")
    (folder / "exit_code").write_text("1")
    (folder / "title.txt").write_text("QH-1005 · Full non-regression - Messaging · Staging")

    page = TestClient(create_app(SimpleNamespace(runner=local), signing_secret="s")).get("/status/5")
    assert page.status_code == 200
    assert "QH-1005" in page.text and "Send SMS" in page.text
    assert "AssertionError: no Sent tick" in page.text
    assert 'class="pill failed"' in page.text
    assert 'data-live="0"' in page.text


def test_a_new_run_does_not_keep_the_previous_failure(tmp_path):
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from ondemand.app import create_app
    local = LocalRunner(canary_dir=str(tmp_path), runs_dir=str(tmp_path / "runs"), base_url="http://x")
    folder = tmp_path / "runs" / "3"
    folder.mkdir(parents=True)
    (folder / "exit_code").write_text("1")
    os.utime(folder / "exit_code", (1_000, 1_000))
    (folder / "pid").write_text("9")
    (folder / "tests.txt").write_text("tests/test_amazon_shop_live.py")
    (folder / "pytest.log").write_text(
        "tests/test_amazon_shop_live.py::test_open_the_store_and_explore_the_home_page PASSED [ 50%]\n"
        "tests/test_amazon_shop_live.py::test_search_for_headphones PASSED [100%]\n")
    (folder / "title.txt").write_text("QH-1003 · Storefront")
    page = TestClient(create_app(SimpleNamespace(runner=local), signing_secret="s")).get("/status/3")
    assert 'class="pill running"' in page.text
    assert 'class="pill failed"' not in page.text
    assert page.text.count(">Passed<") >= 2


def test_unknown_status_page_is_404(tmp_path):
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from ondemand.app import create_app
    local = LocalRunner(canary_dir=str(tmp_path), runs_dir=str(tmp_path / "runs"), base_url="http://x")
    assert TestClient(create_app(SimpleNamespace(runner=local), signing_secret="s")).get("/status/9").status_code == 404


def test_queued_request_has_a_page_and_followers_get_the_final_mention(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from ondemand.app import create_app
    local = runner(tmp_path, monkeypatch)
    slack = FakeSlack()
    svc = Service(store=Store(tmp_path / "poc.sqlite"), gitlab=FakeGitLab(), slack=slack, runner=local)
    svc.run_from_form("U_REQ", svc.channel, svc.post_form(), selection())
    assert "|Live progress>" in slack.replies[0]["text"]
    fill_qa_pool(svc, running=1)
    svc.run_from_form("U_TWO", svc.channel, svc.post_form(), selection(), force=True)
    queued_job = svc.store.jobs(1004)[0]
    page = TestClient(create_app(svc, signing_secret="s")).get(f"/status/{queued_job.id}")
    assert page.status_code == 200
    assert "Queued · position 1 · waiting for QH-1001" in page.text

    svc.follow("QH-1001", "U_FAN")
    wait(local, svc.store.jobs(1001)[0].pipeline_id)
    svc.poll()
    final = next(r["text"] for r in slack.replies if "QH-1001 has finished" in r["text"])
    assert final.endswith("Also for: <@U_FAN>")
    assert "|Report>" in final and ":white_check_mark:" not in final
