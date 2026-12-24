"""Where a canary run happens. The service only uses start / finished / result / cancel."""

import io
import json
import logging
import re
import zipfile
from dataclasses import replace
from datetime import datetime, timezone
import os
import signal
import subprocess
import time
from pathlib import Path

from ondemand.catalog import APPLICATIONS, load_catalog
from ondemand.progress import (area_progress, clean_trace, current_step, in_area_order, pytest_summary,
                               render_status_page, run_counts)
from ondemand.expectations import load_expectations
from ondemand.gitlab import GitLabError
from ondemand.plan_report import _file, unit_statuses
from ondemand.report import rebrand
from ondemand.report_builder import ReportMeta, build_report
from ondemand.results import CANARY_JOB, INDEX_PATH, STOP_JOB, stop_pressed, CanaryResult, _parse, _status, read_canary_result, summarize

TRACE_SECONDS = 15
log = logging.getLogger("ondemand")
_PIPELINE_DONE = {"success", "failed", "canceled", "skipped"}
_TRACE_FILE = re.compile(r"^(tests/[^:\s]+)::", re.MULTILINE)


class RunnerError(Exception):
    """A run could not start. Not retried."""


class GitLabRunner:
    supports_validate = True  # runs only the requested tests and builds the plan page
    # The live scenarios sit next to forge/ in the canary repo.
    tests_dir = Path(__file__).resolve().parents[3] / "tests"

    def __init__(self, gitlab, suite, names=None):
        self.gitlab = gitlab
        self.suite = suite
        self.names = names  # Slack user id -> display name, for the plan page
        self._traces = {}

    def start(self, job, request) -> tuple[int, str]:
        variables = {"QH_REQUEST_ID": request.public_id, "QH_TITLE": _run_title(request)}
        if request.tests:
            variables["QH_TESTS"] = " ".join(request.tests)
        if request.plan_job_id:
            variables["QH_PLAN_JOB"] = str(request.plan_job_id)
            variables["QH_REQUESTED_BY"] = self._name(request.requester)
        if request.ai_part:
            variables["QH_AI_PART"] = str(request.ai_part)
        pipeline = self.gitlab.create_pipeline(self.suite.gitlab_project, self.suite.gitlab_ref, variables)
        return pipeline["id"], pipeline["web_url"]

    def _name(self, user_id: str) -> str:
        try:
            return (self.names and self.names(user_id)) or user_id
        except Exception:
            log.warning("Slack name lookup failed for %s, showing the id", user_id, exc_info=True)
            return user_id

    def _canary_command(self) -> list[str]:
        """Live scenarios only: the canary's unit tests depend on local .env and are not product checks."""
        live = sorted(str(p.relative_to(self.canary_dir)) for p in Path(self.canary_dir, "tests").rglob("*_live.py"))
        return [os.path.join(self.canary_dir, ".venv", "bin", "python"), "-m", "pytest", *live, "-v"]

    def finished(self, run_id: int) -> bool:
        return self.gitlab.get_pipeline(self.suite.gitlab_project, run_id)["status"] in _PIPELINE_DONE

    def result(self, run_id: int, tests: tuple = ()) -> CanaryResult:
        result = read_canary_result(self.gitlab, self.suite.gitlab_project, run_id)
        if result.status != "cancelled" and result.total and stop_pressed(self._stop_job(run_id)):
            trace = self._trace(self._job(run_id)["id"])
            counts = run_counts(area_progress(self._live_files(trace, tests), trace, finished=True))
            result.status = "cancelled"
            result.reason = f"Stopped after {counts['done']} of {counts['total']} tests, as asked."
        elif result.status == "cancelled":
            try:
                self._add_log_counts(run_id, result, tests)
            except (GitLabError, OSError):
                log.warning("run %s: could not read the cancelled job's log", run_id, exc_info=True)
        return result

    def _add_log_counts(self, run_id: int, result: CanaryResult, tests: tuple = ()) -> None:
        """GitLab keeps no artifacts for a cancelled job, so what ran before the cancel comes from its log."""
        job = self._job(run_id)
        trace = self._trace(job["id"]) if job else ""
        if not trace:
            return
        rows = area_progress(self._live_files(trace, tests), trace, finished=True)
        counts = run_counts(rows)
        if not counts["done"]:
            return
        result.total, result.passed = counts["total"], counts["passed"]
        result.failed, result.skipped = counts["failed"], counts["skipped"]
        result.categories = {row["area"]: {k: row[k] for k in ("total", "passed", "failed", "skipped")} for row in rows}
        result.failures = [{"name": t["name"], "reason": t["reason"]}
                           for row in rows for t in row["tests"] if t["status"] == "failed"]
        result.reason = (f"Cancelled after {counts['done']} of {counts['total']} tests. "
                         "Results come from the job log: GitLab keeps no report or videos for cancelled runs.")
        started, ended = _parse(job.get("started_at")), _parse(job.get("finished_at"))
        if started and ended:
            result.duration_seconds = int((ended - started).total_seconds())

    def cancel(self, run_id: int) -> bool:
        """Presses the stop job so the run ends after the current test with its report; True if it did."""
        stop = self._stop_job(run_id)
        if stop is None:
            self.hard_cancel(run_id)
            return False
        if stop.get("status") == "manual":
            self.gitlab.play_job(self.suite.gitlab_project, stop["id"])
        return True

    def hard_cancel(self, run_id: int) -> None:
        self.gitlab.cancel_pipeline(self.suite.gitlab_project, run_id)

    def _stop_job(self, run_id: int) -> dict | None:
        jobs = self.gitlab.get_pipeline_jobs(self.suite.gitlab_project, run_id)
        return next((j for j in jobs if j.get("name") == STOP_JOB), None)

    def queued_page(self, title: str, note: str, tests: tuple = (), plan: dict | None = None) -> str:
        rows = area_progress(self._live_files("", tests), "", finished=False)
        return render_status_page(title, "queued", rows, note, [], refresh=True, plan=plan)

    def status_page(self, run_id: int, title: str = "", refresh: bool | None = None, tests: tuple = (),
                    plan: dict | None = None) -> str | None:
        """Live progress from the canary job's log, so people without GitLab access can follow a run."""
        try:
            job = self._job(run_id)
        except (GitLabError, OSError):
            return render_status_page(title or f"Run {run_id}", "running", [],
                                      "Progress isn't available right now. Retrying…", [], refresh=True, plan=plan)
        if job is None:
            return None
        state = job.get("status")
        finished = state in _PIPELINE_DONE
        trace = self._trace(job["id"])
        rows = area_progress(self._live_files(trace, tests), trace, finished)
        if state == "canceled":
            overall = "cancelled"
        elif state == "skipped":
            overall = "skipped"
        elif not finished:
            overall = "running"
        else:
            overall = "failed" if state == "failed" or any(r["failed"] for r in rows) else "passed"
        started = _parse(job.get("started_at"))
        ended = _parse(job.get("finished_at")) if finished else None
        elapsed = "Starting"
        if started:
            minutes = round(((ended or datetime.now(timezone.utc)) - started).total_seconds() / 60)
            elapsed = f"Started {started.astimezone().strftime('%-I:%M %p').lower()} · {minutes} min" \
                + ("" if finished else " so far")
        return render_status_page(title or f"Run {run_id}", overall, rows, elapsed, [],
                                  refresh=not finished if refresh is None else refresh, plan=plan)

    def file_counts(self, run_id: int, tests: tuple = ()) -> dict | None:
        """Finished run counted per test file, from the newest run's results.json; None when it has none.

        A selected test that recorded nothing broke before its first result, so it counts as failed."""
        job = self._job(run_id)
        if job is None:
            return None
        archive = zipfile.ZipFile(io.BytesIO(self.gitlab.get_job_artifacts_archive(self.suite.gitlab_project, job["id"])))
        dated = [(when, e) for e in json.loads(archive.read(INDEX_PATH)) if (when := _parse(e.get("recorded_at")))]
        if not dated:
            return None
        try:
            results = json.loads(archive.read(f"history/{max(dated, key=lambda pair: pair[0])[1]['run_id']}/results.json"))
        except (KeyError, ValueError):
            return None
        results = [r for r in results if isinstance(r, dict)] if isinstance(results, list) else []
        states = unit_statuses(results)
        if not states:
            return None
        recorded = {_file(r.get("test_file")) for r in results}
        states += ["fail" for t in dict.fromkeys(_file(t) for t in tests) if t not in recorded]
        return {"total": len(states), "passed": states.count("pass"), "failed": states.count("fail"),
                "skipped": states.count("skip")}

    def scenario_counts(self, run_id: int) -> dict | None:
        """{total, passed, failed, skipped} over every planned scenario, written by the plan page; None when absent."""
        job = self._job(run_id)
        if job is None:
            return None
        archive = zipfile.ZipFile(io.BytesIO(self.gitlab.get_job_artifacts_archive(self.suite.gitlab_project, job["id"])))
        try:
            dated = [(when, e) for e in json.loads(archive.read(INDEX_PATH)) if (when := _parse(e.get("recorded_at")))]
            counts = json.loads(archive.read(f"history/{max(dated, key=lambda pair: pair[0])[1]['run_id']}/report/counts.json"))
            return {k: int(counts[k]) for k in ("total", "passed", "failed", "skipped")}
        except (KeyError, ValueError, TypeError):
            return None

    def live_counts(self, run_id: int, tests: tuple = ()) -> dict | None:
        """Test counts so far, from the canary job's log."""
        job = self._job(run_id)
        if job is None:
            return None
        trace = self._trace(job["id"])
        if not trace:
            return None  # an unreadable log is unknown progress, not zero
        return run_counts(area_progress(self._live_files(trace, tests), trace, finished=False), trace)

    def save_report(self, run_id: int, target: Path) -> bool:
        """Copies the newest run's report out of the job artifacts. Returns True if index.html was saved."""
        job = self._job(run_id)
        if job is None:
            return False
        archive = zipfile.ZipFile(io.BytesIO(
            self.gitlab.get_job_artifacts_archive(self.suite.gitlab_project, job["id"])))
        dated = [(when, e) for e in json.loads(archive.read(INDEX_PATH)) if (when := _parse(e.get("recorded_at")))]
        if not dated:
            return False
        prefix = f"history/{max(dated, key=lambda pair: pair[0])[1]['run_id']}/report/"
        target = Path(target)
        for member in archive.infolist():
            relative = member.filename[len(prefix):]
            parts = relative.split("/")
            if (not member.filename.startswith(prefix) or member.is_dir() or relative.startswith("/")
                    or ".." in parts):
                continue
            path = target / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(archive.read(member))
        self._save_traces(archive, prefix[:-len("report/")], target)
        return (target / "index.html").exists()

    def _save_traces(self, archive, run_folder: str, target: Path) -> None:
        """The report links traces as ../<name>; they are kept in traces/ next to it."""
        for member in archive.infolist():
            name = member.filename[len(run_folder):]
            if (member.filename.startswith(run_folder) and "/" not in name and name.endswith(".zip")
                    and name != "download.zip"):
                (target / "traces").mkdir(parents=True, exist_ok=True)
                (target / "traces" / name).write_bytes(archive.read(member))
        index = target / "index.html"
        if index.exists():
            index.write_text(index.read_text().replace('href="../', 'href="traces/'))

    def _trace(self, job_id: int) -> str:
        # Every open page refreshes every few seconds; one fetch serves them all for a while.
        cached = self._traces.get(job_id)
        if cached and time.monotonic() - cached[0] < TRACE_SECONDS:
            return cached[1]
        try:
            trace = clean_trace(self.gitlab.get_job_trace(self.suite.gitlab_project, job_id))
        except (GitLabError, OSError):
            trace = cached[1] if cached else ""
        now = time.monotonic()
        self._traces = {k: v for k, v in self._traces.items() if now - v[0] < 600}
        self._traces[job_id] = (now, trace)
        return trace

    def _job(self, run_id: int) -> dict | None:
        jobs = self.gitlab.get_pipeline_jobs(self.suite.gitlab_project, run_id)
        return next((j for j in jobs if j.get("name") == CANARY_JOB), None)

    def _live_files(self, trace: str, tests: tuple = ()) -> list[str]:
        """The chosen tests when there are any; else the live scenarios in the checkout, or the files named in the log."""
        if tests:
            return in_area_order(list(tests))
        found = [f"tests/{p.name}" for p in Path(self.tests_dir).glob("*_live.py")]
        return in_area_order(found or sorted(set(_TRACE_FILE.findall(trace))))


class LocalRunner:
    """Runs the canary's own pytest suite in a local checkout, one folder per job.

    supports_validate lets `qualityhub validate` plan on this machine instead of GitLab.

    The folder holds pytest.log, exit_code and the canary history, so the only
    index.json entry is this run. The shell writes exit_code, so a run that
    outlives this service still reports how it ended.
    """

    supports_validate = True

    def __init__(self, canary_dir: str, runs_dir: str, base_url: str, command: list[str] | None = None,
                 saved_dir: str | None = None):
        self.canary_dir = canary_dir
        self.runs_dir = Path(runs_dir)
        self.base_url = base_url.rstrip("/")
        self.command = command
        self.saved_dir = Path(saved_dir) if saved_dir else self.runs_dir / "saved-tests"
        self._processes = {}

    def local_plan(self, text: str) -> dict:
        """Saved scenarios for the application come first, then one new AI row and the live files."""
        from ondemand.mobile_gate import parse_validate
        from ondemand.saved_tests import load_scenarios

        application, _, remainder = parse_validate(text)
        application = application or "storefront"
        ticket = next((word for word in remainder.split() if re.fullmatch(r"[A-Z][A-Z0-9]+-\d+", word)), "QH-000")
        saved = load_scenarios(self.saved_dir, application)
        fresh = {"id": "new", "title": f"Check {ticket}", "priority": "P1", "action": "generate"}
        titles = {row["title"] for row in saved}
        scenarios = saved + ([] if fresh["title"] in titles else [fresh])
        return {
            "ticket": ticket,
            "tests": self._live_files(),
            "plan": {"scenarios": scenarios, "triage": {"app": application}},
        }

    def start(self, job, request) -> tuple[int, str]:
        if not os.path.isdir(self.canary_dir):
            raise RunnerError(f"Canary checkout not found: {self.canary_dir}")
        folder = self.runs_dir / str(job.id)
        folder.mkdir(parents=True, exist_ok=True)
        for name in ("exit_code", "cancelled"):
            leftover = folder / name
            if leftover.exists():
                leftover.unlink()
        chosen = [item for item in (getattr(request, "tests", ()) or ()) if item]
        if getattr(request, "plan_job_id", None) and not chosen:
            (folder / "pid").write_text("0")
            (folder / "tests.txt").write_text("")
            (folder / "pytest.log").write_text(
                "No catalog test matched this ticket. AI-written scenarios stay on the plan.\n")
            (folder / "title.txt").write_text(f"{request.public_id} · {_run_title(request)}")
            (folder / "exit_code").write_text("0")
            return job.id, self.status_url(job.id)
        env = {k: v for k, v in os.environ.items() if k not in ("CI", "CANARY_NOTIFY")}
        env["CANARY_HISTORY_DIR"] = str(folder / "history")
        env["QH_REQUEST_ID"] = request.public_id
        process = subprocess.Popen(
            ["sh", "-c", '"$@" > "$QH_RUN_DIR/pytest.log" 2>&1; echo $? > "$QH_RUN_DIR/exit_code"',
             "qh-run", *(self.command or self._canary_command(chosen))],
            cwd=self.canary_dir,
            env={**env, "QH_RUN_DIR": str(folder)},
            start_new_session=True,
        )
        (folder / "pid").write_text(str(process.pid))
        if not self.command:
            (folder / "tests.txt").write_text("\n".join(chosen or self._live_files()))
        (folder / "title.txt").write_text(f"{request.public_id} · {_run_title(request)}")
        self._processes[job.id] = process
        return job.id, self.status_url(job.id)

    def status_url(self, job_id: int) -> str:
        return f"{self.base_url}/status/{job_id}"

    def live_counts(self, run_id: int, tests: tuple = ()) -> dict | None:
        """Test counts and the current step from the local pytest log."""
        folder = self.runs_dir / str(run_id)
        log_file = folder / "pytest.log"
        if not log_file.exists():
            return None
        log = log_file.read_text(errors="replace")
        listed = folder / "tests.txt"
        files = listed.read_text().split() if listed.exists() else self._live_files()
        if tests:
            wanted = set(tests)
            files = [path for path in files if path in wanted or path.split("::")[0] in wanted]
        counts = run_counts(area_progress(files, log, finished=False), log)
        counts["step"] = current_step(log)
        return counts

    def queued_page(self, title: str, note: str, tests: tuple = (), plan: dict | None = None) -> str:
        rows = area_progress(self._live_files(), "", finished=False)
        return render_status_page(title, "queued", rows, note, [], refresh=True)

    def _live_files(self) -> list[str]:
        """Storefront live scenarios only: tests/overview covers another app, unit tests are not product checks."""
        live = [str(p.relative_to(self.canary_dir)) for p in Path(self.canary_dir, "tests").glob("*_live.py")]
        return in_area_order(live)

    def _canary_command(self, files: list[str] | None = None) -> list[str]:
        return [os.path.join(self.canary_dir, ".venv", "bin", "python"), "-m", "pytest",
                *(files or self._live_files()), "-v"]

    def _rows(self, folder: Path, finished: bool) -> list[dict]:
        log_file = folder / "pytest.log"
        log = log_file.read_text(errors="replace") if log_file.exists() else ""
        listed = folder / "tests.txt"
        files = listed.read_text().split() if listed.exists() else self._live_files()
        return self._with_evidence(folder, area_progress(files, log, finished))

    def _with_evidence(self, folder: Path, rows: list[dict]) -> list[dict]:
        """Each test links its video, screenshot, trace, and the run log when those files exist."""
        saved = {}
        evidence = folder / "evidence.json"
        if evidence.exists():
            try:
                saved = {item["nodeid"]: item for item in json.loads(evidence.read_text())}
            except (ValueError, KeyError):
                saved = {}
        log_url = self._url(folder.name, "pytest.log") if (folder / "pytest.log").exists() else None
        for row in rows:
            for test in row["tests"]:
                item = saved.get(test.get("nodeid"), {})
                links = []
                for label, key in (("Video", "video"), ("Screenshot", "screenshot"), ("Trace", "trace")):
                    rel = item.get(key)
                    if rel and (folder / rel).is_file():
                        links.append((label, self._url(folder.name, rel)))
                if log_url:
                    links.append(("Log", log_url))
                if links:
                    test["links"] = links
        return rows

    def status_page(self, run_id: int, title: str = "", refresh: bool | None = None, tests: tuple = (),
                    plan: dict | None = None) -> str | None:
        folder = self.runs_dir / str(run_id)
        if not (folder / "pid").exists():
            return None
        exit_file = folder / "exit_code"
        finished = self._exit_is_current(folder)
        rows = self._rows(folder, finished)
        states = [test["status"] for row in rows for test in row["tests"]]
        if (folder / "cancelled").exists() and finished:
            overall = "cancelled"
        elif not finished:
            overall = "running"
        elif "failed" in states:
            overall = "failed"
        elif "passed" in states:
            overall = "passed"
        else:
            overall = "passed" if exit_file.read_text().strip() == "0" else "failed"
        title = (folder / "title.txt").read_text().strip() if (folder / "title.txt").exists() else f"Run {run_id}"
        started = (folder / "pid").stat().st_mtime
        minutes = round(((exit_file.stat().st_mtime if finished else time.time()) - started) / 60)
        elapsed = f"Started {time.strftime('%-I:%M %p', time.localtime(started)).lower()} · {minutes} min" \
            + ("" if finished else " so far")
        links = [("Logs", self._url(run_id, "pytest.log"))]
        if (folder / "evidence.json").is_file() or _newest(folder / "history" / "index.json"):
            links.append(("Detailed report", f"{self.base_url}/report/{run_id}"))
        return render_status_page(title, overall, rows, elapsed, links, refresh=not finished)

    def finished(self, run_id: int) -> bool:
        folder = self.runs_dir / str(run_id)
        if self._exit_is_current(folder):
            return True
        process = self._processes.get(run_id)
        if process is not None:
            code = process.poll()
            alive = code is None
        else:
            code = None
            alive = _alive(folder / "pid")
        if alive:
            return False
        # Killed together with its shell (cancel), so nothing wrote exit_code.
        (folder / "exit_code").write_text(str(code if code is not None else -1))
        self._processes.pop(run_id, None)
        return True

    def _exit_is_current(self, folder: Path) -> bool:
        """An exit code left by an earlier run must not fail the one that just started."""
        exit_file = folder / "exit_code"
        pid_file = folder / "pid"
        if not exit_file.is_file() or not pid_file.is_file():
            return False
        return exit_file.stat().st_mtime >= pid_file.stat().st_mtime - 1

    def result(self, run_id: int, tests: tuple = ()) -> CanaryResult:
        folder = self.runs_dir / str(run_id)
        log_url = self._url(run_id, "pytest.log")
        if (folder / "cancelled").exists():
            return CanaryResult("cancelled", reason="The local run was cancelled.", job_url=log_url)
        exit_code = (folder / "exit_code").read_text().strip()
        run = _newest(folder / "history" / "index.json")
        report_url = self._report_url(run_id, folder, run)
        result = summarize(run, "success" if exit_code == "0" else "failed", log_url, report_url)
        log = folder / "pytest.log"
        counts = pytest_summary(log.read_text(errors="replace")) if log.exists() else None
        if counts:
            # One count per scenario; the canary's own categories also count sub-checks.
            result = replace(result, categories={}, **counts)
            if run is None:
                # No canary history (e.g. everything skipped): the scenario counts decide.
                result = replace(result, status=_status(counts, "success" if exit_code == "0" else "failed"),
                                 reason=None)
        return result

    def _report_url(self, run_id: int, folder: Path, run: dict | None) -> str | None:
        """The finished HTML report. Shop runs keep it in evidence.json, not history/index.json."""
        if run is None and not (folder / "evidence.json").is_file():
            return None
        built = None
        try:
            built = self.report_path(run_id)
        except Exception:
            log.exception("run %s report not built", run_id)
        if built:
            return f"{self.base_url}/runs/{built}"
        return f"{self.base_url}/report/{run_id}"

    def report_path(self, run_id: int, details: list[str] | None = None) -> str | None:
        """Path under /runs of this run's QualityHub report, written on first use; the canary's report if that fails."""
        folder = self.runs_dir / str(run_id)
        if (folder / "evidence.json").exists():
            built = self._build_evidence_report(run_id, folder, details)
            if built:
                return built
        run = _newest(folder / "history" / "index.json")
        if not run:
            return None
        built = self._build_report(run_id, folder, run, details)
        if built:
            return built
        if not (folder / "history" / run["run_id"] / "report.html").exists():
            return None
        source = folder / "history" / run["run_id"] / "report.html"
        target = source.with_name("qualityhub-report.html")
        if details or not target.exists() or target.stat().st_mtime < source.stat().st_mtime:
            title = (folder / "title.txt").read_text().strip() if (folder / "title.txt").exists() else f"Run {run_id}"
            public_id, _, subtitle = title.partition(" · ")
            log = folder / "pytest.log"
            counts = pytest_summary(log.read_text(errors="replace")) if log.exists() else None
            page = rebrand(source.read_text(errors="replace"), public_id, subtitle,
                           counts["duration_seconds"] if counts else None, counts["total"] if counts else None,
                           run.get("total"), self.status_url(run_id), details,
                           f"{self.base_url}/runs/{run_id}/history/{run['run_id']}/")
            if page is None:
                return f"{run_id}/history/{run['run_id']}/report.html"
            target.write_text(page)
        return f"{run_id}/history/{run['run_id']}/{target.name}"

    def _build_evidence_report(self, run_id: int, folder: Path, details: list[str] | None) -> str | None:
        """The full report: one card per shop check, with its screenshot, video, and trace."""
        results = _results_from_evidence(folder)
        if not results:
            return None
        (folder / "results.json").write_text(json.dumps(results))
        title = (folder / "title.txt").read_text().strip() if (folder / "title.txt").exists() else f"Run {run_id}"
        public_id, _, subtitle = title.partition(" · ")
        log = folder / "pytest.log"
        counts = pytest_summary(log.read_text(errors="replace")) if log.exists() else None
        recorded = datetime.fromtimestamp((folder / "exit_code").stat().st_mtime, timezone.utc).isoformat() \
            if (folder / "exit_code").exists() else None
        meta = ReportMeta(public_id=public_id or f"Run {run_id}", subtitle=subtitle or public_id,
                          details=details or [], status_url=self.status_url(run_id), generated_at=recorded,
                          duration_seconds=counts["duration_seconds"] if counts else None)
        index = build_report(folder, meta, load_expectations(), f"{self.base_url}/runs/{run_id}/")
        return f"{run_id}/report/index.html" if index else None

    def _build_report(self, run_id: int, folder: Path, run: dict, details: list[str] | None) -> str | None:
        """QualityHub's own report; None for runs from before the canary wrote results.json."""
        title = (folder / "title.txt").read_text().strip() if (folder / "title.txt").exists() else f"Run {run_id}"
        public_id, _, subtitle = title.partition(" · ")
        log = folder / "pytest.log"
        counts = pytest_summary(log.read_text(errors="replace")) if log.exists() else None
        meta = ReportMeta(public_id=public_id, subtitle=subtitle, details=details or [],
                          status_url=self.status_url(run_id), generated_at=run.get("recorded_at"),
                          duration_seconds=counts["duration_seconds"] if counts else run.get("duration_seconds"))
        index = build_report(folder / "history" / run["run_id"], meta, load_expectations(),
                             f"{self.base_url}/runs/{run_id}/history/{run['run_id']}/")
        return f"{run_id}/history/{run['run_id']}/report/index.html" if index else None

    def cancel(self, run_id: int) -> None:
        folder = self.runs_dir / str(run_id)
        (folder / "cancelled").write_text("")
        try:
            os.killpg(int((folder / "pid").read_text()), signal.SIGTERM)
        except (FileNotFoundError, ProcessLookupError, ValueError):
            pass

    def _url(self, run_id: int, path: str) -> str:
        return f"{self.base_url}/runs/{run_id}/{path}"


_OUTCOME = re.compile(r"^(tests/\S+\.py)::(test_\S+) (PASSED|FAILED|ERROR|SKIPPED)", re.M)
_SHOP_STEPS = {
    "open_the_store_and_explore_the_home_page": ["Open the store", "Look at the home page"],
    "search_for_headphones": ["Open the store", "Search for headphones"],
    "add_the_first_headphone_to_the_cart": ["Open the store", "Search for headphones", "Open the first product", "Add it to the cart"],
    "remove_the_headphone_from_the_cart": ["Open the store", "Search for headphones", "Add the first product to the cart", "Remove it from the cart"],
    "reach_checkout_and_leave_before_payment": ["Open the store", "Search for headphones", "Add the first product to the cart", "Open checkout", "Leave before payment"],
    "the_cart_badge_shows_ninety_nine_items": ["Open the store", "Read the cart badge"],
}


def _results_from_evidence(folder: Path) -> list[dict]:
    """One report row per recorded check. A failure keeps the error, the steps, and the trace."""
    try:
        saved = json.loads((folder / "evidence.json").read_text())
    except (OSError, ValueError):
        return []
    log = (folder / "pytest.log").read_text(errors="replace") if (folder / "pytest.log").exists() else ""
    outcome = {f"{match.group(1)}::{match.group(2)}": match.group(3) for match in _OUTCOME.finditer(log)}
    about = "A public store visit. The checks open the store, search, use the cart, and leave before payment."
    rows = []
    for item in saved:
        node = str(item.get("nodeid") or "")
        name = node.split("::")[-1].removeprefix("test_")
        state = outcome.get(node, "PASSED" if item.get("passed", True) else "FAILED")
        passed = state == "PASSED"
        skipped = state == "SKIPPED"
        error = item.get("error") if not passed else None
        rows.append({
            "scenario_name": name,
            "passed": passed,
            "skipped": skipped,
            "error": error,
            "category": "public shop",
            "set_label": "amazon.com",
            "category_description": about,
            "duration_ms": item.get("duration_ms"),
            "screenshot_path": item.get("screenshot"),
            "video_path": item.get("video"),
            "trace_path": item.get("trace"),
            "developer_details": None if passed or skipped else _shop_bug(name, error or "not recorded"),
        })
    return rows


def _shop_bug(name: str, error: str) -> str:
    steps = list(_SHOP_STEPS.get(name, ["Open the store", name.replace("_", " ")]))
    steps[-1] += "  <- failed here"
    first = next((line.strip() for line in error.splitlines() if line.strip()), "not recorded")
    lines = [
        f"Check: {name}",
        f"Failed at (UTC): {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')}",
        f"Error: {first}",
        "Steps to reproduce:",
        *(f"  {number}. {step}" for number, step in enumerate(steps, start=1)),
    ]
    return "\n".join(lines)


def _run_title(request) -> str:
    """The report heading names the application under test."""
    if getattr(request, "plan_ticket", None):
        return f"{request.plan_ticket} validation · {getattr(request, 'environment', 'staging').title()}"
    named = APPLICATIONS.get(getattr(request, "application", None))
    if named:
        return named[0]
    return load_catalog()["test_types"].get(getattr(request, "test_type", ""), {}).get("name", "Canary run")


def _alive(pid_file: Path) -> bool:
    try:
        os.kill(int(pid_file.read_text()), 0)
    except (FileNotFoundError, ProcessLookupError, ValueError):
        return False
    except PermissionError:
        return True
    return True


def _newest(index_path: Path) -> dict | None:
    try:
        entries = json.loads(index_path.read_text())
    except (FileNotFoundError, ValueError):
        return None
    dated = [(when, e) for e in entries if (when := _parse(e.get("recorded_at")))]
    return max(dated, key=lambda pair: pair[0], default=(None, None))[1]
