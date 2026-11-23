"""Cancel asks the run to stop after the current test, so it still ends with its real report."""

from datetime import datetime, timedelta, timezone

from ondemand import stop_plugin
from ondemand.results import CANARY_JOB

from test_canary_poc import selection
from test_results_and_cancel import JOB_URL, OLD, ResultGitLab, _run, entry

STOP_JOB_ID = 902
STOPPED = entry("20261030T101500Z", "2026-10-30T10:15:00+00:00", passed=7, failed=1)


class StoppableGitLab(ResultGitLab):
    def __init__(self, stop_job=True, **kwargs):
        super().__init__(**kwargs)
        self.stop_status = "manual" if stop_job else None
        self.played = []

    def get_pipeline_jobs(self, project, pipeline_id):
        jobs = super().get_pipeline_jobs(project, pipeline_id)
        if self.stop_status:
            jobs.append({"id": STOP_JOB_ID, "name": stop_plugin.STOP_JOB, "status": self.stop_status})
        return jobs

    def play_job(self, project, job_id):
        self.played.append(job_id)
        self.stop_status = "success"
        return {"id": job_id, "status": "pending"}

    def get_job_trace(self, project, job_id):
        return "".join(f"tests/test_{i}_live.py::test_{i} PASSED\n" for i in range(8))


def test_cancel_presses_the_stop_job_instead_of_cancelling(tmp_path):
    gitlab = StoppableGitLab(index=[OLD], job_status="running")
    svc, slack, ts = _run(tmp_path, gitlab)
    assert svc.cancel("U_REQ", svc.channel, ts) is None
    assert gitlab.played == [STOP_JOB_ID] and gitlab.cancelled == []
    assert "after the current test" in slack.replies[-1]["text"]


def test_a_pipeline_without_the_stop_job_is_cancelled_as_before(tmp_path):
    gitlab = StoppableGitLab(stop_job=False, index=[OLD], job_status="running")
    svc, slack, ts = _run(tmp_path, gitlab)
    assert svc.cancel("U_REQ", svc.channel, ts) is None
    assert gitlab.played == [] and gitlab.cancelled == [101]


def test_a_stopped_run_keeps_its_report_and_says_how_far_it_got(tmp_path):
    gitlab = StoppableGitLab(index=[OLD, STOPPED], job_status="running")
    svc, slack, ts = _run(tmp_path, gitlab)
    tests = tmp_path / "tests"
    tests.mkdir()
    for i in range(10):
        (tests / f"test_{i}_live.py").write_text("")
    svc.runner.tests_dir = tests
    svc.cancel("U_REQ", svc.channel, ts)
    gitlab.job_status = "success"
    gitlab.scripted = ["success"]
    svc.poll()
    text = slack.replies[-1]["text"]
    assert "Cancelled" in text and "Stopped after 8 of 10 tests, as asked." in text
    assert "ci.example.com" in text and "View detailed report" in text


def test_a_run_that_does_not_stop_is_cancelled_after_ten_minutes(tmp_path, monkeypatch):
    gitlab = StoppableGitLab(index=[OLD], job_status="running")
    svc, slack, ts = _run(tmp_path, gitlab)
    svc.cancel("U_REQ", svc.channel, ts)
    gitlab.scripted = ["running", "running"]
    svc.poll()
    assert gitlab.cancelled == []
    job = svc.store.jobs(svc.store.get_public("QH-1001").id)[0]
    old = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
    svc.store.conn.execute("UPDATE jobs SET cancel_requested_at = ? WHERE id = ?", (old, job.id))
    svc.store.conn.commit()
    svc.poll()
    assert gitlab.cancelled == [101]


# --- the pytest plugin in the CI job ---

def env(**extra):
    return {"QH_REQUEST_ID": "QH-1", "CI_API_V4_URL": "https://ci.example.com/api/v4", "CI_PROJECT_ID": "7",
            "CI_PIPELINE_ID": "101", "GITLAB_READ_TOKEN": "t", **extra}


def jobs(status):
    return [{"name": CANARY_JOB, "status": "running"}, {"name": stop_plugin.STOP_JOB, "status": status}]


def test_plugin_stops_once_the_stop_job_was_pressed():
    assert not stop_plugin.stop_requested(env(), lambda url, token: jobs("manual"))
    assert stop_plugin.stop_requested(env(), lambda url, token: jobs("pending"))
    assert stop_plugin.stop_requested(env(), lambda url, token: jobs("success"))
    assert not stop_plugin.stop_requested(env(), lambda url, token: jobs("skipped"))


def test_a_run_that_ends_without_a_press_is_not_cancelled(tmp_path):
    gitlab = StoppableGitLab(index=[OLD, STOPPED], job_status="success", scripted=["success"])
    gitlab.stop_status = "skipped"  # GitLab can skip an unpressed manual job once the pipeline ends
    svc, slack, ts = _run(tmp_path, gitlab)
    svc.poll()
    assert "Stopped after" not in slack.replies[-1]["text"] and "Cancelled" not in slack.replies[-1]["text"]


def test_plugin_reads_its_own_pipeline_with_the_read_token():
    seen = []
    stop_plugin.stop_requested(env(), lambda url, token: seen.append((url, token)) or [])
    assert seen == [("https://ci.example.com/api/v4/projects/7/pipelines/101/jobs?per_page=100", "t")]


def test_plugin_keeps_running_without_settings_or_when_gitlab_fails():
    def boom(url, token):
        raise OSError("down")

    assert not stop_plugin.stop_requested(env(GITLAB_READ_TOKEN=""), lambda url, token: jobs("success"))
    assert not stop_plugin.stop_requested({}, lambda url, token: jobs("success"))
    assert not stop_plugin.stop_requested(env(), boom)
