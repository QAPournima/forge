"""One public page per request (/r/<id>), the saved report, and Slack links that are always full URLs."""

import io
import json
import re
import zipfile
from types import SimpleNamespace

from fastapi.testclient import TestClient

from ondemand.app import create_app, run_key_for
from ondemand.catalog import REVIEW_CHANNEL_ID
from ondemand.progress import clean_trace
from ondemand.runners import GitLabRunner
from ondemand.service import Service
from ondemand.slack_ui import build_summary, format_result
from ondemand.store import Store

from test_canary_poc import FakeSlack, fill_qa_pool, selection
from test_results_and_cancel import OLD, ResultGitLab, _run, entry

PUBLIC = "https://qh.example.com"
NEW = entry("20261030T101500Z", "2026-10-30T10:15:00+00:00", passed=21, failed=0)
TRACE = (
    "2026-11-03T19:00:39.000000Z 00O+section_start:1:step_script\r\x1b[0K\x1b[0;m\n"
    "2026-11-03T19:00:40.335380Z 01O tests/test_login_live.py::test_login PASSED [ 33%]\n"
    "2026-11-03T19:00:50.000000Z 01O tests/test_send_sms_live.py::test_send FAILED [ 66%]\n"
    "2026-11-03T19:01:00.000000Z 01O tests/test_send_whatsapp_live.py::test_wa \n"
)


def archive(report_files=None, run_id="20261030T101500Z", extra=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("history/index.json", json.dumps([OLD, NEW]))
        for name, data in (report_files or {"index.html": "<html>report</html>", "img/a.png": "png"}).items():
            zf.writestr(f"history/{run_id}/report/{name}", data)
        for name in extra or []:
            zf.writestr(name, "x")
    return buffer.getvalue()


class LiveGitLab(ResultGitLab):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.trace = TRACE
        self.archive = archive()

    def get_job_trace(self, project, job_id):
        return self.trace

    def get_job_artifacts_archive(self, project, job_id):
        return self.archive


def live_service(tmp_path, gitlab=None):
    gitlab = gitlab or LiveGitLab(index=[OLD, NEW], job_status="running", scripted=["success"])
    slack = FakeSlack()
    svc = Service(store=Store(tmp_path / "poc.sqlite"), gitlab=gitlab, slack=slack,
                  public_url=PUBLIC, reports_dir=str(tmp_path / "reports"))
    tests = tmp_path / "tests"
    tests.mkdir()
    for name in ("test_login_live", "test_send_sms_live", "test_send_whatsapp_live", "test_unit"):
        (tests / f"{name}.py").write_text("")
    svc.runner.tests_dir = tests
    return svc, gitlab, slack


def client(svc):
    return TestClient(create_app(svc, signing_secret="s", run_secret="rs", requester_id="U9"),
                      follow_redirects=False)


def urls_in(slack):
    found = []
    for message in slack.posts + slack.updates:
        found += [e["url"] for b in message["blocks"] if b["type"] == "actions" for e in b["elements"] if "url" in e]
        found += re.findall(r"<([^|>]+)\|", json.dumps(message["blocks"]))
    for reply in slack.replies:
        found += re.findall(r"<([^|>@!]+)\|", reply["text"])
    return found


def links_for(svc):
    def build(ts, request):
        base = svc.public_url
        return {"progress": f"{base}/r/{request.public_id}",
                "notify": f"{base}/follow?ts={ts}&id={request.public_id}&key=k",
                "run_anyway": f"{base}/run?ts={ts}&key=k&force=1"}
    return build


# --- trace cleaning ---

def test_clean_trace_strips_gitlab_prefixes_and_ansi():
    raw = ("2026-11-03T19:00:40.335380Z 01O tests/x_live.py::test_y PASSED [ 50%]\n"
           "2026-11-03T19:00:41.000000Z 01E+\x1b[31mtests/x_live.py::test_z FAILED\x1b[0m\n"
           "tests/plain.py::test_p PASSED\n")
    assert clean_trace(raw).splitlines() == [
        "tests/x_live.py::test_y PASSED [ 50%]", "tests/x_live.py::test_z FAILED", "tests/plain.py::test_p PASSED"]


# --- status page from the GitLab job log ---

def test_gitlab_status_page_shows_rows_from_the_trace_without_gitlab_links(tmp_path):
    svc, gitlab, _ = live_service(tmp_path, LiveGitLab(index=[OLD], job_status="running"))
    page = svc.runner.status_page(101, "QH-1001 · Full non-regression")
    states = re.findall(r'<li class="test (\w+)">', page)
    assert states == ["passed", "failed", "running"]
    assert "ci.example.com" not in page
    assert "test_unit" not in page and "Unit" not in page


def test_gitlab_status_page_falls_back_to_files_in_the_log(tmp_path):
    svc, _, _ = live_service(tmp_path, LiveGitLab(index=[OLD], job_status="running"))
    svc.runner.tests_dir = tmp_path / "missing"
    page = svc.runner.status_page(101, "t")
    assert re.findall(r'<li class="test (\w+)">', page) == ["passed", "failed", "running"]


# --- save_report ---

def test_save_report_extracts_only_the_report_files_and_never_escapes(tmp_path):
    svc, gitlab, _ = live_service(tmp_path)
    gitlab.archive = archive({"index.html": "<html>r</html>", "img/a.png": "png", "../evil.txt": "x",
                              "/abs.txt": "x"}, extra=["history/20261030T101500Z/pytest.log", "other.txt"])
    target = tmp_path / "out" / "QH-1001"
    assert svc.runner.save_report(101, target) is True
    saved = sorted(str(p.relative_to(target)) for p in target.rglob("*") if p.is_file())
    assert saved == ["img/a.png", "index.html"]
    assert not (tmp_path / "out" / "evil.txt").exists() and not (tmp_path / "evil.txt").exists()


def test_save_report_without_a_report_returns_false(tmp_path):
    svc, gitlab, _ = live_service(tmp_path)
    gitlab.archive = archive({"report.html": "<html></html>"})
    assert svc.runner.save_report(101, tmp_path / "out") is False


# --- the /r page ---

def test_unknown_request_is_a_404_notice(tmp_path):
    svc, _, _ = live_service(tmp_path)
    assert client(svc).get("/r/QH-9999").status_code == 404


def test_page_is_queued_then_live_then_redirects_to_the_saved_report(tmp_path):
    gitlab = LiveGitLab(index=[OLD, NEW], job_status="running", scripted=["success"])
    svc, _, _ = live_service(tmp_path, gitlab)
    svc.run_from_form("U_REQ", svc.channel, svc.post_form(), selection())
    fill_qa_pool(svc, running=1)
    ts2 = svc.post_form()
    svc.run_from_form("U_TWO", svc.channel, ts2, selection(), force=True)
    web = client(svc)

    queued = web.get("/r/QH-1004")
    assert queued.status_code == 200 and "Queued" in queued.text and "ci.example.com" not in queued.text
    running = web.get("/r/QH-1001")
    assert running.status_code == 200 and 'class="test failed"' in running.text and "ci.example.com" not in running.text

    gitlab.job_status = "success"
    svc.poll()
    done = web.get("/r/QH-1001")
    assert done.status_code == 302 and done.headers["location"] == "/reports/QH-1001/index.html"
    served = web.get("/reports/QH-1001/index.html")
    assert served.status_code == 200 and "report" in served.text
    assert web.get("/reports/QH-1001/img/a.png").status_code == 200


def test_finished_without_a_saved_report_shows_the_final_progress(tmp_path):
    gitlab = LiveGitLab(index=[OLD, NEW], scripted=["success"])
    gitlab.archive = archive({"report.html": "x"})
    svc, _, _ = live_service(tmp_path, gitlab)
    svc.run_from_form("U_REQ", svc.channel, svc.post_form(), selection())
    svc.poll()
    page = client(svc).get("/r/QH-1001")
    assert page.status_code == 200 and 'class="test passed"' in page.text


def test_failed_report_save_does_not_block_the_final_message(tmp_path):
    gitlab = LiveGitLab(index=[OLD, NEW], scripted=["success"])
    gitlab.archive = b"not a zip"
    svc, _, slack = live_service(tmp_path, gitlab)
    svc.run_from_form("U_REQ", svc.channel, svc.post_form(), selection())
    svc.poll()
    assert "has finished" in slack.replies[-1]["text"]


# --- Slack links go to GitLab ---

PIPELINE = "https://ci.example.com/example/group/checks/-/pipelines/101"


def test_summary_and_result_link_gitlab_not_the_local_page():
    request = SimpleNamespace(public_id="QH-1002", status="running", requester="U1")
    job = SimpleNamespace(platform="web", status="running", report_url=None,
                          failure_reason=None, pipeline_url=PIPELINE)
    assert f"<{PIPELINE}|Pipeline>" in str(build_summary(request, [job]))
    request.status = job.status = "passed"
    job.report_url = "https://ci.example.com/r"
    text = str(build_summary(request, [job]))
    assert "<https://ci.example.com/r|Report>" in text and "/r/QH-1002" not in text
    result = SimpleNamespace(status="passed", total=1, passed=1, failed=0, skipped=0, duration_seconds=60,
                             report_url="https://ci.example.com/r", job_url="https://ci.example.com/j",
                             categories=None, reason=None)
    final = format_result(request, result, PIPELINE)
    assert "<https://ci.example.com/r|View detailed report>" in final and "/r/QH-1002" not in final


def test_started_reply_links_the_live_page(tmp_path):
    svc, _, slack = live_service(tmp_path)
    svc.run_from_form("U1", svc.channel, svc.post_form(), selection())
    started = [r["text"] for r in slack.replies if "Execution started" in r["text"]][-1]
    assert f"<{PUBLIC}/r/QH-1001|Live progress>" in started


def test_duplicate_card_links_the_live_page_then_the_report(tmp_path):
    svc, _, slack = live_service(tmp_path)
    web = client(svc)
    ts1 = svc.post_form()
    web.post("/run", data={"ts": ts1, "key": run_key_for("rs", ts1), "platforms": "web"})
    ts2 = svc.post_form()
    web.get(f"/run?ts={ts2}&key={run_key_for('rs', ts2)}")
    assert buttons(slack.updates[-1])["Live progress"] == f"{PUBLIC}/r/QH-1001"
    svc.poll()
    ts3 = svc.post_form()
    web.get(f"/run?ts={ts3}&key={run_key_for('rs', ts3)}")
    assert buttons(slack.updates[-1])["Report"].startswith("https://ci.example.com/")


def buttons(message):
    return {e["text"]["text"]: e["url"] for b in message["blocks"] if b["type"] == "actions"
            for e in b["elements"] if "url" in e}


def test_every_slack_link_is_a_full_url_with_the_gitlab_runner(tmp_path):
    svc, gitlab, slack = live_service(tmp_path)
    app = create_app(svc, signing_secret="s", run_secret="rs", requester_id="U9")
    web = TestClient(app, follow_redirects=False)
    ts1 = svc.post_form()
    web.post("/run", data={"ts": ts1, "key": run_key_for("rs", ts1), "platforms": "web"})  # new request
    ts2 = svc.post_form()
    web.get(f"/run?ts={ts2}&key={run_key_for('rs', ts2)}")  # duplicate: its form becomes a card
    ts3 = svc.post_form()
    web.get(f"/follow?ts={ts3}&id=QH-1001&key={run_key_for('rs', f'{ts3}:QH-1001')}")  # follow card
    svc.poll()  # final result
    found = urls_in(slack)
    assert len(found) >= 8
    assert all(url.startswith("http") for url in found), found
    assert any(url.startswith("https://ci.example.com/") for url in found), found
    assert any(url.endswith("/pipelines/101") for url in found), found


def test_following_card_button_is_a_full_url(tmp_path):
    svc, _, slack = live_service(tmp_path)
    svc.run_from_form("U1", REVIEW_CHANNEL_ID, svc.post_form(), selection())
    ts = svc.post_form()
    web = client(svc)
    web.get(f"/follow?ts={ts}&id=QH-1001&key={run_key_for('rs', f'{ts}:QH-1001')}")
    card = slack.updates[-1]
    button = [e for b in card["blocks"] if b["type"] == "actions" for e in b["elements"]][0]
    assert button["url"] == f"{PUBLIC}/r/QH-1001"


# --- duplicate closes the form ---

def test_duplicate_replaces_the_form_with_a_card_and_sends_no_thread_reply(tmp_path):
    svc, _, slack = live_service(tmp_path)
    svc.run_from_form("U1", svc.channel, svc.post_form(), selection())
    replies = len(slack.replies)
    ts = svc.post_form()
    result = svc.run_from_form("U2", svc.channel, ts, selection(), links=links_for(svc))
    assert result.duplicate
    assert len(slack.replies) == replies
    card = slack.updates[-1]
    assert card["ts"] == ts
    text = json.dumps(card["blocks"])
    assert "<@U2>" in text and "already running as *QH-1001*" in text and "requested by <@U1>" in text
    buttons = {e["text"]["text"]: e for b in card["blocks"] if b["type"] == "actions" for e in b["elements"]}
    assert list(buttons) == ["Live progress", "Notify me when it ends", "Run anyway"]
    assert buttons["Live progress"]["url"].startswith("http")
    assert buttons["Notify me when it ends"]["url"].startswith("http")
    assert buttons["Run anyway"]["action_id"] == "run_anyway"
    assert "url" not in buttons["Run anyway"]


def test_duplicate_card_without_links_has_no_buttons(tmp_path):
    svc, _, slack = live_service(tmp_path)
    svc.run_from_form("U1", svc.channel, svc.post_form(), selection())
    svc.run_from_form("U2", svc.channel, svc.post_form(), selection())
    assert not [b for b in slack.updates[-1]["blocks"] if b["type"] == "actions"]


def test_duplicate_falls_back_to_a_thread_reply_when_the_card_cannot_be_sent(tmp_path):
    svc, _, slack = live_service(tmp_path)
    svc.run_from_form("U1", svc.channel, svc.post_form(), selection())

    def broken(*args):
        raise RuntimeError("chat.update failed")
    slack.update_message = broken
    svc.run_from_form("U2", svc.channel, svc.post_form(), selection(), links=links_for(svc))
    assert "already running as *QH-1001*" in slack.replies[-1]["text"]


def test_run_anyway_after_a_duplicate_turns_the_card_into_the_status_card(tmp_path):
    svc, _, slack = live_service(tmp_path)
    svc.run_from_form("U1", svc.channel, svc.post_form(), selection())
    ts = svc.post_form()
    assert svc.run_from_form("U2", svc.channel, ts, selection(), links=links_for(svc)).duplicate
    result = svc.run_from_form("U2", svc.channel, ts, selection(), force=True)
    assert result.public_id == "QH-1002"
    final = slack.updates[-1]
    assert final["ts"] == ts and "QH-1002" in json.dumps(final["blocks"])


# --- cancel isolation ---

def _status(svc, public_id):
    return svc.store.get_public(public_id).status


def test_cancel_touches_only_its_own_request(tmp_path):
    gitlab = ResultGitLab(index=[OLD])
    svc, slack, ts1 = _run(tmp_path, gitlab)
    fill_qa_pool(svc, running=1)
    ts4, ts5 = svc.post_form(), svc.post_form()
    svc.run_from_form("U_TWO", svc.channel, ts4, selection(), force=True)
    svc.run_from_form("U_THREE", svc.channel, ts5, selection(), force=True)
    assert [_status(svc, f"QH-100{i}") for i in (1, 2, 3, 4, 5)] == [
        "running", "running", "running", "queued", "queued"]
    assert svc.cancel("U_TWO", svc.channel, ts4) is None
    assert _status(svc, "QH-1004") == "cancelled"
    assert gitlab.cancelled == []
    assert svc.cancel("U_THREE", svc.channel, ts1) is not None
    assert gitlab.cancelled == []
    assert svc.cancel("U_REQ", svc.channel, ts1) is None
    assert gitlab.cancelled == [101]
    assert _status(svc, "QH-1005") == "queued"
    gitlab.scripted = ["canceled"]
    gitlab.job_status = "canceled"
    svc.poll()
    assert _status(svc, "QH-1004") == "cancelled"
    assert _status(svc, "QH-1005") == "running"
    assert len(gitlab.created) == 4 and gitlab.created[-1]["variables"]["QH_REQUEST_ID"] == "QH-1005"
    assert "already cancelled" in svc.cancel("U_REQ", svc.channel, ts1)
    assert gitlab.cancelled == [101]
    assert _status(svc, "QH-1005") == "running"


def test_open_pages_share_one_log_fetch(tmp_path, monkeypatch):
    svc, gitlab, _ = live_service(tmp_path, LiveGitLab(index=[OLD], job_status="running"))
    fetches = []
    monkeypatch.setattr(gitlab, "get_job_trace", lambda project, job_id: fetches.append(job_id) or TRACE)
    svc.runner.status_page(101, "t")
    svc.runner.status_page(101, "t")
    assert len(fetches) == 1


# --- review fixes ---

def test_open_page_follows_the_redirect_to_the_report():
    from ondemand.progress import render_status_page
    assert "r.redirected" in render_status_page("t", "running", [], "x", [], refresh=True)


def test_page_keeps_refreshing_until_the_request_is_finished_in_the_store(tmp_path):
    svc, gitlab, _ = live_service(tmp_path)
    svc.run_from_form("U_REQ", svc.channel, svc.post_form(), selection())
    gitlab.job_status = "success"  # GitLab is done, poll has not saved the report yet
    assert 'data-live="1"' in client(svc).get("/r/QH-1001").text


def test_finished_local_run_redirects_to_its_report(tmp_path):
    gitlab = LiveGitLab(index=[OLD, NEW], job_status="running", scripted=["success"])
    gitlab.archive = archive({"report.html": "x"})
    svc, _, _ = live_service(tmp_path, gitlab)
    svc.run_from_form("U_REQ", svc.channel, svc.post_form(), selection())
    gitlab.job_status = "success"
    svc.poll()
    svc.runner = SimpleNamespace(report_path=lambda run_id, details: f"{run_id}/history/r/report/index.html",
                                 status_page=lambda *a: None)
    page = client(svc).get("/r/QH-1001")
    assert page.status_code == 302 and page.headers["location"] == "/runs/101/history/r/report/index.html"


def test_duplicate_from_the_slack_button_gets_a_card_with_buttons(tmp_path):
    import hashlib, hmac, time
    from urllib.parse import urlencode
    svc, _, slack = live_service(tmp_path)
    svc.run_from_form("U1", svc.channel, svc.post_form(), selection())
    ts = svc.post_form()
    payload = {"user": {"id": "U2"}, "channel": {"id": svc.channel}, "message": {"ts": ts},
               "actions": [{"action_id": "run_tests"}],
               "state": {"values": {
                   "team": {"team": {"selected_option": {"value": "messaging"}}},
                   "application": {"application": {"selected_option": {"value": "storefront"}}},
                   "platforms": {"platforms": {"selected_options": [{"value": "web"}]}},
                   "environment": {"environment": {"selected_option": {"value": "staging"}}},
                   "test_type": {"test_type": {"selected_option": {"value": "full-messaging"}}}}}}
    body = urlencode({"payload": json.dumps(payload)}).encode()
    stamp = str(int(time.time()))
    digest = hmac.new(b"s", f"v0:{stamp}:".encode() + body, hashlib.sha256).hexdigest()
    web = TestClient(create_app(svc, signing_secret="s", run_secret="rs", background=lambda work: work()))
    web.post("/slack/interactions", content=body, headers={
        "X-Slack-Request-Timestamp": stamp, "X-Slack-Signature": f"v0={digest}",
        "Content-Type": "application/x-www-form-urlencoded"})
    assert [b for b in slack.updates[-1]["blocks"] if b["type"] == "actions"]


def test_saved_report_keeps_its_trace_links(tmp_path):
    svc, gitlab, _ = live_service(tmp_path)
    run = "20261030T101500Z"
    gitlab.archive = archive({"index.html": '<a href="../trace_a.zip">Trace</a><a href="x/../y">k</a>'},
                             extra=[f"history/{run}/trace_a.zip", f"history/{run}/download.zip",
                                    f"history/{run}/sub/trace_b.zip", f"history/{run}/pytest.log"])
    target = tmp_path / "out"
    assert svc.runner.save_report(101, target) is True
    assert sorted(p.name for p in (target / "traces").iterdir()) == ["trace_a.zip"]
    page = (target / "index.html").read_text()
    assert 'href="traces/trace_a.zip"' in page and 'href="x/../y"' in page


def test_report_save_is_retried_when_the_page_is_opened(tmp_path, monkeypatch):
    gitlab = LiveGitLab(index=[OLD, NEW], job_status="running", scripted=["success"])
    svc, _, _ = live_service(tmp_path, gitlab)
    svc.run_from_form("U_REQ", svc.channel, svc.post_form(), selection())
    good = gitlab.archive
    gitlab.archive = b"not a zip"
    gitlab.job_status = "success"
    svc.poll()  # save fails, logged
    web = client(svc)
    assert web.get("/r/QH-1001").status_code == 200  # tries again, fails again
    gitlab.archive = good
    assert web.get("/r/QH-1001").status_code == 200  # within 60 s: no new attempt
    import time
    later = time.monotonic() + 61
    monkeypatch.setattr("ondemand.app.time.monotonic", lambda: later)
    assert web.get("/r/QH-1001").status_code == 302


def test_old_trace_cache_entries_are_dropped(tmp_path, monkeypatch):
    svc, gitlab, _ = live_service(tmp_path)
    runner = svc.runner
    runner._traces[1] = (0.0, "old")
    runner._trace(2)
    assert 1 not in runner._traces and 2 in runner._traces


def test_skipped_job_is_not_shown_as_passed(tmp_path):
    svc, _, _ = live_service(tmp_path, LiveGitLab(index=[OLD], job_status="skipped"))
    page = svc.runner.status_page(101, "t")
    assert 'class="pill skipped"' in page


def test_gitlab_outage_shows_a_retry_page(tmp_path):
    from ondemand.gitlab import GitLabError
    svc, gitlab, _ = live_service(tmp_path)
    svc.run_from_form("U_REQ", svc.channel, svc.post_form(), selection())

    def down(*args):
        raise GitLabError(503, "unavailable")
    gitlab.get_pipeline_jobs = down
    page = client(svc).get("/r/QH-1001")
    assert page.status_code == 200 and "Retrying" in page.text and 'data-live="1"' in page.text
    gitlab.get_job_trace = lambda *a: (_ for _ in ()).throw(OSError("net"))
    assert svc.runner._trace(7) == ""


# --- validate live page ---

def test_validate_live_page_counts_automated_tests_and_lists_the_not_run_titles():
    from ondemand.progress import area_progress, render_status_page
    rows = area_progress(["tests/test_login_live.py"], "", finished=False)
    plan = {"scenarios": 8, "automated": 1, "not_run": ["Old <b>company</b>", "Edge"], "finished": False}
    page = render_status_page("QH-1 · MES-5235 validation · Staging", "running", rows, "x", [], refresh=True, plan=plan)
    assert "0 of 1 automated tests finished" in page
    assert "8 scenarios planned · 1 automated running · 2 not run" in page
    assert "Not run (2)" in page and "Listed on the final report with steps" in page
    assert "Old &lt;b&gt;company&lt;/b&gt;" in page and "<b>company</b>" not in page
    done = render_status_page("t", "passed", rows, "x", [], refresh=False, plan=dict(plan, finished=True))
    assert "1 automated ran" in done


def test_a_plain_live_page_is_unchanged():
    from ondemand.progress import area_progress, render_status_page
    rows = area_progress(["tests/test_login_live.py"], "", finished=False)
    page = render_status_page("t", "running", rows, "x", [], refresh=True)
    assert "0 of 1 scenarios finished" in page and "Not run" not in page


def test_the_request_page_passes_the_plan_and_the_queued_page_shows_only_the_planned_tests(tmp_path):
    from ondemand.catalog import canary_suite
    svc, gitlab, slack = live_service(tmp_path, LiveGitLab(index=[OLD, NEW], job_status="running", scripted=["running"]))
    req = svc.store.create("U9", svc.channel, "card.ts", None, canary_suite(), thread_ts="1.1",
                           tests=("tests/test_login_live.py",), plan_job_id=700, plan_ticket="MES-5235",
                           plan_scenarios=3, not_run=("Edge one", "Edge two"))
    page = client(svc).get(f"/r/{req.public_id}").text
    assert "MES-5235 validation" in page and "0 of 1 automated tests finished" in page
    assert "3 scenarios planned · 1 automated running · 2 not run" in page and "Edge two" in page
    assert "Send sms" not in page and "Send whatsapp" not in page


def test_the_live_page_lists_the_ai_written_rows_with_a_tag_id_and_priority():
    from ondemand.progress import area_progress, render_status_page
    rows = area_progress(["tests/test_login_live.py"], "", finished=False)
    ai = [{"id": "S-02", "title": "Emoji <b>", "priority": "P1"}, {"id": "S-03", "title": "Long name", "priority": "P2"}]
    plan = {"scenarios": 5, "automated": 1, "not_run": [], "ai_rows": ai, "finished": False}
    page = render_status_page("t", "running", rows, "x", [], refresh=True, plan=plan)
    assert "AI-written tests (2)" in page and 'class="tag">AI-written<' in page
    assert "S-02" in page and "P1" in page and "Emoji &lt;b&gt;" in page and "<b>" not in page.split("AI-written tests")[1]
    assert "5 scenarios planned · 1 automated running · 2 AI-written · 0 not run" in page
    done = render_status_page("t", "done", rows, "x", [], refresh=False, plan=dict(plan, finished=True))
    assert "5 scenarios planned · 1 automated ran · 2 AI-written · 0 not run" in done


def test_the_not_run_box_lists_limit_lines_escaped_and_only_them():
    from ondemand.progress import area_progress, render_status_page
    rows = area_progress(["tests/test_login_live.py"], "", finished=False)
    line = "S-04 Other <i>line</i>: Skipped: Limitation to run with data – please provide the required test data (x)"
    plan = {"scenarios": 3, "automated": 2, "not_run": [line], "ai_rows": [{"id": "S-02", "title": "A", "priority": "P1"}],
            "finished": False}
    page = render_status_page("t", "running", rows, "x", [], refresh=True, plan=plan)
    box = page.split("Not run (1)")[1]
    assert "S-04 Other &lt;i&gt;line&lt;/i&gt;: Skipped: Limitation to run with data" in box and "<i>" not in box
    assert "S-02" not in box


def test_a_plan_with_no_ai_rows_shows_no_ai_box():
    from ondemand.progress import area_progress, render_status_page
    rows = area_progress(["tests/test_login_live.py"], "", finished=False)
    page = render_status_page("t", "running", rows, "x", [], refresh=True,
                              plan={"scenarios": 2, "automated": 1, "not_run": ["x"], "finished": False})
    assert "AI-written" not in page


def test_plan_info_carries_the_ai_rows_and_does_not_count_them_as_automated():
    from types import SimpleNamespace
    from ondemand.progress import plan_info
    req = SimpleNamespace(plan_job_id=7, plan_scenarios=6, tests=("a",), not_run=("n",),
                          ai_rows=({"id": "S-1", "title": "t", "priority": "P1"},))
    info = plan_info(req)
    assert info["automated"] == 1 and info["ai_rows"] == [{"id": "S-1", "title": "t", "priority": "P1"}]
