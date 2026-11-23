"""QualityHub's own report, built from the canary's results.json."""

import json
import logging

from ondemand.report_builder import ReportMeta, build_report, load_notes, mask

META = ReportMeta(public_id="QH-1005", subtitle="Full non-regression - Messaging · Staging",
                  details=["Requested by Pournima"], status_url="http://x/status/5",
                  generated_at="2026-11-03T16:20:00+00:00", duration_seconds=125)
FILES_URL = "http://x/runs/5/history/R1/"


def result(name, passed=True, **extra):
    base = {"set_label": "wa agent", "scenario_name": name, "passed": passed, "skipped": False, "error": None,
            "screenshot_path": None, "video_path": None, "trace_path": None, "duration_ms": 5810.0,
            "agent_id": 100001, "line_id": 10051, "category": "whatsapp",
            "category_description": "Real WhatsApp sends.", "developer_details": None}
    return {**base, **extra}


def make_run(tmp_path, results, notes=None):
    run_dir = tmp_path / "R1"
    run_dir.mkdir()
    for name in ("shot.png", "rec.webm", "t-trace.zip", "download.zip"):
        (run_dir / name).write_bytes(b"x")
    (run_dir / "results.json").write_text(json.dumps(results))
    if notes is not None:
        (run_dir / "notes.json").write_text(notes if isinstance(notes, str) else json.dumps(notes))
    return run_dir


def page(run_dir, expectations=None):
    index = build_report(run_dir, META, expectations or {}, FILES_URL)
    return index, index.read_text()


FAILED = result("send_whatsapp_document", passed=False, error="Locator.click: Timeout 2000ms exceeded.",
                screenshot_path="shot.png", video_path="rec.webm", trace_path="t-trace.zip",
                developer_details="Check: send_whatsapp_document\nLine id: 10051")


def test_builds_index_with_one_row_per_scenario_and_copies_media(tmp_path):
    run_dir = make_run(tmp_path, [result("send_whatsapp", screenshot_path="shot.png", video_path="rec.webm"),
                                  FAILED])
    index, html = page(run_dir)
    assert index == run_dir / "report" / "index.html"
    assert html.count('class="accordion-row"') == 2
    assert (run_dir / "report" / "img" / "shot.png").is_file() and (run_dir / "report" / "vid" / "rec.webm").is_file()
    assert 'src="img/shot.png"' in html and 'src="vid/rec.webm"' in html
    assert "QH-1005" in html and "<title>QualityHub QH-1005</title>" in html and "Requested by Pournima" in html
    assert "Check: send_whatsapp_document" in html


def test_counts_and_badges_come_from_results_not_notes(tmp_path):
    notes = {"scenarios": {"send_whatsapp_document": {"status": "pass", "actual": "Delivered and read.",
                                                      "classification": "test-bug"}}}
    _, html = page(make_run(tmp_path, [result("send_whatsapp"), FAILED], notes))
    assert 'data-tile="passed">1<' in html and 'data-tile="failed">1<' in html
    assert 'data-s="fail"' in html and "Delivered and read." in html and "Test bug" in html


def test_without_notes_no_verdict_classification_or_observations(tmp_path):
    _, html = page(make_run(tmp_path, [FAILED]))
    assert 'class="verdict"' not in html and "Classification" not in html and 'class="notes"' not in html


def test_invalid_notes_ignored_with_warning(tmp_path, caplog):
    run_dir = make_run(tmp_path, [FAILED], notes="{not json")
    with caplog.at_level(logging.WARNING):
        assert load_notes(run_dir / "notes.json") is None
        _, html = page(run_dir)
    assert "notes.json" in caplog.text and 'class="verdict"' not in html


def test_verdict_and_observations_shown_from_notes(tmp_path):
    notes = {"verdict": {"summary": "No product defect.", "points": ["Canary click race."]},
             "observations": ["One-off error, did not repeat."]}
    _, html = page(make_run(tmp_path, [FAILED], notes))
    assert 'class="verdict"' in html and "No product defect." in html and "Canary click race." in html
    assert 'class="notes"' in html and "One-off error, did not repeat." in html


def test_manual_checks_labelled_and_counted_separately(tmp_path):
    sample = "XE" + "6e55620f3f6177aec3ce51edff5e1410"
    notes = {"manual_checks": [{"id": "MW-13", "name": "Datadog subaccounts", "status": "pass",
                                "expected": "Own subaccount", "actual": f"{sample} used"}]}
    _, html = page(make_run(tmp_path, [result("send_whatsapp")], notes))
    assert "Manual check" in html and "MW-13" in html
    assert 'data-tile="passed">1<' in html and 'data-tile="manual">1<' in html


def test_masks_phone_numbers_and_sids_in_text():
    account = "XE" + "6e55620f3f6177aec3ce51edff5e1410"
    message = "SM" + "93332492bdb11df88185c10a135b6706"
    assert mask(f"To +15550001008 via {account}") == "To …1008 via XE…1410"
    assert mask(f"msg {message} line 10051") == "msg SM…6706 line 10051"


def test_masking_applies_to_results_text(tmp_path):
    failed = {**FAILED, "error": "Could not send to +15550001008"}
    _, html = page(make_run(tmp_path, [failed]))
    assert "+15550001008" not in html and "…1008" in html


def test_download_zip_and_traces_are_not_copied(tmp_path):
    run_dir = make_run(tmp_path, [FAILED])
    page(run_dir)
    copied = {p.name for p in (run_dir / "report").rglob("*") if p.is_file()}
    assert "download.zip" not in copied and "t-trace.zip" not in copied


def test_failed_trace_links_to_playwright_viewer(tmp_path):
    _, html = page(make_run(tmp_path, [FAILED]))
    assert "https://trace.playwright.dev/?trace=http%3A%2F%2Fx%2Fruns%2F5%2Fhistory%2FR1%2Ft-trace.zip" in html


def test_expected_line_shown_only_when_known(tmp_path):
    _, html = page(make_run(tmp_path, [result("send_whatsapp"), result("send_sms")]),
                   {"send_whatsapp": "Free-form text is delivered."})
    assert html.count("<h4>Expected</h4>") == 1 and "Free-form text is delivered." in html


def test_returns_none_without_results_json(tmp_path):
    (tmp_path / "R1").mkdir()
    assert build_report(tmp_path / "R1", META, {}, None) is None


def test_malformed_notes_parts_are_ignored(tmp_path):
    notes = {"verdict": "text", "scenarios": ["x"], "manual_checks": ["x", {"id": "M1", "status": "pass"}],
             "observations": "one"}
    _, html = page(make_run(tmp_path, [FAILED], notes))
    assert 'data-tile="failed">1<' in html and 'data-tile="manual">1<' in html and 'class="notes"' not in html


def test_malformed_scenario_note_is_ignored(tmp_path):
    _, html = page(make_run(tmp_path, [FAILED], {"scenarios": {"send_whatsapp_document": "oops"}}))
    assert 'data-s="fail"' in html


def test_masks_formatted_phone_numbers():
    assert mask("call +44 7774 793209 or +1-732-708-6796") == "call …3209 or …6796"


def test_manual_evidence_is_copied_or_left_out(tmp_path):
    run_dir = make_run(tmp_path, [result("send_whatsapp")],
                       {"manual_checks": [{"id": "M1", "status": "pass", "evidence": ["shot.png", "missing.png"]}]})
    _, html = page(run_dir)
    assert (run_dir / "report" / "img" / "shot.png").is_file()
    assert 'src="img/shot.png"' in html and "missing.png" not in html


def test_non_text_status_and_classification_are_ignored(tmp_path):
    notes = {"manual_checks": [{"id": "M1", "status": []}],
             "scenarios": {"send_whatsapp_document": {"classification": ["x"], "actual": {"a": 1}}}}
    _, html = page(make_run(tmp_path, [FAILED], notes))
    assert "Not run" in html and 'data-s="fail"' in html


def test_manual_evidence_already_in_report_img_is_kept(tmp_path):
    run_dir = make_run(tmp_path, [result("send_whatsapp")],
                       {"manual_checks": [{"id": "M1", "status": "pass", "evidence": ["img/dd.png"]}]})
    (run_dir / "report" / "img").mkdir(parents=True)
    (run_dir / "report" / "img" / "dd.png").write_bytes(b"x")
    _, html = page(run_dir)
    assert 'src="img/dd.png"' in html


def test_failed_shop_card_shows_expected_actual_bug_details_and_trace(tmp_path):
    failed = result("search_for_headphones", passed=False, error="The cart count stayed at 0.",
                    category="public shop", set_label="amazon.com",
                    category_description="A public store visit.",
                    developer_details="Check: search_for_headphones\nSteps to reproduce:\n  1. Open the store  <- failed here",
                    screenshot_path="shot.png", video_path="rec.webm", trace_path="t-trace.zip")
    _, html = page(make_run(tmp_path, [failed]), {"search_for_headphones": "Searching for headphones shows products."})
    assert "<h4>Expected</h4>" in html and "<h4>Actual</h4>" in html
    assert "The cart count stayed at 0." in html and "<h4>Bug details</h4>" in html
    assert "<video " in html and "Open trace" in html and 'data-s="fail"' in html


def test_failed_scenario_shows_bug_details(tmp_path):
    run_dir = make_run(tmp_path, [result("send_sms", passed=False, error="boom",
                                         developer_details="Steps to reproduce:\n  1. Log in")])
    _, html = page(run_dir)
    assert "<h4>Bug details</h4>" in html
    assert "Developer details" not in html


def test_skipped_scenario_says_why_and_labels_the_group_text(tmp_path):
    run_dir = make_run(tmp_path, [result("send_sms_invalid", passed=False, skipped=True,
                                         error="SMS_INVALID_DESTINATION_NUMBER not set in .env",
                                         category_description="Genuine rejections: bad numbers.")])
    _, html = page(run_dir)
    assert "Why skipped" in html and "SMS_INVALID_DESTINATION_NUMBER not set" in html
    assert "About this group:" in html


def test_footer_names_qualityhub(tmp_path):
    _, html = page(make_run(tmp_path, [result("send_sms")]))
    footer = html.split('<p class="footer">', 1)[1].split("</p>", 1)[0]
    assert footer == "Built by QualityHub."
