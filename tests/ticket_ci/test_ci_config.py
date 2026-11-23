"""The CI wiring: .gitlab-ci.yml rules, validated as data."""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CI = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text())


def first_match(rules, variables):
    """Evaluate the small rule language used here: `$A`, `$A == "x"` and `$A =~ /re/` clauses joined by &&."""
    for rule in rules:
        clauses = re.findall(r'\$(\w+) == "([^"]*)"', rule["if"])
        patterns = re.findall(r'\$(\w+) =~ /(.*?)/(?:\s|$|\')', rule["if"] + " ")
        present = re.findall(r'\$(\w+)\b(?!\s*(?:==|=~))', rule["if"])
        if (all(variables.get(k) == v for k, v in clauses) and all(variables.get(k) for k in present)
                and all(re.search(p, variables.get(k) or "\0") for k, p in patterns)):
            return rule.get("when", "on_success")
    return None


SCHEDULE = {"CI_PIPELINE_SOURCE": "schedule"}


def test_canary_runs_on_schedule_web_and_api_only():
    rules = CI["frontend-canary-run"]["rules"]
    assert first_match(rules, SCHEDULE) == "on_success"
    for src in ("web", "api"):
        assert first_match(rules, {"CI_PIPELINE_SOURCE": src}) == "on_success"
    assert first_match(rules, {"CI_PIPELINE_SOURCE": "push"}) is None


def test_pages_runs_on_the_schedule():
    assert first_match(CI["pages"]["rules"], SCHEDULE) == "on_success"


def test_qualityhub_request_runs_only_qualityhub_run():
    for src in ("web", "api"):
        request = {"CI_PIPELINE_SOURCE": src, "QH_REQUEST_ID": "QH-1"}
        assert first_match(CI["qualityhub-run"]["rules"], request) == "on_success"
        assert first_match(CI["frontend-canary-run"]["rules"], request) == "never"
        assert first_match(CI["pages"]["rules"], request) == "never"
    assert first_match(CI["qualityhub-run"]["rules"], SCHEDULE) is None
    assert first_match(CI["qualityhub-run"]["rules"], {"CI_PIPELINE_SOURCE": "api"}) is None
    assert first_match(CI["qualityhub-run"]["rules"], {"CI_PIPELINE_SOURCE": "push", "QH_REQUEST_ID": "QH-1"}) is None


def test_shared_qa_accounts_lock():
    assert CI["frontend-canary-run"]["resource_group"] == "qa-accounts"


def test_validate_jobs_build_and_fetch_the_plan_page():
    assert any("ondemand.plan_report" in line for line in CI["qualityhub-plan"]["script"])
    after = " ".join(CI["qualityhub-run"]["after_script"])
    assert "QH_PLAN_JOB" in after and "JOB-TOKEN" in after and "qh-plan.json" in after


# ---- the validate flow in qualityhub-run

RUN_SCRIPT = "\n".join(CI["qualityhub-run"]["script"])
VALIDATE_BRANCH, _, PLAIN_BRANCH = RUN_SCRIPT.partition("\nelse\n")


def test_the_plan_job_hands_over_context_and_cost_too():
    paths = CI["qualityhub-plan"]["artifacts"]["paths"]
    assert "qualityhub-plan/" in paths  # the folder holds plan.json, context.json and cost.json


def test_the_validate_branch_downloads_generates_runs_and_judges_in_order():
    steps = ["qualityhub-plan/$name.json", "ticket_ci.qh_generate qh-plan.json qh-ai",
             "ticket_ci.browser_agent --watch qh-ai/takeover --cdp 9222 --plan qh-plan.json --out \"$CANARY_OUT_DIR\"",
             "tests/ai_scenarios_check.py", "touch qh-ai/takeover/STOP",
             "ticket_ci.ai_verdict \"$CANARY_OUT_DIR\" qh-plan.json qh-ai/generate.json --exit-code"]
    at = [VALIDATE_BRANCH.index(s) for s in steps]
    assert at == sorted(at) and "JOB-TOKEN" in VALIDATE_BRANCH and "for name in plan context cost" in VALIDATE_BRANCH
    assert RUN_SCRIPT.lstrip("- |\n").startswith('if [ -n "$QH_PLAN_JOB" ]')


def test_the_agent_runs_in_the_background_and_is_waited_for_before_the_verdict():
    agent = next(line for line in VALIDATE_BRANCH.splitlines() if "ticket_ci.browser_agent" in line)
    assert agent.rstrip().endswith("&")
    assert VALIDATE_BRANCH.index("wait ") < VALIDATE_BRANCH.index("ticket_ci.ai_verdict")


def test_the_test_process_never_gets_the_llm_key():
    pytest_line = next(line for line in VALIDATE_BRANCH.splitlines() if "python -m pytest" in line)
    assert "ANTHROPIC_API_KEY= " in pytest_line and "QA_LLM_API_KEY= " in pytest_line
    assert "env -u" not in pytest_line  # an emptied variable cannot come back from .env, a removed one can
    assert 'CANARY_OUT_DIR="$CANARY_OUT_DIR/run"' in pytest_line and 'mkdir -p qh-ai/takeover "$CANARY_OUT_DIR/run"' in VALIDATE_BRANCH
    for var in ("QH_GENERATED_DIR=qh-ai/generated", "QH_TAKEOVER_DIR=qh-ai/takeover", "QH_CDP_PORT=9222", "QH_PLAN_FILE=qh-plan.json"):
        assert var in pytest_line
    assert "$QH_TESTS $AI_TEST " in pytest_line and 'AI_TEST=tests/ai_scenarios_check.py' in VALIDATE_BRANCH


def test_the_stop_plugin_still_gets_its_gitlab_read_token():
    assert "GITLAB_READ_TOKEN=" not in RUN_SCRIPT


def test_every_pytest_run_has_no_llm_jira_or_gitlab_secrets():
    secrets = ("ANTHROPIC_API_KEY", "QA_LLM_API_KEY", "QA_LLM_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN", "ATLASSIAN_EMAIL",
               "ATLASSIAN_API_TOKEN", "PROJECT_READ_TOKEN", "GITLAB_TOKEN", "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SLACK_TOKEN", "CI_JOB_TOKEN")
    lines = [line for line in RUN_SCRIPT.splitlines() if "python -m pytest" in line]
    assert len(lines) == 2
    for line in lines:
        assert all(f"{name}= " in line for name in secrets), line


def test_the_stop_plugins_variables_are_never_stripped():
    import sys
    sys.path.insert(0, str(ROOT / "qualityhub" / "src"))
    from ondemand import stop_plugin
    for line in (l for l in RUN_SCRIPT.splitlines() if "python -m pytest" in l):
        for name in stop_plugin.STOP_ENV:
            assert f"-u {name}" not in line, name


def test_ai_tests_are_added_only_when_some_were_written():
    assert "ls qh-ai/generated/*.py >/dev/null 2>&1" in VALIDATE_BRANCH
    pytest_line = next(l for l in VALIDATE_BRANCH.splitlines() if "python -m pytest" in l)
    assert "$QH_TESTS $AI_TEST " in pytest_line and "ai_scenarios_check.py" not in pytest_line


def test_the_agent_wait_is_bounded():
    assert "seq 1 360" in VALIDATE_BRANCH and "kill $AGENT_PID" in VALIDATE_BRANCH


def test_a_failed_generate_still_hands_the_plan_cost_to_the_verdict():
    assert 'cp cost.json "$CANARY_OUT_DIR/cost.json"' in VALIDATE_BRANCH


def test_a_split_run_passes_its_part_to_the_generator():
    gen = next(line for line in VALIDATE_BRANCH.splitlines() if "ticket_ci.qh_generate" in line)
    assert '--part "$QH_AI_PART"' in gen


def test_a_normal_run_never_touches_the_ai_stages():
    assert PLAIN_BRANCH.strip().splitlines()[0].strip().endswith(
        " PYTHONPATH=qualityhub/src python -m pytest ${QH_TESTS:-tests/*_live.py} -v -p ondemand.stop_plugin")
    for word in ("ai_scenarios_check", "qh_generate", "browser_agent", "ai_verdict"):
        assert word not in PLAIN_BRANCH
    assert "ai_scenarios_check" in VALIDATE_BRANCH


def test_the_job_keeps_the_ai_files_and_can_read_the_staging_key():
    assert {"history/", "qh-ai/", "qh-ai-out/"} <= set(CI["qualityhub-run"]["artifacts"]["paths"])
    assert CI["qualityhub-run"]["variables"]["CANARY_OUT_DIR"] == "qh-ai-out"
    assert CI["qualityhub-run"]["environment"] == {"name": "staging", "action": "access"}


def test_the_report_step_gets_the_plan_and_the_verdict_file():
    after = " ".join(CI["qualityhub-run"]["after_script"])
    assert 'ondemand.ci_report "$CANARY_HISTORY_DIR" qh-plan.json "$CANARY_OUT_DIR/ai_final.json" qh-ai/generate.json' in after


def _simulate(tmp_path, pytest_rc, part="", generated=True, plan_fails=False, generate_rc=0, verdict_rc=0):
    """Runs the validate branch with stub commands and returns what was called, in order."""
    import os
    import subprocess

    stubs = tmp_path / "bin"
    stubs.mkdir()
    if generated:
        (tmp_path / "qh-ai" / "generated").mkdir(parents=True)
        (tmp_path / "qh-ai" / "generated" / "S-01.py").write_text("")
    log = tmp_path / "calls.log"
    (stubs / "curl").write_text(
        '#!/bin/sh\necho "curl $*" >> "$LOG"\n[ -n "$PLAN_FAILS" ] && case "$*" in *qualityhub-plan/plan.json*) exit 22;; esac\nwhile [ $# -gt 0 ]; do [ "$1" = -o ] && : > "$2"; shift; done\n')
    (stubs / "python").write_text(
        '#!/bin/sh\necho "python $* [key=${QA_LLM_API_KEY:-none}] [cost=$(test -f "$CANARY_OUT_DIR/cost.json" && echo yes || echo no)]" >> "$LOG"\n'
        'case "$*" in *qh_generate*) mkdir -p qh-ai; echo "{}" > qh-ai/cost.json; echo "[]" > qh-ai/generate.json; exit ' + str(generate_rc) + ';; esac\n'
        'case "$*" in *ai_verdict*) exit ' + str(verdict_rc) + ';; esac\n'
        'case "$*" in *pytest*) exit ' + str(pytest_rc) + ';; esac\n')
    for f in stubs.iterdir():
        f.chmod(0o755)
    env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "LOG": str(log), "QH_PLAN_JOB": "700",
           "CI_JOB_TOKEN": "t", "CI_API_V4_URL": "https://x/api", "CI_PROJECT_ID": "1", "CANARY_OUT_DIR": "qh-ai-out",
           "QH_TESTS": "tests/a_live.py", "QA_LLM_API_KEY": "secret", "QH_AI_PART": part,
           "PLAN_FAILS": "1" if plan_fails else ""}
    done = subprocess.run(["bash", "-e", "-c", VALIDATE_BRANCH + "\nfi\n"], cwd=tmp_path, env=env, capture_output=True, text=True)
    return done.returncode, log.read_text().splitlines()


def test_the_validate_branch_runs_every_stage_even_when_pytest_fails(tmp_path):
    code, calls = _simulate(tmp_path, pytest_rc=1)
    assert code == 1  # the job still fails like a normal failed run
    kinds = [next(w for w in ("curl", "qh_generate", "browser_agent", "pytest", "ai_verdict") if w in c) for c in calls]
    assert [k for k in kinds if k != "browser_agent"] == ["curl", "curl", "curl", "qh_generate", "pytest", "ai_verdict"]
    assert "browser_agent" in kinds and (tmp_path / "qh-ai" / "takeover" / "STOP").is_file()
    pytest_call = next(c for c in calls if "pytest" in c)
    assert "tests/a_live.py tests/ai_scenarios_check.py" in pytest_call and "[key=none]" in pytest_call
    verdict = next(c for c in calls if "ai_verdict" in c)
    assert "[cost=yes]" in verdict  # generate's cost.json was copied to where the agent and verdict read it
    assert "[key=secret]" in next(c for c in calls if "qh_generate" in c)


def test_a_passing_validate_run_exits_zero_and_part_two_runs_only_ai_tests(tmp_path):
    code, calls = _simulate(tmp_path, pytest_rc=0, part="2")
    assert code == 0 and "--part 2" in next(c for c in calls if "qh_generate" in c)


def test_a_validate_run_with_no_written_tests_runs_only_the_catalog_tests(tmp_path):
    code, calls = _simulate(tmp_path, pytest_rc=0, generated=False)
    assert code == 0 and "tests/ai_scenarios_check.py" not in next(c for c in calls if "pytest" in c)


def test_a_plan_that_cannot_be_downloaded_fails_the_job_but_every_stage_still_runs(tmp_path):
    code, calls = _simulate(tmp_path, pytest_rc=0, plan_fails=True)
    assert code == 1 and any("ai_verdict" in c for c in calls)


def test_a_generate_step_that_crashes_fails_the_job(tmp_path):
    code, calls = _simulate(tmp_path, pytest_rc=0, generate_rc=1)
    assert code == 1 and any("ai_verdict" in c for c in calls)


def test_a_pytest_failure_keeps_its_own_exit_code_when_the_plan_is_missing(tmp_path):
    code, _ = _simulate(tmp_path, pytest_rc=5, plan_fails=True)
    assert code == 5


def test_a_failed_ai_row_or_a_crashed_verdict_step_fails_the_job(tmp_path):
    assert "ai_verdict" in VALIDATE_BRANCH and "--exit-code" in VALIDATE_BRANCH
    code, _ = _simulate(tmp_path, pytest_rc=0, verdict_rc=1)
    assert code == 1


def test_the_verdict_step_does_not_hide_pytests_own_code(tmp_path):
    code, _ = _simulate(tmp_path, pytest_rc=5, verdict_rc=1)
    assert code == 5


def test_the_after_script_keeps_a_plan_that_is_already_downloaded():
    line = next(l for l in CI["qualityhub-run"]["after_script"] if "qh-plan.json" in l and "curl" in l)
    assert "[ -s qh-plan.json ] ||" in line
