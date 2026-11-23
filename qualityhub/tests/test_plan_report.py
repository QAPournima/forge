"""The validate page: every identified scenario, what ran, and the coverage note."""

import json

from ondemand import plan_report
from ondemand.plan_report import COVERAGE_NOTE, build_plan_report, group_rows
from ondemand.report_builder import ReportMeta

PLAN = {
    "ticket": "MES-000", "summary": "Group creation <b>narrow</b>",
    "mrs": [{"iid": 1, "url": "https://ci.example.com/x/-/merge_requests/1", "title": "t"}],
    "plan": {
        "triage": {"app": "storefront", "reason": "UI change"},
        "acs": [{"text": "Works narrow", "inferred": True}],
        "scenarios": [
            {"category": "fix", "title": "Create a group narrow", "catalog_id": "group_creation_reduced_view",
             "test": "tests/test_group_creation_reduced_view_live.py", "expected": "Group created"},
            {"category": "regression", "title": "SMS still sends", "catalog_id": "send_sms",
             "test": "tests/test_send_sms_live.py", "expected": "Existing scenario still passes"},
            {"category": "edge", "title": "Call +15550001008 <script>", "catalog_id": None, "expected": "No crash"},
        ],
        "not_applicable": [{"category": "feature", "reason": "bug ticket"}],
        "left_out": ["over the cap: [edge] x"],
        "covered_elsewhere": ["Meta retries: unit tests"],
        "cost_usd": 0.07,
    },
    "tests": ["tests/test_group_creation_reduced_view_live.py", "tests/test_send_sms_live.py"],
}
RESULTS = [{"scenario_name": "group_creation_reduced_view", "passed": True,
            "test_file": "tests/test_group_creation_reduced_view_live.py"},
           {"scenario_name": "group_creation_breakpoint_staleness", "passed": True,
            "test_file": "tests/test_group_creation_reduced_view_live.py"},
           {"scenario_name": "send_sms_twilio_keypad", "passed": False, "error": "timeout for +15550001008",
            "test_file": "tests/test_send_sms_live.py", "screenshot_path": "shot.png"},
           {"scenario_name": "old_row_without_test_file", "passed": True}]


def rows(g, group):
    return {s["catalog_id"]: [r["scenario_name"] for r in rs] for s, rs in g[group]}


def test_a_result_is_linked_by_the_test_file_that_recorded_it():
    g = group_rows(PLAN, RESULTS)
    assert rows(g, "covered") == {"group_creation_reduced_view": ["group_creation_reduced_view",
                                                                  "group_creation_breakpoint_staleness"]}
    assert rows(g, "regression") == {"send_sms": ["send_sms_twilio_keypad"]}
    assert [s["title"] for s in g["todo"]] == ["Call +15550001008 <script>"]
    assert [r["scenario_name"] for r in g["extra"]] == ["old_row_without_test_file"]


def test_a_name_that_equals_the_catalog_id_is_not_a_link():
    g = group_rows(PLAN, [{"scenario_name": "send_sms", "passed": True}])
    assert g["regression"][0][1] == [] and len(g["extra"]) == 1


def test_a_scenario_without_its_test_file_has_no_results():
    plan = {"plan": {"scenarios": [{"category": "fix", "title": "t", "catalog_id": "send_sms"}]}}
    g = group_rows(plan, RESULTS)
    assert g["covered"][0][1] == [] and len(g["extra"]) == 4


def test_without_results_matched_scenarios_are_not_run():
    g = group_rows(PLAN, None)
    assert g["covered"][0][1] == [] and g["extra"] == []


def test_results_that_is_not_a_list_counts_as_no_results():
    assert group_rows(PLAN, {"a": 1})["extra"] == []


def page(tmp_path, plan=PLAN, results=RESULTS, **kw):
    run_dir = None
    if results is not None:
        run_dir = tmp_path / "run"
        run_dir.mkdir()
        (run_dir / "results.json").write_text(json.dumps(results))
    out = build_plan_report(plan, run_dir, tmp_path / "out", ReportMeta("QH-1", "Test plan & results"), **kw)
    return out.read_text()


def test_page_has_groups_tiles_and_the_note(tmp_path):
    html = page(tmp_path)
    for text in ("Covered by an automated test", "Regression: existing behaviour", "Identified · not automated yet",
                 "Not testable on staging / left out", "Acceptance criteria", "Inferred", COVERAGE_NOTE):
        assert text in html
    assert 'data-tile="identified">3<' in html and 'data-tile="not-automated">1<' in html
    assert "contact the team" in html and "Messaging" not in html


def test_page_escapes_and_masks_plan_text(tmp_path):
    html = page(tmp_path)
    assert "Call +15550001008 <script>" not in html and "&lt;script&gt;" in html
    assert "<b>narrow</b>" not in html and "+15550001008" not in html and "…3209" in html


def test_plan_only_page_marks_matched_rows_not_run(tmp_path):
    html = page(tmp_path, results=None)
    assert "Not run" in html and COVERAGE_NOTE in html


def test_missing_plan_still_shows_results_and_says_so(tmp_path):
    html = page(tmp_path, plan=None, plan_missing=True)
    assert "The test plan could not be loaded" in html and "group_creation_reduced_view" in html


def test_cli_writes_the_plan_only_page(tmp_path):
    (tmp_path / "plan.json").write_text(json.dumps(PLAN))
    assert plan_report.main([str(tmp_path / "plan.json"), str(tmp_path / "out")]) == 0
    assert COVERAGE_NOTE in (tmp_path / "out" / "index.html").read_text()


def test_cli_with_an_error_plan_writes_nothing(tmp_path):
    (tmp_path / "plan.json").write_text(json.dumps({"error": "Planning failed"}))
    assert plan_report.main([str(tmp_path / "plan.json"), str(tmp_path / "out")]) == 0
    assert not (tmp_path / "out" / "index.html").exists()


def run_page(tmp_path, plan, results, files=()):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "results.json").write_text(json.dumps(results))
    for f in files:
        (run_dir / f).write_text("x")
    out = build_plan_report(plan, run_dir, tmp_path / "out", ReportMeta("QH-1", "Test plan & results"))
    return out.read_text()


def one_scenario_plan(cid="send_sms"):
    return {"ticket": "MES-000", "summary": "s", "plan": {"scenarios": [
        {"category": "regression", "title": "SMS sends", "catalog_id": cid, "test": f"tests/test_{cid}_live.py"}]}}


def test_send_sms_shows_its_keypad_result_under_the_plan_row(tmp_path):
    html = run_page(tmp_path, one_scenario_plan(), [
        {"scenario_name": "send_sms_twilio_keypad", "passed": True, "test_file": "tests/test_send_sms_live.py"}])
    assert 'data-s="pass"' in html and "send_sms_twilio_keypad" in html
    assert "Not run" not in html and "also run by the same test" not in html


def test_a_test_with_two_results_one_failing_fails_the_row_and_shows_both(tmp_path):
    f = "tests/test_send_sms_live.py"
    html = run_page(tmp_path, one_scenario_plan(), [
        {"scenario_name": "a_ok", "passed": True, "test_file": f},
        {"scenario_name": "b_bad", "passed": False, "error": "boom", "test_file": f}])
    assert 'data-s="fail" open' in html and "a_ok" in html and "b_bad" in html and "boom" in html
    assert 'data-tile="ran">1<' in html and 'data-tile="passed">0<' in html and 'data-tile="failed">1<' in html


def test_a_test_that_recorded_nothing_is_not_run(tmp_path):
    html = run_page(tmp_path, one_scenario_plan("login"), [])
    assert 'data-s="not-run"' in html and "Not run" in html and 'data-tile="ran">0<' in html


def test_all_skipped_results_skip_the_row(tmp_path):
    f = "tests/test_send_sms_live.py"
    html = run_page(tmp_path, one_scenario_plan(), [
        {"scenario_name": "a", "passed": False, "skipped": True, "test_file": f}])
    assert 'data-s="skip"' in html


def test_a_result_shared_by_two_plan_rows_is_counted_once(tmp_path):
    plan = one_scenario_plan()
    plan["plan"]["scenarios"].append(dict(plan["plan"]["scenarios"][0], title="Again"))
    html = run_page(tmp_path, plan, [
        {"scenario_name": "a", "passed": True, "test_file": "tests/test_send_sms_live.py"}])
    assert html.count('data-s="pass"') == 2 and 'data-tile="ran">1<' in html and 'data-tile="passed">1<' in html


def test_phone_numbers_in_a_result_error_are_masked(tmp_path):
    html = run_page(tmp_path, one_scenario_plan(), [
        {"scenario_name": "a", "passed": False, "error": "no reply from +15550001008",
         "test_file": "tests/test_send_sms_live.py"}])
    assert "+15550001008" not in html and "…3209" in html


def test_a_result_screenshot_is_copied_next_to_the_page(tmp_path):
    html = run_page(tmp_path, one_scenario_plan(), [
        {"scenario_name": "a", "passed": True, "screenshot_path": "a.png",
         "test_file": "tests/test_send_sms_live.py"}], files=["a.png"])
    assert (tmp_path / "out" / "img" / "a.png").is_file() and 'src="img/a.png"' in html


def test_heading_has_no_none_or_dangling_colon_without_a_plan_or_summary(tmp_path):
    for plan in (None, {"ticket": "MES-000"}, {"summary": "Only a summary"}):
        html = page(tmp_path, plan=plan, results=None)
        h1 = html.split("<h1>")[1].split("</h1>")[0]
        assert "None" not in h1 and not h1.endswith(":") and h1.strip() != ""


def test_gap_lines_skip_missing_parts(tmp_path):
    plan = {"plan": {"scenarios": [], "not_applicable": [{"category": "feature"}, {"reason": "bug"}, {}]}}
    html = page(tmp_path, plan=plan, results=None)
    assert "None" not in html and "Not applicable for this ticket: feature · bug" in html


def test_a_results_file_that_is_not_a_list_is_ignored(tmp_path):
    html = page(tmp_path, results={"oops": 1})
    assert "Not run" in html


def test_cli_with_json_that_is_not_an_object_prints_and_returns_0(tmp_path, capsys):
    (tmp_path / "plan.json").write_text("[1, 2]")
    assert plan_report.main([str(tmp_path / "plan.json"), str(tmp_path / "out")]) == 0
    assert "no plan page built" in capsys.readouterr().out


ENV = {"CI_PIPELINE_URL": "https://ci.example.com/q/-/pipelines/9", "CI_PROJECT_URL": "https://ci.example.com/q",
       "CI_COMMIT_SHORT_SHA": "e36d3b2", "QH_PLAN_JOB": "700", "QH_REQUESTED_BY": "Ana <b>"}
HYDRA = dict(PLAN, mrs=[{"project": "example/group/web", "iid": 6451, "title": "t",
                         "url": "https://ci.example.com/example/group/web/-/merge_requests/6451"}])


def test_header_matches_the_validation_report(tmp_path):
    html = page(tmp_path, plan=HYDRA, env=ENV)
    assert "QualityHub test report" in html and "· MES-000 · QH-1" in html
    assert "<h1>MES-000 validation: hydra !6451</h1>" in html
    assert "Group creation &lt;b&gt;narrow&lt;/b&gt;. Staging only, test accounts only." in html
    assert '<dl class="report-meta">' in html and "<h2>Verdict</h2>" in html


def test_meta_shows_ticket_and_mrs_under_test(tmp_path):
    html = page(tmp_path, plan=HYDRA, env=ENV)
    assert "<dt>Ticket under test</dt>" in html
    assert 'href="https://jira.example.com/browse/MES-000"' in html
    assert "<dt>MRs under test</dt>" in html and ">!6451</a> (hydra)" in html
    assert "canary main <code>e36d3b2</code> · Playwright on Google Chrome" in html
    assert "<dt>Requested by</dt><dd>Ana &lt;b&gt;</dd>" in html
    assert 'href="https://ci.example.com/q/-/jobs/700"' in html and 'href="https://ci.example.com/q/-/pipelines/9"' in html


def test_rows_without_data_are_left_out(tmp_path):
    html = page(tmp_path, plan=dict(PLAN, mrs=[]), env={})
    assert "<dt>MRs under test</dt>" not in html and "<dt>Requested by</dt>" not in html
    assert "<dt>Pipeline</dt>" not in html and "<h1>MES-000 validation</h1>" in html


def test_badge_and_verdict_turn_red_when_a_test_failed(tmp_path):
    html = page(tmp_path, env=ENV)
    assert '<span class="status-badge s-fail">✕ 1 failed · 1 to check by hand</span>' in html
    assert 'class="verdict v-fail"' in html


def test_badge_is_green_when_every_test_passed(tmp_path):
    html = page(tmp_path, results=[RESULTS[0], dict(RESULTS[2], passed=True)], env=ENV)
    assert '<span class="status-badge s-pass">✓ All 2 automated checks passed · 1 to check by hand</span>' in html
    assert 'class="verdict v-pass"' in html


def test_plan_only_page_says_nothing_ran(tmp_path):
    html = page(tmp_path, results=None, env={})
    assert '<span class="status-badge s-notrun">– Nothing automated ran · 1 to check by hand</span>' in html


def test_run_window_is_uk_time_on_a_12_hour_clock(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "results.json").write_text(json.dumps(RESULTS[:2]))
    meta = ReportMeta("QH-1", "t", generated_at="2026-11-05T14:15:00Z", duration_seconds=229)
    html = build_plan_report(PLAN, run_dir, tmp_path / "out", meta, env={}).read_text()
    assert "<dt>Run window (UK time)</dt><dd>2:11–2:15 pm</dd>" in html and "5 Nov 2026" in html


def test_filter_chips_count_the_rows(tmp_path):
    html = page(tmp_path, env={})
    assert 'data-f="all">All 4</button>' in html and 'data-f="fail">Failed 1</button>' in html


def test_missing_plan_keeps_the_run_title(tmp_path):
    out = build_plan_report(None, None, tmp_path / "out", ReportMeta("QH-1", "Ticket validation · Staging"),
                            plan_missing=True, env={})
    assert "<h1>Ticket validation · Staging</h1>" in out.read_text()


def test_run_window_starts_when_the_job_started(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "results.json").write_text(json.dumps(RESULTS[:2]))
    meta = ReportMeta("QH-1", "t", generated_at="2026-11-05T14:20:00Z", duration_seconds=60)
    html = build_plan_report(PLAN, run_dir, tmp_path / "out", meta,
                             env={"CI_JOB_STARTED_AT": "2026-11-05T14:16:10Z"}).read_text()
    assert "<dd>2:16–2:20 pm</dd>" in html


def test_environment_names_the_canary_branch_that_ran(tmp_path):
    html = page(tmp_path, env={"CI_COMMIT_SHORT_SHA": "abc1234", "CI_COMMIT_REF_NAME": "feat/x"})
    assert "canary feat/x <code>abc1234</code>" in html


def test_header_grid_styles_do_not_touch_the_run_report():
    from ondemand.report_page import STYLE
    rules = [line for line in STYLE.splitlines() if line.startswith(".report-meta ") and "{" in line]
    assert all(r.split("{")[0].split()[1] in ("p", "a") for r in rules)


# --- one counting unit: automated tests (files) ---

def test_tiles_badge_and_lead_count_test_files_not_results(tmp_path):
    html = page(tmp_path, env={})
    assert 'data-tile="ran">3<' in html and 'data-tile="passed">2<' in html and 'data-tile="failed">1<' in html
    assert "2 of 3 automated checks passed, 1 failed." in html


def test_two_results_of_one_passing_file_count_as_one_test(tmp_path):
    two = [dict(RESULTS[0]), dict(RESULTS[1])]
    html = page(tmp_path, results=two, env={})
    assert 'data-tile="ran">1<' in html and 'data-tile="passed">1<' in html
    assert "✓ All 1 automated checks passed" in html and "1 of 1 automated checks passed" in html


def test_a_file_with_one_failed_result_is_one_failed_test(tmp_path):
    results = [dict(RESULTS[0], passed=False, error="x"), dict(RESULTS[1], test_file=RESULTS[0]["test_file"])]
    html = page(tmp_path, results=results, env={})
    assert 'data-tile="ran">1<' in html and 'data-tile="failed">1<' in html and 'data-tile="passed">0<' in html


# --- gaps as cards ---

def test_gaps_are_cards_with_a_tag_title_and_reason(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["plan"]["covered_elsewhere"] = ["Meta retries: see services/api/retry.py for details"]
    html = page(tmp_path, plan=plan, env={})
    assert ('<div class="gap-card"><span class="tag">Unit tests</span><b>Meta retries</b>'
            '<p>see <code>services/api/retry.py</code> for details</p></div>') in html
    assert '<span class="tag">Left out</span><b>over the cap</b><p>[edge] x</p>' in html


def test_a_gap_without_a_colon_is_only_a_title(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["plan"]["left_out"] = ["<i>no reason</i>"]
    html = page(tmp_path, plan=plan, env={})
    assert '<b>&lt;i&gt;no reason&lt;/i&gt;</b></div>' in html


def test_not_applicable_is_one_muted_line_and_not_counted(tmp_path):
    html = page(tmp_path, env={})
    assert "Not applicable for this ticket: feature (bug ticket)" in html
    assert "<b>feature</b>" not in html
    assert 'data-tile="not-testable">2<' in html and "<b>Not testable on staging:</b> 2," in html


# --- acceptance criteria as cards ---

def test_acceptance_criteria_are_numbered_cards_with_an_inferred_pill(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["plan"]["acs"] = [{"text": "Works <narrow>", "inferred": False}, {"text": "Keeps old", "inferred": True}]
    html = page(tmp_path, plan=plan, env={})
    assert '<div class="ac-card"><span class="ac-id">AC1</span><span class="ac-text">Works &lt;narrow&gt;</span></div>' in html
    assert ('<div class="ac-card"><span class="ac-id">AC2</span><span class="ac-text">Keeps old</span>'
            '<span class="tag">Inferred</span></div>') in html
    assert "Acceptance criteria · 2</h3>" in html


def test_when_every_ac_is_inferred_the_heading_says_so(tmp_path):
    html = page(tmp_path, env={})
    assert "Acceptance criteria · 1 (inferred by AI: the ticket has no written ACs)" in html
    assert '<span class="tag">Inferred</span>' in html


def test_regression_heading_does_not_claim_its_rows_ran(tmp_path):
    html = page(tmp_path, results=None, env={})
    assert "Regression: existing behaviour</h3>" in html and "existing behaviour (ran)" not in html
