"""Unit tests for validation_report.py -- the results.json data model shared
by UI (Storefront/Overview/Settings Hub) and backend validation runs."""

import json
from pathlib import Path

import pytest

from frontend_test.validation_report import (
    DISCLAIMER,
    FAIL,
    PARTIAL,
    PASS,
    AcResult,
    Evidence,
    Finding,
    ProbeResult,
    Scenario,
    ValidationReport,
)


def _finding(**overrides):
    fields = dict(
        severity="ux",
        title="Edit and Delete are hidden on laptops",
        where="Connect number table",
        steps=["Open an agent", "Use a 1440px window"],
        expected="Actions visible",
        actual="Actions off-screen",
        why="Admins can't edit numbers",
        fix="Pin the Actions column",
        evidence=[Evidence(path="shots/f1.png", caption="annotated")],
    )
    fields.update(overrides)
    return Finding(**fields)


def _report(statuses=(PASS,), **overrides):
    fields = dict(
        ticket_key="MES-3535",
        ticket_title="WhatsApp audio with caption",
        stage="staging",
        app="storefront",
        build="abc1234",
        tested_on="Google Chrome 154",
        date="2026-10-05",
        acs=[AcResult(ac_id=f"AC{i + 1}", title="t", status=s, actual="a", steps=["s"], expected="e")
             for i, s in enumerate(statuses)],
    )
    fields.update(overrides)
    return ValidationReport(**fields)


def test_verdict_is_pass_when_every_ac_passes():
    assert _report((PASS, PASS)).verdict == PASS


def test_verdict_is_fail_when_any_ac_fails_even_with_partials():
    assert _report((PASS, PARTIAL, FAIL)).verdict == FAIL


def test_verdict_is_partial_when_nothing_failed_but_something_was_partial():
    assert _report((PASS, PARTIAL)).verdict == PARTIAL


def test_report_without_acs_is_rejected():
    with pytest.raises(ValueError, match="at least one acceptance criterion"):
        _report(statuses=())


@pytest.mark.parametrize(
    "statuses, line",
    [((PASS,), "Validation PASSED ✅"), ((FAIL,), "Validation FAILED ❌"), ((PARTIAL,), "Validation PARTIAL ⚠️")],
)
def test_verdict_line(statuses, line):
    assert _report(statuses).verdict_line == line


def test_footer_names_the_frontend_tool_for_ui_apps():
    for app in ("storefront", "overview", "settings_hub"):
        assert _report(app=app).footer_line == "🤖 Verified via messaging-frontend-canary-dev-qa-test"


def test_footer_names_the_api_tool_for_backend():
    assert _report(app="backend", tested_on="API").footer_line == "🤖 Verified via Backend_Test-dev-qa-test"


def test_disclaimer_says_automation_and_ai_not_a_person():
    assert "automated tests with AI assistance, not by a person" in DISCLAIMER
    assert "human check" in DISCLAIMER


@pytest.mark.parametrize("field", ["title", "where", "expected", "actual", "why", "fix"])
def test_finding_missing_a_detail_field_is_rejected(field):
    with pytest.raises(ValueError, match=field):
        _finding(**{field: "  "})


def test_finding_without_steps_is_rejected():
    with pytest.raises(ValueError, match="steps"):
        _finding(steps=[])


def test_unknown_values_are_rejected():
    with pytest.raises(ValueError, match="stage"):
        _report(stage="prod")
    with pytest.raises(ValueError, match="app"):
        _report(app="mobile")
    with pytest.raises(ValueError, match="status"):
        AcResult(ac_id="AC1", title="t", status="ok", actual="a")
    with pytest.raises(ValueError, match="severity"):
        _finding(severity="critical-ish")


def test_save_and_load_round_trip(tmp_path: Path):
    report = _report(
        (PASS, PARTIAL),
        findings=[_finding()],
        probes=[ProbeResult(title="Double-click Save", status=PASS, detail="one request")],
        videos=[Evidence(path="run.webm", kind="video")],
        mr_url="https://ci.example.com/x/-/merge_requests/1",
    )
    path = tmp_path / "results.json"
    report.save(path)
    assert json.loads(path.read_text())["ticket_key"] == "MES-3535"
    assert ValidationReport.load(path) == report


def test_relative_evidence_paths_resolve_against_the_results_file(tmp_path: Path):
    report = _report(findings=[_finding()])
    report.save(tmp_path / "results.json")
    loaded = ValidationReport.load(tmp_path / "results.json")
    assert loaded.resolve(loaded.findings[0].evidence[0].path) == str(tmp_path / "shots/f1.png")
    assert loaded.resolve("/abs/x.png") == "/abs/x.png"


def test_backend_results_written_by_messaging_api_canary_load_here():
    fixture = Path(__file__).parent / "fixtures" / "backend_results.json"
    report = ValidationReport.load(fixture)
    assert report.app == "backend"
    assert report.footer_line == "🤖 Verified via Backend_Test-dev-qa-test"
    assert report.acs[0].evidence[0].kind == "text"


@pytest.mark.parametrize("field", ["ac_id", "title", "actual"])
def test_ac_with_a_blank_field_is_rejected_before_anything_is_uploaded(field):
    fields = dict(ac_id="AC1", title="t", status=PASS, actual="a")
    fields[field] = " "
    with pytest.raises(ValueError, match=field):
        AcResult(**fields)


def test_text_evidence_needs_its_text_and_file_evidence_needs_a_path():
    with pytest.raises(ValueError, match="text"):
        Evidence(kind="text", caption="payload", text="")
    with pytest.raises(ValueError, match="path"):
        Evidence(kind="image", path="")


def test_probe_with_a_blank_field_is_rejected():
    with pytest.raises(ValueError, match="detail"):
        ProbeResult(title="x", status=PASS, detail="")


def test_failed_ac_without_steps_or_expected_is_rejected():
    with pytest.raises(ValueError, match="steps to reproduce"):
        AcResult(ac_id="AC1", title="t", status=FAIL, actual="a")
    with pytest.raises(ValueError, match="expected"):
        AcResult(ac_id="AC1", title="t", status=FAIL, actual="a", steps=["s"])


def _scenario(**overrides):
    fields = dict(number="1", title="Send audio with a caption", data="conversation 100001",
                  before="Caption is lost", after="Caption is delivered", status=PASS)
    fields.update(overrides)
    return Scenario(**fields)


def _failed_scenario(**overrides):
    fields = dict(status=FAIL, why="The caption is dropped", steps=["Open conversation 100001", "Send audio"],
                  expected="Caption delivered")
    fields.update(overrides)
    return _scenario(**fields)


def _scenario_report(**overrides):
    fields = dict(ticket_key="MES-000", ticket_title="Dummy ticket", stage="preview", app="storefront",
                  build="abc1234", tested_on="Chrome", date="2026-10-16",
                  acs=[AcResult(ac_id="AC1", title="Caption sent", status=FAIL, actual="No caption",
                                steps=["Send audio"], expected="Caption sent")],
                  scenarios=[_failed_scenario()])
    fields.update(overrides)
    return ValidationReport(**fields)


def test_scenario_fields_can_be_given_as_dicts():
    report = _scenario_report(scenarios=[dict(number="1", title="t", data="n/a", before="b", after="a", status=PASS,
                                              evidence=[dict(path="s1.png")])])
    assert isinstance(report.scenarios[0], Scenario)
    assert isinstance(report.scenarios[0].evidence[0], Evidence)


@pytest.mark.parametrize("field", ["title", "before", "after"])
def test_scenario_with_a_blank_field_is_rejected(field):
    with pytest.raises(ValueError, match=field):
        _scenario(**{field: "  "})


@pytest.mark.parametrize("missing", [dict(steps=[]), dict(expected=""), dict(why="")])
def test_failed_scenario_without_steps_expected_or_why_is_rejected(missing):
    with pytest.raises(ValueError, match="failed scenario"):
        _failed_scenario(**missing)


def test_headings_default_per_stage_and_can_be_overridden():
    assert (_scenario_report(stage="preview").before_heading, _scenario_report(stage="preview").after_heading) == ("Staging main", "MR preview")
    assert (_scenario_report(stage="staging").before_heading, _scenario_report(stage="staging").after_heading) == ("Before merge", "After merge")
    assert (_scenario_report(stage="local").before_heading, _scenario_report(stage="local").after_heading) == ("Current code", "With the fix")
    custom = _scenario_report(before_label="Old build", after_label="New build")
    assert (custom.before_heading, custom.after_heading) == ("Old build", "New build")


def test_title_line_extends_the_verdict_line():
    report = _scenario_report()
    assert report.title_line == "Validation FAILED ❌: MR preview vs Staging main (build abc1234)"
    assert report.title_line.startswith(report.verdict_line)


def test_failed_scenario_fails_the_verdict_even_when_every_ac_passes():
    report = _scenario_report(acs=[AcResult(ac_id="AC1", title="t", status=PASS, actual="ok")])
    assert report.scenarios[0].status == FAIL
    assert report.verdict == FAIL
    assert report.title_line.startswith("Validation FAILED ❌")


def test_partial_scenario_makes_a_passing_report_partial():
    report = _scenario_report(acs=[AcResult(ac_id="AC1", title="t", status=PASS, actual="ok")])
    report.scenarios = [Scenario(number="1", title="t", data="n/a", before="b", after="a", status=PARTIAL)]
    assert report.verdict == PARTIAL


def test_scenarios_survive_a_save_and_load(tmp_path: Path):
    report = _scenario_report(summary="One scenario fails", what_changed="Dev fixed X", next_step="Fix and retest",
                              before_label="Old", after_label="New",
                              acs=[AcResult(ac_id="AC1", title="t", status=PASS, actual="ok", note="1 of 1")])
    report.scenarios[0].evidence = [Evidence(path="s1.png", caption="shot")]
    report.save(tmp_path / "results.json")
    loaded = ValidationReport.load(tmp_path / "results.json")
    assert loaded == report
    assert loaded.scenarios[0].evidence[0].caption == "shot"
    assert loaded.acs[0].note == "1 of 1"


def test_results_without_the_new_fields_still_load():
    data = _scenario_report().to_dict()
    for key in ("summary", "what_changed", "next_step", "before_label", "after_label", "scenarios"):
        data.pop(key)
    assert ValidationReport(**data).scenarios == []


def test_blocked_status_is_accepted_and_never_reads_as_pass():
    from frontend_test.validation_report import BLOCKED
    ac = AcResult(ac_id="AC1", title="t", status=BLOCKED, actual="BLOCKED, setup did not reach Numbers: timeout")
    assert ac.status == "blocked"
    assert _report((BLOCKED, BLOCKED)).verdict == BLOCKED
    assert _report((BLOCKED, BLOCKED)).verdict_line == "Validation BLOCKED ⛔"
    assert _report((PASS, BLOCKED)).verdict == PARTIAL
    assert _report((BLOCKED, FAIL)).verdict == FAIL


def test_blocked_ac_is_shown_as_blocked_in_the_jira_report(tmp_path):
    from frontend_test.jira_report import build_report_adf, render_markdown
    from frontend_test.validation_report import BLOCKED
    report = _report((PASS, BLOCKED))
    md = render_markdown(report)
    assert "⛔" in md and "BLOCKED" in md
    assert "⛔" in str(build_report_adf(report, {}))
