"""One local entry point for the AI validate flow: plan, written tests, agent, catalog tests, verdict, results.json.

python -m ticket_ci.ai_validate --ref <ticket key or MR link> --out <dir> [--base-url URL] [--dry-plan]
With no arguments (how the CDO agent calls scripts/ai_validate.py) --ref is CANARY_MR_URL and --out is CANARY_OUT_DIR.
Exit code: 0 for PASSED or PARTIAL; 1 when the verdict is FAILED, a stage crashed or the run was blocked before it began.
Mirrors the validate branch of the qualityhub-run CI job; results.json is a ValidationReport.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from frontend_test.validation_report import AcResult, ValidationReport
from ticket_ci import ai_flow, qh_plan
from ticket_ci.ai_verdict import RUN_DIR
from ticket_ci.browser_agent import DEFAULT_ALLOW_HOSTS
from ticket_ci.changes import REPO_ROOT

AGENT_WAIT_S = 360
FAILED = "Failed (product bug)"


@dataclass
class Deps:
    plan_stage: Callable  # (env, out) -> plan dict
    run: Callable  # (cmd, env, cwd) -> returncode
    start: Callable  # (cmd, env, cwd) -> process with wait(timeout) and kill()


def _plan_stage(env, out: Path) -> dict:
    return qh_plan.run(env, out, qh_plan.default_deps(env))


def _run(cmd, env, cwd) -> int:
    return subprocess.run(cmd, env=env, cwd=cwd).returncode


def _start(cmd, env, cwd):
    return subprocess.Popen(cmd, env=env, cwd=cwd)


def default_deps() -> Deps:
    return Deps(plan_stage=_plan_stage, run=_run, start=_start)


def _free_port() -> str:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return str(sock.getsockname()[1])


def _module(name: str, *args) -> list:
    return [sys.executable, "-m", name, *map(str, args)]


def _json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def run(ref: str, out, *, base_url: str = "", mr_url: str = "", dry_plan: bool = False, env=os.environ,
        deps: Deps | None = None, cdp_port: str = "") -> int:
    deps = deps or default_deps()
    out = Path(os.path.abspath(out))
    ai, takeover, history = out / "qh-ai", out / "qh-ai" / "takeover", out / "history"
    plan_file = out / "plan.json"
    src, qh_src = str(REPO_ROOT / "src"), str(REPO_ROOT / "qualityhub" / "src")
    cwd = str(REPO_ROOT)
    base = {**env, "CANARY_OUT_DIR": str(out), "CANARY_HISTORY_DIR": str(history),
            "QH_REQUEST_ID": env.get("QH_REQUEST_ID") or "local-validate"}
    if base_url:
        base["CANARY_BASE_URL"] = base_url

    if base_url and urlparse(base_url).hostname not in DEFAULT_ALLOW_HOSTS:  # login is staging-only
        _write_results(out, _blocked(ref, "only staging is supported by the AI runner"), ref, env, mr_url, "",
                       tested_on="not run")
        print("only staging is supported by the AI runner", file=sys.stderr)
        return 1

    plan = deps.plan_stage({**base, "QH_VALIDATE": ref}, out)
    if plan.get("error"):
        _write_results(out, _blocked(ref, plan["error"]), ref, env, mr_url, base_url)
        print(plan["error"], file=sys.stderr)
        return 1
    if dry_plan:
        (out / "results.json").unlink(missing_ok=True)  # an old run's results must not sit beside a new plan
        deps.run(_module("ondemand.plan_report", plan_file, out), {**ai_flow.pytest_env(base), "PYTHONPATH": qh_src}, cwd)
        return 0

    port = cdp_port or _free_port()
    run_dir = out / RUN_DIR  # pytest's CANARY_OUT_DIR: AI-written code can write there, not next to the control files
    keyed = {**base, "PYTHONPATH": src}  # only these three stages get the LLM key
    takeover.mkdir(parents=True, exist_ok=True)
    for old in takeover.glob("*"):  # a STOP or an answer left by an earlier run must not steer this one
        if old.is_file():
            old.unlink()
    crashed: list[str] = []

    def stage(name: str, cmd, stage_env, ok=(0,)):
        rc = deps.run(cmd, stage_env, cwd)
        if rc not in ok:
            crashed.append(f"{name} exited {rc}")
        return rc

    stage("generate", _module("ticket_ci.qh_generate", plan_file, ai), keyed)
    if (ai / "cost.json").is_file():  # the plan's own cost.json stays when generate wrote none
        shutil.copyfile(ai / "cost.json", out / "cost.json")
    agent = deps.start(_module("ticket_ci.browser_agent", "--watch", takeover, "--cdp", port, "--plan", plan_file,
                               "--out", out), keyed, cwd)
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        tests = [str(t) for t in plan.get("tests") or []]
        if list((ai / "generated").glob("*.py")):
            tests.append("tests/ai_scenarios_check.py")
        if tests:
            test_env = {**ai_flow.pytest_env(base), "PYTHONPATH": qh_src, "QH_GENERATED_DIR": str(ai / "generated"),
                        "QH_TAKEOVER_DIR": str(takeover), "QH_CDP_PORT": port,
                        "CANARY_OUT_DIR": str(run_dir), "QH_PLAN_FILE": str(plan_file)}
            stage("pytest", _module("pytest", *tests, "-v", "-p", "ondemand.stop_plugin", "--junitxml", out / "pytest-junit.xml"),
                  test_env, ok=(0, 1))  # 1 = some tests failed, which the verdict reports
    finally:
        (takeover / "STOP").touch()
        try:
            agent.wait(timeout=AGENT_WAIT_S)
        except subprocess.TimeoutExpired:
            agent.kill()
            agent.wait()
    stage("verdict", _module("ticket_ci.ai_verdict", out, plan_file, ai / "generate.json"), keyed)
    report_env = {**ai_flow.pytest_env(base), "PYTHONPATH": qh_src, "QH_PLAN_JOB": "local"}
    stage("report", _module("ondemand.ci_report", history, plan_file, out / "ai_final.json", ai / "generate.json"), report_env)
    report = _write_results(out, _acs(plan, out), plan.get("ticket") or ref, env, mr_url, base_url, plan.get("summary") or "")
    if crashed:
        print("stage failed: " + "; ".join(crashed), file=sys.stderr)
    return 1 if crashed or report.verdict == "fail" else 0  # PASSED and PARTIAL exit 0


def _catalog_files(path: Path) -> dict:
    """The outcome of each test file in the junit file: fail beats pass, an all-skipped file is blocked."""
    try:
        cases = ET.parse(path).getroot().iter("testcase")
    except (OSError, ET.ParseError):
        return {}
    seen: dict = {}
    for case in cases:
        parts = (case.get("classname") or "").split(".")
        cut = next((i for i, p in enumerate(parts) if p.startswith("test_")), len(parts) - 1)
        file = "/".join(parts[:cut + 1]) + ".py"
        status = ("fail" if case.find("failure") is not None or case.find("error") is not None
                  else "blocked" if case.find("skipped") is not None else "pass")
        seen.setdefault(file, []).append(status)
    return {f: "fail" if "fail" in s else "pass" if "pass" in s else "blocked" for f, s in seen.items()}


def _ai_status(status: str) -> str:
    if status in ("Passed", "Passed on retry"):
        return "pass"
    return "fail" if status == FAILED else "blocked"  # Skipped: ... and Unclear, needs a look


def _acs(plan: dict, out: Path) -> list[AcResult]:
    body = plan.get("plan") or {}
    files = _catalog_files(out / "pytest-junit.xml")
    acs: list[AcResult] = []
    for row in body.get("scenarios") or []:
        test = str(row.get("test") or "").split("::")[0]
        if not test or row.get("limit") or (row.get("category") == "smoke" and test not in files):
            continue  # AI and by-hand rows come from ai_final.json; a smoke row counts only when its test ran
        status = files.get(test, "blocked")
        acs.append(_ac(row["id"], row.get("title"), status, row.get("expected"),
                       f"Catalog test {test} " + {"pass": "passed.", "fail": "failed.", "blocked": "did not run."}[status]))
    final = _json(out / "ai_final.json", {})
    for row in final.get("rows") or []:
        status = _ai_status(str(row.get("status") or ""))
        errors = [a.get("error") for a in row.get("attempts") or [] if a.get("error")]
        acs.append(_ac(row["id"], row.get("title"), status, row.get("expected"),
                       f"{row.get('status')} ({row.get('how')})" + (f": {errors[-1]}" if errors else "")))
    return acs or _blocked(plan.get("ticket") or "", "No check ran.")


def _ac(ac_id, title, status: str, expected, actual: str) -> AcResult:
    extra = {}
    if status == "fail":
        extra = {"steps": [f"Run the validate flow and open scenario {ac_id}."],
                 "expected": str(expected or title or ac_id)}
    return AcResult(ac_id=str(ac_id), title=str(title or ac_id), status=status, actual=actual, **extra)


def _blocked(ref: str, reason: str) -> list[AcResult]:
    return [AcResult(ac_id="RUN", title="AI validate run", status="blocked", actual=str(reason)[:500])]


def _write_results(out: Path, acs: list[AcResult], ticket: str, env, mr_url: str, base_url: str, summary: str = "",
                   tested_on: str = "") -> ValidationReport:
    out.mkdir(parents=True, exist_ok=True)
    report = ValidationReport(ticket_key=ticket, ticket_title=summary or ticket, stage=env.get("CANARY_STAGE") or "staging",
                app="storefront", build=env.get("CANARY_BUILD") or "unknown",
                tested_on=tested_on or base_url or env.get("CANARY_BASE_URL") or "staging", date=date.today().isoformat(),
                acs=acs, mr_url=mr_url)
    report.save(out / "results.json")
    return report


def main(argv: list[str], env=os.environ) -> int:
    parser = argparse.ArgumentParser(prog="ticket_ci.ai_validate")
    parser.add_argument("--ref")
    parser.add_argument("--out")
    parser.add_argument("--base-url")
    parser.add_argument("--dry-plan", action="store_true")
    args = parser.parse_args(argv)
    ref, out = args.ref or env.get("CANARY_MR_URL"), args.out or env.get("CANARY_OUT_DIR")
    if not ref or not out:
        parser.error("--ref (or CANARY_MR_URL) and --out (or CANARY_OUT_DIR) are required")
    return run(ref, out, base_url=args.base_url or env.get("CANARY_BASE_URL") or "", mr_url=env.get("CANARY_MR_URL") or "",
               dry_plan=args.dry_plan, env=env)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
