"""The one local entry point for the AI validate flow: stage order, the key kept from pytest, results.json."""
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from frontend_test.validation_report import ValidationReport
from ticket_ci import ai_flow, ai_validate

ROOT = Path(__file__).resolve().parents[2]
CI_TEXT = (ROOT / ".gitlab-ci.yml").read_text()

PLAN = {"ticket": "MES-000", "summary": "dummy change", "tests": ["tests/test_a_live.py"],
        "plan": {"scenarios": [
            {"id": "S-01", "title": "Catalog row", "priority": "P1", "test": "tests/test_a_live.py", "catalog_id": "c1"},
            {"id": "S-02", "title": "Written row", "priority": "P2"}]}}


class FakeProc:
    def __init__(self, hangs=False):
        self.hangs, self.killed, self.waited = hangs, False, None

    def wait(self, timeout=None):
        self.waited = self.waited or timeout
        if self.hangs and not self.killed:
            raise subprocess.TimeoutExpired("agent", timeout)
        return 0

    def kill(self):
        self.killed = True


class Fake:
    """Stands in for every subprocess and for the plan stage; records calls in order."""

    def __init__(self, tmp_path, plan=PLAN, junit="pass", ai_rows=(), generated=True, hangs=False, generate_cost=True, rcs=None):
        self.calls, self.envs, self.procs, self.rcs = [], {}, [], rcs or {}
        self.tmp, self.plan, self.junit, self.ai_rows = tmp_path, plan, junit, list(ai_rows)
        self.generated, self.hangs, self.generate_cost = generated, hangs, generate_cost

    def plan_stage(self, env, out):
        self.calls.append("plan")
        self.envs["plan"] = dict(env)
        Path(out).mkdir(parents=True, exist_ok=True)
        (Path(out) / "plan.json").write_text(json.dumps(self.plan))
        (Path(out) / "cost.json").write_text('{"entries": []}')
        return self.plan

    def run(self, cmd, env, cwd):
        text = " ".join(map(str, cmd))
        kind = next(k for k in ("qh_generate", "pytest", "ai_verdict", "ci_report", "plan_report") if k in str(cmd[2]))
        self.calls.append(kind)
        self.envs[kind] = dict(env)
        self.envs[kind + ":cmd"] = text
        out = Path(env["CANARY_OUT_DIR"])
        if kind == "qh_generate":
            ai = out / "qh-ai"
            ai.mkdir(parents=True, exist_ok=True)
            (ai / "generate.json").write_text("[]")
            if self.generate_cost:
                (ai / "cost.json").write_text('{"entries": [{"stage": "generate"}]}')
            if self.generated:
                (ai / "generated").mkdir(exist_ok=True)
                (ai / "generated" / "S-02.py").write_text("")
        if kind == "pytest":
            case = {"pass": "", "fail": "<failure message='x'/>", "skip": "<skipped/>"}[self.junit]
            (out.parent / "pytest-junit.xml").write_text(  # --junitxml lives next to the control files
                f'<testsuites><testsuite><testcase classname="tests.test_a_live" name="test_x">{case}</testcase>'
                "</testsuite></testsuites>")
        if kind == "ai_verdict":
            (out / "ai_final.json").write_text(json.dumps({"rows": self.ai_rows}))
        return self.rcs.get(kind, 0)

    def start(self, cmd, env, cwd):
        self.calls.append("browser_agent")
        self.envs["browser_agent"] = dict(env)
        self.envs["browser_agent:cmd"] = " ".join(map(str, cmd))
        proc = FakeProc(self.hangs)
        self.procs.append(proc)
        return proc

    def deps(self):
        return ai_validate.Deps(plan_stage=self.plan_stage, run=self.run, start=self.start)


@pytest.fixture(autouse=True)
def fixed_port(monkeypatch):
    monkeypatch.setattr(ai_validate, "_free_port", lambda: "9333")


ENV = {"ANTHROPIC_API_KEY": "k", "QA_LLM_API_KEY": "k2", "GITLAB_TOKEN": "g", "GITLAB_READ_TOKEN": "keep", "PATH": "/bin"}


def go(tmp_path, fake=None, env=ENV, **kw):
    fake = fake or Fake(tmp_path)
    code = ai_validate.run("MES-000", tmp_path / "out", env=env, deps=fake.deps(), **kw)
    return code, fake


def test_the_strip_list_equals_the_one_in_the_ci_validate_branch():
    line = next(l for l in CI_TEXT.splitlines() if "python -m pytest $QH_TESTS $AI_TEST" in l)
    assert set(re.findall(r"\b([A-Z_]+)=(?=\s)", line)) == set(ai_flow.STRIP_ENV)


def test_pytest_env_empties_the_secrets_and_keeps_the_stop_plugin_variables():
    env = ai_flow.pytest_env({**ENV, "QH_REQUEST_ID": "r", "JIRA_API_TOKEN": "j"})
    assert all(env[k] == "" for k in ai_flow.STRIP_ENV)
    assert {"SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SLACK_TOKEN"} <= set(ai_flow.STRIP_ENV)
    assert env["GITLAB_READ_TOKEN"] == "keep" and env["QH_REQUEST_ID"] == "r" and env["PATH"] == "/bin"


def test_a_dotenv_file_cannot_bring_the_stripped_keys_back(tmp_path, monkeypatch):
    from dotenv import load_dotenv

    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=real\nSLACK_BOT_TOKEN=real\n")
    for k, v in ai_flow.pytest_env({}).items():
        monkeypatch.setenv(k, v)
    load_dotenv(tmp_path / ".env")  # what tests/conftest.py and tests/ai_scenarios_check.py do
    assert os.environ["ANTHROPIC_API_KEY"] == "" and os.environ["SLACK_BOT_TOKEN"] == ""


def test_stages_run_in_the_ci_order(tmp_path):
    code, fake = go(tmp_path)
    assert code == 0
    assert fake.calls == ["plan", "qh_generate", "browser_agent", "pytest", "ai_verdict", "ci_report"]


def test_the_plan_stage_gets_the_ref_as_qh_validate(tmp_path):
    _, fake = go(tmp_path)
    assert fake.envs["plan"]["QH_VALIDATE"] == "MES-000"


def test_only_generate_agent_and_verdict_get_the_key(tmp_path):
    _, fake = go(tmp_path)
    for kind in ("qh_generate", "browser_agent", "ai_verdict"):
        assert fake.envs[kind]["ANTHROPIC_API_KEY"] == "k", kind
    for kind in ("pytest", "ci_report"):
        env = fake.envs[kind]
        assert all(env[k] == "" for k in ai_flow.STRIP_ENV), kind
    assert fake.envs["pytest"]["GITLAB_READ_TOKEN"] == "keep"


def test_pytest_gets_the_same_variables_as_ci(tmp_path):
    _, fake = go(tmp_path, base_url="https://app.example.com")
    env, out = fake.envs["pytest"], tmp_path / "out"
    assert env["QH_GENERATED_DIR"] == str(out / "qh-ai" / "generated")
    assert env["QH_TAKEOVER_DIR"] == str(out / "qh-ai" / "takeover") and env["QH_CDP_PORT"] == "9333"
    assert env["QH_PLAN_FILE"] == str(out / "plan.json") and env["CANARY_BASE_URL"] == "https://app.example.com"
    assert env["PYTHONPATH"].endswith("qualityhub/src")
    cmd = fake.envs["pytest:cmd"]
    assert "-m pytest tests/test_a_live.py" in cmd and "-p ondemand.stop_plugin" in cmd
    assert cmd.index("tests/test_a_live.py") < cmd.index("tests/ai_scenarios_check.py")


def test_pytest_writes_into_its_own_run_folder_and_control_files_stay_outside(tmp_path):
    _, fake = go(tmp_path)
    out = tmp_path / "out"
    assert fake.envs["pytest"]["CANARY_OUT_DIR"] == str(out / "run")
    assert fake.envs["browser_agent"]["CANARY_OUT_DIR"] == str(out)
    assert fake.envs["ai_verdict"]["CANARY_OUT_DIR"] == str(out)
    for control in ("plan.json", "cost.json", "qh-ai"):
        assert not str(out / control).startswith(str(out / "run")), control
    assert fake.envs["pytest"]["QH_PLAN_FILE"] == str(out / "plan.json")


def test_a_free_local_port_is_picked_by_default():
    port = int(ai_validate_real_port())
    assert 1024 <= port <= 65535


def ai_validate_real_port():
    import importlib
    return importlib.reload(ai_validate)._free_port()


def test_a_non_staging_base_url_is_blocked_before_any_stage_and_never_recorded_as_tested_on(tmp_path):
    code, fake = go(tmp_path, base_url="https://preview.example.test")
    assert code == 1 and fake.calls == []
    report = _results(tmp_path)
    assert report.verdict == "blocked" and "only staging is supported by the AI runner" in report.acs[0].actual
    assert "preview.example.test" not in report.tested_on


def test_a_staging_base_url_is_accepted(tmp_path):
    code, fake = go(tmp_path, base_url="https://app.example.com")
    assert code == 0 and "plan" in fake.calls


def test_rows_written_but_never_run_make_the_report_blocked(tmp_path, monkeypatch):
    from ticket_ci import ai_verdict
    plan = {"ticket": "MES-000", "plan": {"scenarios": [{"id": "S-02", "title": "Written row", "priority": "P2"}]}}
    out = tmp_path / "out"

    class Real(Fake):
        def run(self, cmd, env, cwd):
            if "ai_verdict" in str(cmd[2]):
                self.calls.append("ai_verdict")
                (out / "qh-ai").mkdir(parents=True, exist_ok=True)
                (out / "qh-ai" / "generate.json").write_text(json.dumps([{"id": "S-02", "status": "written"}]))
                ai_verdict.main([str(out), str(out / "plan.json"), str(out / "qh-ai" / "generate.json")], env={})
                return 0
            return super().run(cmd, env, cwd)

    go(tmp_path, fake=Real(tmp_path, plan=plan, generated=False, generate_cost=False))
    report = _results(tmp_path)
    assert report.verdict == "blocked" and report.acs[0].ac_id == "S-02"


def test_the_ai_check_is_added_only_when_tests_were_written(tmp_path):
    _, fake = go(tmp_path, fake=Fake(tmp_path, generated=False))
    assert "ai_scenarios_check" not in fake.envs["pytest:cmd"]


def test_no_pytest_run_when_there_are_no_catalog_tests_and_no_written_tests(tmp_path):
    plan = {**PLAN, "tests": []}
    _, fake = go(tmp_path, fake=Fake(tmp_path, plan=plan, generated=False))
    assert "pytest" not in fake.calls


def test_the_agent_is_started_with_the_ci_arguments_before_pytest(tmp_path):
    _, fake = go(tmp_path)
    cmd = fake.envs["browser_agent:cmd"]
    out = tmp_path / "out"
    assert f"--watch {out / 'qh-ai' / 'takeover'} --cdp 9333 --plan {out / 'plan.json'} --out {out}" in cmd


def test_stop_is_written_after_pytest_and_the_agent_wait_is_bounded(tmp_path):
    _, fake = go(tmp_path, fake=Fake(tmp_path, hangs=True))
    assert (tmp_path / "out" / "qh-ai" / "takeover" / "STOP").is_file()
    proc = fake.procs[0]
    assert proc.waited == 360 and proc.killed


def test_generate_cost_is_copied_to_where_the_verdict_reads_it(tmp_path):
    go(tmp_path)
    assert "generate" in (tmp_path / "out" / "cost.json").read_text()


def test_the_plan_cost_stays_when_generate_wrote_none(tmp_path):
    go(tmp_path, fake=Fake(tmp_path, generate_cost=False))
    assert (tmp_path / "out" / "cost.json").read_text() == '{"entries": []}'


def test_dry_plan_stops_after_the_plan_stage(tmp_path):
    code, fake = go(tmp_path, dry_plan=True)
    assert code == 0 and fake.calls == ["plan", "plan_report"]
    assert not (tmp_path / "out" / "results.json").exists()


def test_a_failed_plan_writes_a_blocked_result_and_runs_nothing_else(tmp_path):
    plan = {"error": "Planning failed: dummy"}
    code, fake = go(tmp_path, fake=Fake(tmp_path, plan=plan))
    assert code == 1 and fake.calls == ["plan"]
    report = ValidationReport.load(tmp_path / "out" / "results.json")
    assert report.verdict == "blocked" and "Planning failed" in report.acs[0].actual


def _results(tmp_path):
    return ValidationReport.load(tmp_path / "out" / "results.json")


def test_results_json_is_a_validation_report_with_the_run_context(tmp_path):
    env = {**ENV, "CANARY_STAGE": "preview", "CANARY_BUILD": "abc123"}
    go(tmp_path, env=env, mr_url="https://ci.example.com/g/p/-/merge_requests/1")
    report = _results(tmp_path)
    assert (report.ticket_key, report.stage, report.build, report.app) == ("MES-000", "preview", "abc123", "storefront")
    assert report.mr_url == "https://ci.example.com/g/p/-/merge_requests/1"


def test_passed_and_passed_on_retry_map_to_pass(tmp_path):
    rows = [{"id": "S-02", "title": "Written row", "status": "Passed", "how": "AI-written test"},
            {"id": "S-03", "title": "Retry row", "status": "Passed on retry", "how": "AI-written test"}]
    go(tmp_path, fake=Fake(tmp_path, ai_rows=rows))
    report = _results(tmp_path)
    assert {a.ac_id: a.status for a in report.acs} == {"S-01": "pass", "S-02": "pass", "S-03": "pass"}
    assert report.verdict == "pass"


def test_a_product_bug_fails_the_whole_validation(tmp_path):
    rows = [{"id": "S-02", "title": "Written row", "status": "Failed (product bug)", "how": "AI agent",
             "attempts": [{"error": "AssertionError: no banner"}]}]
    go(tmp_path, fake=Fake(tmp_path, ai_rows=rows))
    report = _results(tmp_path)
    failed = next(a for a in report.acs if a.ac_id == "S-02")
    assert failed.status == "fail" and "no banner" in failed.actual and failed.steps and failed.expected
    assert report.verdict == "fail"


def test_skipped_and_unclear_rows_are_blocked_and_make_the_verdict_partial(tmp_path):
    rows = [{"id": "S-02", "title": "Written row", "status": "Skipped: AI budget reached", "how": "AI-written test"},
            {"id": "S-03", "title": "Odd row", "status": "Unclear, needs a look", "how": "AI agent"}]
    go(tmp_path, fake=Fake(tmp_path, ai_rows=rows))
    report = _results(tmp_path)
    assert {a.ac_id: a.status for a in report.acs} == {"S-01": "pass", "S-02": "blocked", "S-03": "blocked"}
    assert report.verdict == "partial"


def test_a_failing_catalog_test_fails_its_rows_and_a_skipped_one_is_blocked(tmp_path):
    go(tmp_path, fake=Fake(tmp_path, junit="fail"))
    assert next(a for a in _results(tmp_path).acs if a.ac_id == "S-01").status == "fail"
    go(tmp_path, fake=Fake(tmp_path, junit="skip"))
    assert next(a for a in _results(tmp_path).acs if a.ac_id == "S-01").status == "blocked"


def test_failure_beats_blocked_in_the_verdict(tmp_path):
    rows = [{"id": "S-02", "title": "Written row", "status": "Skipped: x", "how": "AI-written test"}]
    go(tmp_path, fake=Fake(tmp_path, junit="fail", ai_rows=rows))
    assert _results(tmp_path).verdict == "fail"


def test_cdo_calls_the_script_with_no_arguments(tmp_path, monkeypatch):
    seen = {}

    def fake_run(ref, out, **kw):
        seen.update(ref=ref, out=str(out), **kw)
        return 0

    monkeypatch.setattr(ai_validate, "run", fake_run)
    env = {"CANARY_MR_URL": "https://ci.example.com/g/p/-/merge_requests/9", "CANARY_OUT_DIR": str(tmp_path / "o"),
           "CANARY_BASE_URL": "https://staging.example"}
    assert ai_validate.main([], env=env) == 0
    assert seen["ref"] == env["CANARY_MR_URL"] and seen["out"] == env["CANARY_OUT_DIR"]
    assert seen["base_url"] == "https://staging.example" and seen["mr_url"] == env["CANARY_MR_URL"]


def test_args_win_over_the_environment_and_dry_plan_is_passed(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(ai_validate, "run", lambda ref, out, **kw: seen.update(ref=ref, out=str(out), **kw) or 0)
    ai_validate.main(["--ref", "MES-000", "--out", str(tmp_path), "--base-url", "https://b", "--dry-plan"],
                     env={"CANARY_MR_URL": "x", "CANARY_OUT_DIR": "y"})
    assert seen["ref"] == "MES-000" and seen["out"] == str(tmp_path) and seen["dry_plan"] is True


def test_main_needs_a_ref(tmp_path):
    with pytest.raises(SystemExit):
        ai_validate.main(["--out", str(tmp_path)], env={})


# ---- Qodo: the exit code tells a caller about a failed validation or a crashed stage

def test_a_failed_verdict_exits_non_zero(tmp_path):
    rows = [{"id": "S-02", "title": "Written row", "status": "Failed (product bug)", "how": "AI-written test", "attempts": []}]
    code, _ = go(tmp_path, fake=Fake(tmp_path, ai_rows=rows))
    assert code == 1 and _results(tmp_path).verdict == "fail"


def test_a_failed_catalog_test_exits_non_zero(tmp_path):
    code, _ = go(tmp_path, fake=Fake(tmp_path, junit="fail"))
    assert code == 1


def test_a_partial_verdict_still_exits_zero(tmp_path):
    rows = [{"id": "S-02", "title": "Written row", "status": "Unclear, needs a look", "how": "AI agent", "attempts": []}]
    code, _ = go(tmp_path, fake=Fake(tmp_path, ai_rows=rows))
    assert code == 0 and _results(tmp_path).verdict == "partial"


@pytest.mark.parametrize("stage,rc", [("qh_generate", 1), ("pytest", 2), ("ai_verdict", 1), ("ci_report", 3)])
def test_a_crashed_stage_exits_non_zero_but_results_json_is_still_written(tmp_path, stage, rc):
    code, _ = go(tmp_path, fake=Fake(tmp_path, rcs={stage: rc}))
    assert code == 1 and (tmp_path / "out" / "results.json").is_file()


def test_a_pytest_run_with_failing_tests_alone_is_not_a_crash(tmp_path):
    code, _ = go(tmp_path, fake=Fake(tmp_path, rcs={"pytest": 1}))
    assert code == 0


def test_a_stale_stop_file_and_old_requests_are_cleared_before_the_agent_starts(tmp_path):
    take = tmp_path / "out" / "qh-ai" / "takeover"
    take.mkdir(parents=True)
    for name in ("STOP", "S-02.request.json", "S-02.verdict.json"):
        (take / name).write_text("{}")
    fake = Fake(tmp_path)
    seen = {}
    orig = fake.start

    def start(cmd, env, cwd):
        seen["files"] = sorted(p.name for p in take.iterdir())
        return orig(cmd, env, cwd)

    fake.start = start
    go(tmp_path, fake=fake)
    assert seen["files"] == []


def test_dry_plan_removes_a_stale_results_json(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "results.json").write_text("{}")
    go(tmp_path, dry_plan=True)
    assert not (out / "results.json").exists()


SMOKE_ONLY = {"ticket": "MES-000", "summary": "dummy change", "tests": ["tests/test_a_live.py"],
              "plan": {"scenarios": [{"id": "S-09", "title": "Smoke row", "priority": "P1", "category": "smoke",
                                      "test": "tests/test_a_live.py", "catalog_id": "c9"}]}}


def test_a_failed_smoke_test_fails_the_command(tmp_path):
    code, _ = go(tmp_path, fake=Fake(tmp_path, plan=SMOKE_ONLY, junit="fail", generated=False))
    assert code == 1
    assert next(a for a in _results(tmp_path).acs if a.ac_id == "S-09").status == "fail"


def test_a_smoke_row_whose_test_never_ran_adds_no_row(tmp_path):
    plan = {**SMOKE_ONLY, "tests": []}
    go(tmp_path, fake=Fake(tmp_path, plan=plan, generated=False))
    assert all(a.ac_id != "S-09" for a in _results(tmp_path).acs)
