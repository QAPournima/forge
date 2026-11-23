"""The Slack card shows the running test counts, refreshed at most once a minute."""
import json

from ondemand import service as service_mod
from ondemand.gitlab import GitLabError
from ondemand.progress import area_progress, clean_trace, run_counts

from test_canary_poc import selection
from test_live_page import NEW, TRACE, LiveGitLab, live_service
from test_results_and_cancel import OLD

FILES = ["tests/test_login_live.py", "tests/test_send_sms_live.py", "tests/test_send_whatsapp_live.py"]


def card(slack):
    return json.dumps(slack.updates[-1]["blocks"], ensure_ascii=False)


def running_service(tmp_path, monkeypatch, scripted=("running",)):
    clock = [1000.0]
    monkeypatch.setattr(service_mod.time, "monotonic", lambda: clock[0])
    gitlab = LiveGitLab(index=[OLD, NEW], job_status="running", scripted=list(scripted))
    svc, gitlab, slack = live_service(tmp_path, gitlab)
    svc.run_from_form("U1", svc.channel, svc.post_form(), selection())
    return svc, gitlab, slack, clock


def test_run_counts_add_up_every_area():
    log = clean_trace(TRACE)
    counts = run_counts(area_progress(FILES, log, finished=False), log)
    assert {k: counts[k] for k in ("total", "done", "passed", "failed", "skipped")} == \
        {"total": 3, "done": 2, "passed": 1, "failed": 1, "skipped": 0}
    assert counts["last"] == {"name": "Send", "status": "failed"}


def test_running_card_shows_the_test_counts(tmp_path, monkeypatch):
    svc, _, slack, _ = running_service(tmp_path, monkeypatch)
    svc.poll()
    text = card(slack)
    assert "2/3 done · 1 passed · 1 failed · 0 skipped" in text
    assert "Last: ❌ Send · updated " in text


def test_card_counts_refresh_at_most_every_20_seconds(tmp_path, monkeypatch):
    svc, gitlab, slack, clock = running_service(tmp_path, monkeypatch, scripted=("running",) * 3)
    svc.poll()
    updates = len(slack.updates)
    gitlab.trace += "2026-11-03T19:01:30.000000Z 01O tests/test_send_whatsapp_live.py::test_wa PASSED [100%]\n"
    clock[0] += 10
    svc.poll()
    assert len(slack.updates) == updates
    clock[0] += 10
    svc.poll()
    assert "3/3 done · 2 passed · 1 failed" in card(slack)
    assert "Last: ✅ Wa" in card(slack)


def test_an_unreadable_log_leaves_the_card_alone(tmp_path, monkeypatch):
    svc, gitlab, slack, _ = running_service(tmp_path, monkeypatch)

    def broken(project, pipeline_id):
        raise GitLabError(500, "boom")
    gitlab.get_pipeline_jobs = broken
    updates = len(slack.updates)
    svc.poll()
    assert len(slack.updates) == updates


def test_finished_card_has_no_counts(tmp_path, monkeypatch):
    svc, _, slack, clock = running_service(tmp_path, monkeypatch, scripted=("running", "success"))
    svc.poll()
    clock[0] += 61
    svc.poll()
    assert "has finished" in slack.replies[-1]["text"]
    assert " done · " not in card(slack)


def test_an_unreadable_first_log_does_not_show_zero_done(tmp_path, monkeypatch):
    svc, gitlab, slack, _ = running_service(tmp_path, monkeypatch)

    def broken(project, job_id):
        raise GitLabError(500, "boom")
    gitlab.get_job_trace = broken
    svc.poll()
    assert " done · " not in card(slack)


def test_progress_memory_is_cleared_when_the_job_ends(tmp_path, monkeypatch):
    svc, _, _, clock = running_service(tmp_path, monkeypatch, scripted=("running", "success"))
    svc.poll()
    assert svc._progress and svc._progress_at
    clock[0] += 61
    svc.poll()
    assert not svc._progress and not svc._progress_at


def test_each_platform_line_shows_only_its_own_progress():
    from types import SimpleNamespace
    from ondemand.slack_ui import build_summary
    request = SimpleNamespace(public_id="QH-1001", status="running", requester="U1")
    web = SimpleNamespace(id=1, platform="web", status="running", report_url=None, failure_reason=None,
                          pipeline_url=None, cancel_requested_at=None)
    desktop = SimpleNamespace(id=2, platform="desktop", status="running", report_url=None, failure_reason=None,
                              pipeline_url=None, cancel_requested_at=None)
    counts = {"done": 1, "total": 3, "passed": 1, "failed": 0, "skipped": 0,
              "last": {"name": "Login", "status": "passed"}, "updated": "1:42 pm"}
    blocks = build_summary(request, [web, desktop], progress={1: counts})
    lines = "\n".join(b["text"]["text"] for b in blocks if b["type"] == "section").splitlines()
    web_line = next(line for line in lines if line.startswith("*Web*"))
    desktop_line = next(line for line in lines if line.startswith("*Desktop*"))
    assert "1/3 done" in web_line and "done" not in desktop_line
    assert sum("Last: ✅ Login" in line for line in lines) == 1
