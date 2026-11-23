"""Read one QualityHub CI run's result from its job artifacts.

The qualityhub-run job's status and history/index.json decide the result: a
pipeline can end green while scenarios failed.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime
from ondemand.gitlab import GitLabError

CANARY_JOB = "qualityhub-run"
STOP_JOB = "qualityhub-stop"  # manual job QualityHub presses to stop a run after the current test
_NOT_PRESSED = {"manual", "created", "skipped"}


def stop_pressed(job: dict | None) -> bool:
    return bool(job) and job.get("status") not in _NOT_PRESSED
INDEX_PATH = "history/index.json"


@dataclass
class CanaryResult:
    status: str
    reason: str | None = None
    total: int = 0
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    by_test: bool = False  # validate runs: counts are per test file
    scenarios: dict | None = None  # validate runs with AI rows: {total, passed, failed, skipped} over every planned scenario
    duration_seconds: int | None = None
    categories: dict = field(default_factory=dict)
    failures: list = field(default_factory=list)
    report_url: str | None = None
    job_url: str | None = None

    def to_json(self) -> str:
        return json.dumps(self.__dict__)


def read_canary_result(gitlab, project: str, pipeline_id: int) -> CanaryResult:
    jobs = gitlab.get_pipeline_jobs(project, pipeline_id)
    job = next((j for j in jobs if j.get("name") == CANARY_JOB), None)
    if job is None:
        return CanaryResult("not_configured", reason=f"The pipeline has no {CANARY_JOB} job.")
    job_url = job.get("web_url")
    if job.get("status") == "canceled":
        return CanaryResult("cancelled", reason="The canary job was cancelled.", job_url=job_url)

    run = _this_run(gitlab, project, job)
    report_url = _report_url(gitlab, project, job, run["run_id"]) if run else None
    return summarize(run, job.get("status"), job_url, report_url)


def _report_url(gitlab, project: str, job: dict, run_id: str) -> str:
    """QualityHub's report when the job built it, else the canary's own page."""
    folder = _artifacts_url(job.get("web_url") or "", f"history/{run_id}")
    try:
        gitlab.get_job_artifact(project, job["id"], f"history/{run_id}/report/index.html")
    except GitLabError:
        return f"{folder}/report.html"
    return f"{folder}/report/index.html"


def _artifacts_url(job_url: str, path: str) -> str:
    """HTML artifacts stay on the job's own file page."""
    return f"{job_url}/artifacts/file/{path}"


def summarize(run: dict | None, job_status: str | None, job_url: str | None,
              report_url: str | None) -> CanaryResult:
    """One run's index.json entry (or None) plus how its process ended."""
    if run is None:
        return CanaryResult(
            "failed",
            reason=f"No results from this run in {INDEX_PATH} (job {job_status}).",
            job_url=job_url,
            report_url=report_url,
        )
    result = CanaryResult(
        _status(run, job_status),
        total=run.get("total", 0),
        passed=run.get("passed", 0),
        failed=run.get("failed", 0),
        skipped=run.get("skipped", 0),
        duration_seconds=run.get("duration_seconds"),
        categories=run.get("categories") or {},
        report_url=report_url,
        job_url=job_url,
    )
    if result.status == "failed" and result.failed == 0:
        result.reason = "The canary job failed after recording its results."
    return result


def _this_run(gitlab, project: str, job: dict) -> dict | None:
    """The job restores older history first, so only an entry written after it started counts."""
    try:
        index = json.loads(gitlab.get_job_artifact(project, job["id"], INDEX_PATH))
    except (GitLabError, ValueError):
        return None
    started = _parse(job.get("started_at"))
    if started is None:
        return None
    runs = [(when, r) for r in index if (when := _parse(r.get("recorded_at"))) and when > started]
    return max(runs, key=lambda pair: pair[0], default=(None, None))[1]


def _status(run: dict, job_status: str | None) -> str:
    if run.get("failed", 0) > 0 or job_status == "failed":
        return "failed"
    if run.get("passed", 0) > 0:
        return "passed"
    return "skipped"


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
