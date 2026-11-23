"""QualityHub's copy of the canary report: QualityHub name, request id, this run only."""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from ondemand.app import create_app
from ondemand.report import rebrand
from ondemand.runners import LocalRunner

CANARY_REPORT = """<html><head><title>Frontend-Messaging-Canary &mdash; Run Report</title></head><body>
<aside class="sidebar"><div class="brand"><div class="brand-name">Messaging Canary Frontend</div>
<div class="brand-sub">Automated E2E Test Monitoring</div></div><nav><a href="../overview.html">Overview</a>
<a href="../overview.html#test-suites">Test Suites</a></nav></aside>
<h1 class="report-brand-name">Messaging Canary Frontend test report</h1>
<span class="run-number">Run #001</span>
<p class="report-meta">2026-11-02 18:51 UTC &middot; Duration: 9m 6s</p>
<a class="view-btn" href="download.zip" download>Download report</a>
<a class="artifact-link" href="sms-agent-send_sms-trace.zip">&#128269; Trace</a><video src="sms-recording.webm"></video></body></html>"""


def test_rebrand_names_qualityhub_and_the_request():
    page = rebrand(CANARY_REPORT, "QH-1002", "Full non-regression - Messaging · Staging", 1514, 34, 37,
                   "http://x/status/2")
    assert "<title>QualityHub — QH-1002</title>" in page
    assert '<span class="run-number">QH-1002</span>' in page
    assert "QualityHub test report" in page and "Messaging Canary Frontend" not in page
    assert "overview.html" not in page and "<aside" not in page
    assert '<a class="view-btn" href="http://x/status/2">Run summary</a>' in page
    assert "2026-11-02 18:51 UTC &middot; Full non-regression - Messaging · Staging &middot; Duration: 25m 14s" \
           " &middot; 37 checks from 34 scenarios" in page
    assert 'href="download.zip"' in page and 'src="sms-recording.webm"' in page


def test_rebrand_gives_up_when_the_canary_markup_changes():
    assert rebrand(CANARY_REPORT.replace("run-number", "run-id"), "QH-1", "", None, None, None, "x") is None


def make_run(tmp_path, report=CANARY_REPORT):
    folder = tmp_path / "runs" / "2"
    (folder / "history" / "R1").mkdir(parents=True)
    (folder / "history" / "index.json").write_text('[{"run_id": "R1", "recorded_at": "2026-11-02T18:51:37+00:00", "total": 37}]')
    (folder / "history" / "R1" / "report.html").write_text(report)
    (folder / "title.txt").write_text("QH-1002 · Full non-regression - Messaging · Staging")
    (folder / "pytest.log").write_text("====== 8 failed, 22 passed, 4 skipped in 1514.53s ======\n")
    return LocalRunner(canary_dir=str(tmp_path), runs_dir=str(tmp_path / "runs"), base_url="http://x"), folder


def test_report_route_serves_the_qualityhub_copy_and_keeps_the_canary_report(tmp_path):
    local, folder = make_run(tmp_path)
    details = ["🔴 Failed · Messaging – Full non-regression - Messaging · Requested by Pournima",
               "Application: Storefront · Platforms: Web · Coverage: Messaging · Environment: Staging"]
    svc = SimpleNamespace(runner=local, report_details=lambda run_id: details if run_id == 2 else None)
    client = TestClient(create_app(svc, signing_secret="s", runs_dir=str(tmp_path / "runs")))
    page = client.get("/report/2")
    assert page.status_code == 200
    assert "QualityHub test report" in page.text and "QH-1002" in page.text
    assert all(f'<p class="report-meta">{line}</p>' in page.text for line in details)
    assert (folder / "history" / "R1" / "report.html").read_text() == CANARY_REPORT
    assert client.get("/report/9").status_code == 404


def test_report_falls_back_to_the_canary_page_when_markers_are_missing(tmp_path):
    local, _ = make_run(tmp_path, report=CANARY_REPORT.replace("run-number", "run-id"))
    assert local.report_path(2) == "2/history/R1/report.html"


def test_trace_link_opens_in_the_playwright_viewer():
    page = rebrand(CANARY_REPORT, "QH-1002", "", None, None, None, "http://x/status/2",
                   files_url="http://x/runs/2/history/R1/")
    assert 'href="https://trace.playwright.dev/?trace=http%3A%2F%2Fx%2Fruns%2F2%2Fhistory%2FR1%2Fsms-agent-send_sms-trace.zip"' \
        in page


def test_rebrand_works_when_the_canary_report_has_no_duration():
    page = rebrand(CANARY_REPORT.replace(" &middot; Duration: 9m 6s", ""), "QH-1003", "", None, None, None, "x",
                   details=["🔴 Failed"])
    assert page is not None
    assert '<p class="report-meta">2026-11-02 18:51 UTC</p>' in page and "QualityHub test report" in page


def test_report_route_serves_the_new_report_when_results_json_exists(tmp_path):
    local, folder = make_run(tmp_path)
    run_dir = folder / "history" / "R1"
    (run_dir / "shot.png").write_bytes(b"x")
    (run_dir / "results.json").write_text(
        '[{"set_label": "wa", "scenario_name": "send_whatsapp_keypad", "passed": true, "skipped": false,'
        ' "screenshot_path": "shot.png", "video_path": null, "trace_path": null, "category": "whatsapp"}]')
    details = ["🟢 Passed · Messaging – Full non-regression - Messaging · Requested by Pournima"]
    svc = SimpleNamespace(runner=local, report_details=lambda run_id: details)
    client = TestClient(create_app(svc, signing_secret="s", runs_dir=str(tmp_path / "runs")))

    page = client.get("/report/2")

    assert page.status_code == 200
    assert str(page.url).endswith("/runs/2/history/R1/report/index.html")
    assert "QualityHub test report" in page.text and "QH-1002" in page.text and "send_whatsapp_keypad" in page.text
    assert "Requested by Pournima" in page.text and "free-form" in page.text
    assert (run_dir / "report" / "img" / "shot.png").is_file()
    assert (run_dir / "report.html").read_text() == CANARY_REPORT
