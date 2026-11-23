"""The validate page once the AI ran: one row per scenario with its final status and how it was checked."""

import json
import re

from ondemand.plan_report import build_plan_report, final_rows
from ondemand.report_builder import ReportMeta

SC = [
    {"id": "S-01", "category": "fix", "title": "Catalog one", "priority": "P1", "catalog_id": "a",
     "test": "tests/a_live.py", "expected": "Works"},
    {"id": "S-02", "category": "edge", "title": "Emoji <b>x</b>", "priority": "P1", "catalog_id": None,
     "steps": ["open"], "expected": "Toast"},
    {"id": "S-03", "category": "edge", "title": "Long name", "priority": "P2", "catalog_id": None},
    {"id": "S-04", "category": "edge", "title": "Retry me", "priority": "P2", "catalog_id": None},
    {"id": "S-05", "category": "edge", "title": "Other line", "priority": "P3", "catalog_id": None,
     "limit": {"kind": "data", "reason": "no line"}},
    {"id": "S-06", "category": "edge", "title": "Agent one", "priority": "P3", "catalog_id": None},
    {"id": "S-07", "category": "edge", "title": "Not generated", "priority": "P3", "catalog_id": None},
]
PLAN = {
    "ticket": "MES-000", "summary": "Emoji", "mrs": [],
    "plan": {"scenarios": SC, "hypothesis": "Emoji <i>blocks</i> a send",
             "setup": [{"id": "SETUP-1", "check": "Line has a number", "how": "open", "needs": []}],
             "qa_thinking": {"intent": "protect sends", "user_impact": "agents", "assumptions": "staging ok",
                             "risks": ["<script>risk</script>"], "could_go_wrong": ["timeout"], "regression_areas": ["sms"]}},
    "tests": ["tests/a_live.py"],
}
AI = {
    "rows": [
        {"id": "S-02", "title": "Emoji", "priority": "P1", "status": "Passed", "how": "AI-written test", "attempts": [{"error": None}]},
        {"id": "S-03", "title": "Long name", "priority": "P2", "status": "Failed (product bug)", "how": "AI-written test",
         "attempts": [{"error": "AssertionError: <b>no toast</b>"}], "evidence": [{"type": "text", "value": "Toast missing <i>x</i>"}]},
        {"id": "S-04", "title": "Retry me", "priority": "P2", "status": "Passed on retry", "how": "AI-written test"},
        {"id": "S-05", "title": "Other line", "priority": "P3", "status": "Skipped: Limitation to run with data", "how": "By hand (limit)"},
        {"id": "S-06", "title": "Agent one", "priority": "P3", "status": "Unclear, needs a look", "how": "AI agent"},
        {"id": "SETUP-1", "title": "Line has a number", "priority": "P0", "status": "Passed", "how": "AI-written test"},
    ],
    "summary": {"summary": "One real failure <b>here</b>.", "downgrade": []},
    "cost_usd": 1.234,
}
RESULTS = [{"scenario_name": "a", "passed": True, "test_file": "tests/a_live.py"}]


def page(tmp_path, ai=AI, results=RESULTS, env=None, plan=PLAN):
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)
    (run_dir / "results.json").write_text(json.dumps(results))
    out = build_plan_report(plan, run_dir, tmp_path / "out", ReportMeta("QH-1", "t"), env=env or {}, ai_final=ai)
    return out.read_text()


def test_every_scenario_has_its_final_status_and_how_tag():
    rows = {r["scenario"]["id"]: (r["status"], r["how"]) for r in final_rows(PLAN, RESULTS, AI)}
    assert rows == {
        "S-01": ("Passed", "Catalog test"), "S-02": ("Passed", "AI-written test"),
        "S-03": ("Failed (product bug)", "AI-written test"), "S-04": ("Passed on retry", "AI-written test"),
        "S-05": ("Skipped: Limitation to run with data", "By hand (limit)"),
        "S-06": ("Unclear, needs a look", "AI agent"), "S-07": ("Skipped: not run", "AI-written test")}


def test_a_failed_or_missing_catalog_result_is_a_failed_or_skipped_row():
    failed = final_rows(PLAN, [{"scenario_name": "a", "passed": False, "test_file": "tests/a_live.py"}], AI)[0]
    assert failed["status"] == "Failed (product bug)" and failed["how"] == "Catalog test"
    assert final_rows(PLAN, [], AI)[0]["status"].startswith("Skipped:")


def test_tiles_count_all_scenarios_with_retry_as_passed_and_unclear_as_skipped(tmp_path):
    html = page(tmp_path)
    assert 'data-tile="identified">7<' in html
    assert 'data-tile="passed">3<' in html  # catalog, S-02, S-04 (on retry)
    assert 'data-tile="failed">1<' in html
    assert 'data-tile="skipped">3<' in html  # limit, unclear, not run


def test_rows_show_exact_status_tag_priority_and_escape_everything(tmp_path):
    html = page(tmp_path)
    for text in ("Passed on retry", "Failed (product bug)", "Unclear, needs a look", "Skipped: Limitation to run with data",
                 "Catalog test", "AI-written test", "AI agent", "By hand (limit)", "P1", "P2", "P3"):
        assert text in html
    assert "<b>x</b>" not in html and "Emoji &lt;b&gt;x&lt;/b&gt;" in html
    assert "<b>no toast</b>" not in html and "&lt;b&gt;no toast&lt;/b&gt;" in html
    assert "Toast missing &lt;i&gt;x&lt;/i&gt;" in html


def test_hypothesis_setup_and_qa_thinking_are_shown_and_escaped(tmp_path):
    html = page(tmp_path)
    assert "Hypothesis" in html and "Emoji &lt;i&gt;blocks&lt;/i&gt; a send" in html
    assert "Setup" in html and "Line has a number" in html
    assert re.search(r"<details[^>]*>\s*<summary>QA thinking</summary>", html)
    assert "protect sends" in html and "&lt;script&gt;risk&lt;/script&gt;" in html and "<script>risk" not in html


def test_the_ai_summary_and_cost_line_are_shown(tmp_path):
    html = page(tmp_path)
    assert "One real failure &lt;b&gt;here&lt;/b&gt;." in html
    assert "AI cost: $1.23 of $9.00" in html
    assert "AI cost: $1.23 of $4.50" in page(tmp_path, env={"QA_VALIDATE_CAP_USD": "4.5"})


def test_a_summary_of_none_shows_no_summary_box(tmp_path):
    html = page(tmp_path, ai=dict(AI, summary=None))
    assert "One real failure" not in html and "AI cost" in html


def test_the_page_writes_the_counts_for_the_slack_reply(tmp_path):
    page(tmp_path)
    assert json.loads((tmp_path / "out" / "counts.json").read_text()) == {"total": 7, "passed": 3, "failed": 1, "skipped": 3}


def test_a_screenshot_in_the_evidence_is_copied_next_to_the_page(tmp_path):
    shots = tmp_path / "ai"
    shots.mkdir()
    (shots / "S-03-2.png").write_bytes(b"png")
    ai = json.loads(json.dumps(AI))
    ai["rows"][1]["evidence"].append({"type": "screenshot", "value": str(shots / "S-03-2.png")})
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "results.json").write_text(json.dumps(RESULTS))
    out = build_plan_report(PLAN, run_dir, tmp_path / "out", ReportMeta("QH-1", "t"), env={}, ai_final=ai, ai_dir=shots)
    assert 'src="img/S-03-2.png"' in out.read_text() and (tmp_path / "out" / "img" / "S-03-2.png").is_file()


def test_old_pages_without_ai_final_are_as_before(tmp_path):
    html = page(tmp_path, ai=None)
    assert "Hypothesis" not in html and "AI cost" not in html and 'data-tile="not-automated"' in html
    assert not (tmp_path / "out" / "counts.json").exists()


def test_part_two_of_a_split_run_shows_only_its_own_ai_rows():
    ai = {"rows": [AI["rows"][0], AI["rows"][3]], "summary": None, "cost_usd": 0}
    ids = [r["scenario"]["id"] for r in final_rows(PLAN, [], ai, part="2")]
    assert ids == ["S-02"]  # no catalog row, no limit row, no AI row of the other run


def test_part_one_keeps_its_catalog_and_limit_rows_but_not_the_other_runs_ai_rows():
    ai = {"rows": [AI["rows"][0], AI["rows"][3]], "summary": None, "cost_usd": 0}
    ids = [r["scenario"]["id"] for r in final_rows(PLAN, RESULTS, ai, part="1")]
    assert ids == ["S-01", "S-02", "S-05"]


def test_the_page_reads_the_part_from_the_environment(tmp_path):
    html = page(tmp_path, env={"QH_AI_PART": "2"})
    assert 'data-tile="identified">4<' in html and "Catalog one" not in html


def test_a_row_with_both_a_test_and_a_limit_is_reported_as_the_limit():
    plan = {"plan": {"scenarios": [dict(SC[0], limit={"kind": "data", "reason": "r"})]}}
    ai = {"rows": [{"id": "S-01", "status": "Skipped: Limitation to run with data", "how": "By hand (limit)"}]}
    row = final_rows(plan, RESULTS, ai)[0]
    assert row["status"].startswith("Skipped: Limitation") and row["how"] == "By hand (limit)"


def test_a_string_in_a_qa_thinking_list_is_one_item_not_characters(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["plan"]["qa_thinking"]["risks"] = "one risk"
    html = page(tmp_path, plan=plan)
    assert "<li>one risk</li>" in html and "<li>o</li>" not in html
