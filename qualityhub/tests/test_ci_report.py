"""The qualityhub-run CI job builds the QualityHub report from its own history folder."""

import json

from ondemand.ci_report import main


def make_history(tmp_path):
    history = tmp_path / "history"
    (history / "R1").mkdir(parents=True)
    (history / "index.json").write_text(json.dumps([{"run_id": "R1", "recorded_at": "2026-11-03T10:00:00+00:00"}]))
    (history / "R1" / "results.json").write_text(json.dumps([
        {"set_label": "wa", "scenario_name": "send_whatsapp_keypad", "passed": True, "skipped": False}]))
    return history


def test_builds_the_report_for_the_newest_run(tmp_path, monkeypatch):
    history = tmp_path / "history"
    (history / "R2").mkdir(parents=True)
    (history / "index.json").write_text(json.dumps([
        {"run_id": "R1", "recorded_at": "2026-11-03T10:00:00+00:00"},
        {"run_id": "R2", "recorded_at": "2026-11-03T11:00:00+00:00", "duration_seconds": 90},
    ]))
    (history / "R2" / "results.json").write_text(json.dumps([
        {"set_label": "wa", "scenario_name": "send_whatsapp_keypad", "passed": True, "skipped": False}]))
    monkeypatch.setenv("QH_REQUEST_ID", "QH-1007")
    monkeypatch.setenv("QH_TITLE", "Full non-regression - Messaging · Staging")

    assert main([str(history)]) == 0

    page = (history / "R2" / "report" / "index.html").read_text()
    assert "QH-1007" in page and "Full non-regression - Messaging" in page and "send_whatsapp_keypad" in page


def test_no_run_is_not_an_error(tmp_path):
    assert main([str(tmp_path / "missing")]) == 0


def test_validate_run_builds_the_plan_page_in_place_of_the_report(tmp_path, monkeypatch):
    history = make_history(tmp_path)
    (tmp_path / "plan.json").write_text(json.dumps({"ticket": "MES-000", "plan": {"scenarios": []}}))
    monkeypatch.setenv("QH_PLAN_JOB", "700")
    main([str(history), str(tmp_path / "plan.json")])
    page = next(history.glob("*/report/index.html")).read_text()
    assert "<dl class=\"report-meta\">" in page


def test_validate_run_without_the_plan_file_says_so(tmp_path, monkeypatch):
    history = make_history(tmp_path)
    monkeypatch.setenv("QH_PLAN_JOB", "700")
    main([str(history), str(tmp_path / "missing.json")])
    assert "could not be loaded" in next(history.glob("*/report/index.html")).read_text()


AI_PLAN = {"ticket": "MES-000", "plan": {"scenarios": [
    {"id": "S-01", "category": "edge", "title": "Emoji", "priority": "P1", "catalog_id": None}]}}
AI_FINAL = {"rows": [{"id": "S-01", "title": "Emoji", "priority": "P1", "status": "Passed", "how": "AI-written test"}],
            "summary": None, "cost_usd": 0.5}


def ai_files(tmp_path):
    (tmp_path / "plan.json").write_text(json.dumps(AI_PLAN))
    out = tmp_path / "ai-out"
    out.mkdir()
    (out / "ai_final.json").write_text(json.dumps(AI_FINAL))
    return tmp_path / "plan.json", out / "ai_final.json"


def test_validate_run_with_ai_results_builds_the_ai_page_and_counts(tmp_path, monkeypatch):
    history = make_history(tmp_path)
    plan, ai = ai_files(tmp_path)
    monkeypatch.setenv("QH_PLAN_JOB", "700")
    assert main([str(history), str(plan), str(ai)]) == 0
    folder = next(history.glob("*/report"))
    assert "AI cost: $0.50 of $9.00" in (folder / "index.html").read_text()
    assert json.loads((folder / "counts.json").read_text())["passed"] == 1


def test_a_run_with_only_ai_tests_still_gets_a_recorded_run_and_report(tmp_path, monkeypatch):
    history = tmp_path / "history"
    plan, ai = ai_files(tmp_path)
    monkeypatch.setenv("QH_PLAN_JOB", "700")
    monkeypatch.setenv("QH_REQUEST_ID", "QH-9")
    assert main([str(history), str(plan), str(ai)]) == 0
    index = json.loads((history / "index.json").read_text())
    assert len(index) == 1 and index[0]["total"] == 0 and index[0]["recorded_at"]
    assert (history / index[0]["run_id"] / "report" / "index.html").is_file()


def test_no_ai_results_and_no_canary_run_builds_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("QH_PLAN_JOB", "700")
    assert main([str(tmp_path / "history"), str(tmp_path / "plan.json"), str(tmp_path / "none.json")]) == 0
    assert not (tmp_path / "history").exists()


def missing_verdict_files(tmp_path, results=None):
    plan = {"ticket": "MES-000", "plan": {"scenarios": [
        {"id": "S-01", "category": "edge", "title": "Emoji", "priority": "P1", "catalog_id": None},
        {"id": "S-02", "category": "edge", "title": "Long", "priority": "P2", "catalog_id": None},
        {"id": "S-03", "category": "edge", "title": "Catalog", "priority": "P2", "test": "tests/a_live.py"}]}}
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    out = tmp_path / "ai-out"
    out.mkdir()
    (out / "cost.json").write_text(json.dumps({"cap_usd": 9, "entries": [{"stage": "plan", "usd": 0.4}, {"stage": "generate", "usd": 0.6}]}))
    if results:
        (out / "run").mkdir()
        (out / "run" / "ai_results.json").write_text(json.dumps(results))  # the test run's folder; cost.json stays in out
    gen = tmp_path / "generate.json"
    gen.write_text("[]")
    return tmp_path / "plan.json", out / "ai_final.json", gen


def test_a_missing_verdict_file_still_builds_the_page_with_every_ai_row_unclear(tmp_path, monkeypatch):
    history = make_history(tmp_path)
    plan, ai, gen = missing_verdict_files(tmp_path, results=[{"id": "S-02", "status": "Passed", "how": "AI-written test"}])
    monkeypatch.setenv("QH_PLAN_JOB", "700")
    assert main([str(history), str(plan), str(ai), str(gen)]) == 0
    folder = next(history.glob("*/report"))
    page = (folder / "index.html").read_text()
    assert "Unclear, needs a look" in page and "AI verdict step did not finish" in page and "Emoji" in page
    assert "AI cost: $1.00 of $9.00" in page
    counts = json.loads((folder / "counts.json").read_text())
    assert counts["total"] == 3 and counts["passed"] == 1


def test_no_verdict_and_no_generate_file_is_as_before(tmp_path, monkeypatch):
    history = make_history(tmp_path)
    plan, ai, gen = missing_verdict_files(tmp_path)
    gen.unlink()
    monkeypatch.setenv("QH_PLAN_JOB", "700")
    main([str(history), str(plan), str(ai), str(gen)])
    assert not (next(history.glob("*/report")) / "counts.json").exists()
