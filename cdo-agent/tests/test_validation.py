import json
import subprocess
from pathlib import Path

import pytest

from cdo_agent import validation


class FakeRun:
    def __init__(self, write_results=True, code=0, out="", timeout=False):
        self.write_results, self.code, self.out, self.timeout, self.calls = write_results, code, out, timeout, []

    def __call__(self, cmd, cwd=None, env=None, capture_output=True, text=True, timeout=None):
        self.calls.append({"cmd": cmd, "cwd": cwd, "env": env, "timeout": timeout})
        if self.timeout:
            raise subprocess.TimeoutExpired(cmd, timeout)
        if self.write_results and env and env.get("CANARY_OUT_DIR"):
            Path(env["CANARY_OUT_DIR"]).mkdir(parents=True, exist_ok=True)
            (Path(env["CANARY_OUT_DIR"]) / "results.json").write_text(json.dumps({"ticket_key": "MES-1234"}))
        if "post_validation.py" in " ".join(map(str, cmd)):
            results = Path(cmd[2])
            (results.parent / "jira_comment_preview.md").write_text("# Validation PASSED ✅\nAC table")
        return subprocess.CompletedProcess(cmd, self.code, stdout=self.out, stderr="")


def test_parse_check():
    assert validation.parse_check("frontend:tmp/checks/mes1234.py") == ("frontend", "tmp/checks/mes1234.py")
    assert validation.parse_check("backend:mes_1234_webhook") == ("backend", "mes_1234_webhook")
    for bad in ("", "frontend:", "playwright:x", "backend:../x", "frontend:/abs/path.py"):
        with pytest.raises(ValueError):
            validation.parse_check(bad)


def test_frontend_check_gets_the_target_in_canary_variables(tmp_path):
    run = FakeRun()
    r = validation.run_check("frontend:tmp/checks/a.py", canary_root=tmp_path, stage="preview",
                             base_url="https://x--preview.example.com", out_dir=tmp_path / "out",
                             mr_url="https://ci.example.com/mr/7", build="abc", timeout_s=60, run=run)
    c = run.calls[0]
    assert c["cmd"] == [str(tmp_path / ".venv/bin/python"), str(tmp_path / "tmp/checks/a.py")]
    assert c["cwd"] == str(tmp_path)
    assert c["env"]["CANARY_STAGE"] == "preview" and c["env"]["CANARY_BASE_URL"].startswith("https://x--")
    assert c["env"]["CANARY_OUT_DIR"] == str(tmp_path / "out") and c["env"]["CANARY_BUILD"] == "abc"
    assert r.ok and r.results == tmp_path / "out" / "results.json"


def test_backend_check_runs_as_a_module_from_the_api_canary(tmp_path):
    run = FakeRun()
    validation.run_check("backend:mes_1234_webhook", canary_root=tmp_path, stage="staging", base_url="",
                         out_dir=tmp_path / "out", mr_url="", build="", timeout_s=60, run=run)
    c = run.calls[0]
    assert c["cmd"] == [str(tmp_path / ".venv/bin/python"), "-m", "checks.mes_1234_webhook"]
    assert c["cwd"] == str(tmp_path / "Backend_Test")


def test_failures_are_never_ok(tmp_path):
    for run in (FakeRun(code=1), FakeRun(write_results=False), FakeRun(timeout=True)):
        r = validation.run_check("backend:x", canary_root=tmp_path, stage="staging", base_url="",
                                 out_dir=tmp_path / f"o{id(run)}", mr_url="", build="", timeout_s=1, run=run)
        assert not r.ok
    r = validation.run_check("backend:x", canary_root=tmp_path, stage="staging", base_url="",
                             out_dir=tmp_path / "t", mr_url="", build="", timeout_s=1, run=FakeRun(timeout=True))
    assert "timed out" in r.tail


def test_draft_report_returns_the_preview_and_verdict(tmp_path):
    results = tmp_path / "staging" / "20261006-120000" / "results.json"
    results.parent.mkdir(parents=True)
    results.write_text("{}")
    text, verdict = validation.draft_report(results, canary_root=tmp_path, run=FakeRun())
    assert verdict == "Validation PASSED ✅" and "AC table" in text


def test_post_report_writes_the_approval_line_then_posts(tmp_path):
    results = tmp_path / "staging" / "20261006-120000" / "results.json"
    results.parent.mkdir(parents=True)
    results.write_text("{}")
    run = FakeRun(out="Posted Validation PASSED ✅ to MES-1234: https://jira.example/browse/MES-1234?focusedCommentId=42\n")
    url = validation.post_report(results, ticket="MES-1234", stage="staging", approved_text="approve",
                                 today="2026-10-06", canary_root=tmp_path, run=run)
    progress = (tmp_path / "staging" / "progress.md").read_text()
    assert 'APPROVED-POST MES-1234 staging 20261006-120000 -- user said "approve" (2026-10-06)' in progress
    assert run.calls[-1]["cmd"][-1] == "--post"
    assert url == "https://jira.example/browse/MES-1234?focusedCommentId=42"


def test_post_report_raises_when_the_tool_refuses(tmp_path):
    results = tmp_path / "staging" / "r" / "results.json"
    results.parent.mkdir(parents=True)
    results.write_text("{}")
    with pytest.raises(RuntimeError, match="post_validation"):
        validation.post_report(results, ticket="MES-1", stage="staging", approved_text="approve", today="2026-10-06",
                               canary_root=tmp_path, run=FakeRun(code=2, out="Cannot post"))


# --- fix round 1 ---------------------------------------------------------------------------------------------

def _results(tmp_path):
    results = tmp_path / "staging" / "20261006-120000" / "results.json"
    results.parent.mkdir(parents=True)
    results.write_text("{}")
    return results


def test_a_stale_results_json_does_not_count_as_this_run(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "results.json").write_text("{}")
    r = validation.run_check("backend:x", canary_root=tmp_path, stage="staging", base_url="", out_dir=out,
                             mr_url="", build="", timeout_s=60, run=FakeRun(write_results=False))
    assert not r.ok


def test_run_check_creates_the_out_dir(tmp_path):
    seen = {}

    def run(cmd, cwd=None, env=None, **kw):
        seen["exists"] = Path(env["CANARY_OUT_DIR"]).is_dir()
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    validation.run_check("backend:x", canary_root=tmp_path, stage="staging", base_url="",
                         out_dir=tmp_path / "a" / "b", mr_url="", build="", timeout_s=60, run=run)
    assert seen["exists"]


def test_auto_post_approval_line_names_the_setting_not_the_person():
    line = validation.approval_line("MES-1", "staging", "20261006-120000", "", "2026-10-06", setting="just_tell_me")
    assert line == "APPROVED-POST MES-1 staging 20261006-120000 -- setting just_tell_me (2026-10-06)"
    human = validation.approval_line("MES-1", "staging", "r", "approve", "2026-10-06")
    assert human == 'APPROVED-POST MES-1 staging r -- user said "approve" (2026-10-06)'


def test_post_report_with_a_setting_writes_the_setting_line(tmp_path):
    results = _results(tmp_path)
    validation.post_report(results, ticket="MES-1", stage="staging", approved_text="", setting="ask_when_unsure",
                           today="2026-10-06", canary_root=tmp_path, run=FakeRun())
    assert "-- setting ask_when_unsure (2026-10-06)" in (tmp_path / "staging" / "progress.md").read_text()


def test_post_report_refuses_empty_approval_words(tmp_path):
    results = _results(tmp_path)
    run = FakeRun()
    for words in ("", "   "):
        with pytest.raises(ValueError):
            validation.post_report(results, ticket="MES-1", stage="staging", approved_text=words, today="2026-10-06",
                                   canary_root=tmp_path, run=run)
    assert run.calls == [] and not (tmp_path / "staging" / "progress.md").exists()


def test_post_report_timeout_says_the_outcome_is_unknown(tmp_path):
    results = _results(tmp_path)
    with pytest.raises(RuntimeError, match="unknown.*Jira"):
        validation.post_report(results, ticket="MES-1", stage="staging", approved_text="approve", today="2026-10-06",
                               canary_root=tmp_path, run=FakeRun(timeout=True))


def test_draft_report_errors_include_stderr_and_wrap_timeouts(tmp_path):
    results = _results(tmp_path)

    def failing(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Traceback: boom")

    with pytest.raises(RuntimeError, match="boom"):
        validation.draft_report(results, canary_root=tmp_path, run=failing)
    with pytest.raises(RuntimeError, match="timed out"):
        validation.draft_report(results, canary_root=tmp_path, run=FakeRun(timeout=True))


def test_draft_report_verdict_drops_the_heading_marks(tmp_path):
    results = tmp_path / "staging" / "20261006-120000" / "results.json"
    results.parent.mkdir(parents=True)
    results.write_text("{}")

    def run(cmd, **kw):
        (results.parent / "jira_comment_preview.md").write_text("## Validation PARTIAL ⚠️\nrows")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    assert validation.draft_report(results, canary_root=tmp_path, run=run)[1] == "Validation PARTIAL ⚠️"


def test_stage_oneoff_copies_the_approved_script_into_the_canary_and_returns_its_spec(tmp_path):
    import hashlib
    script = tmp_path / "state" / "check.py"
    script.parent.mkdir()
    script.write_text("print('hi')\n")
    sha = hashlib.sha256(script.read_bytes()).hexdigest()
    canary = tmp_path / "canary"
    spec = validation.stage_oneoff(script, sha, canary_root=canary, task_id="T-20261007-1")
    assert spec == f"frontend:tmp-artifacts/cdo-tasks/T-20261007-1/check_{sha[:12]}.py"
    assert validation.parse_check(spec) == ("frontend", spec.split(":", 1)[1])
    assert (canary / spec.split(":", 1)[1]).read_text() == "print('hi')\n"


def test_stage_oneoff_refuses_a_changed_script_or_a_bad_task_id(tmp_path):
    import hashlib
    script = tmp_path / "check.py"
    script.write_text("print('hi')\n")
    sha = hashlib.sha256(script.read_bytes()).hexdigest()
    script.write_text("print('something else')\n")
    with pytest.raises(ValueError, match="changed"):
        validation.stage_oneoff(script, sha, canary_root=tmp_path / "canary", task_id="T-20261007-1")
    script.write_text("print('hi')\n")
    with pytest.raises(ValueError, match="task id"):
        validation.stage_oneoff(script, sha, canary_root=tmp_path / "canary", task_id="../x")
    assert not (tmp_path / "canary").exists()
