"""pytest plugin for qualityhub-run: stop after the current test once QualityHub presses the qualityhub-stop job.

The run then ends normally, so the canary still writes its history and the report is built and kept.
"""

import json
import os
from urllib.request import Request, urlopen

import pytest

from ondemand.results import STOP_JOB, stop_pressed


STOP_ENV = ("QH_REQUEST_ID", "CI_API_V4_URL", "CI_PROJECT_ID", "CI_PIPELINE_ID", "GITLAB_READ_TOKEN")


def _get_jobs(url: str, token: str) -> list[dict]:
    with urlopen(Request(url, headers={"PRIVATE-TOKEN": token}), timeout=10) as response:
        return json.loads(response.read().decode())


def stop_requested(env=os.environ, get_jobs=_get_jobs) -> bool:
    """False whenever it can't tell: a failed check must never stop a run."""
    if not all(env.get(name) for name in STOP_ENV):
        return False
    url = f"{env['CI_API_V4_URL']}/projects/{env['CI_PROJECT_ID']}/pipelines/{env['CI_PIPELINE_ID']}/jobs?per_page=100"
    try:
        jobs = get_jobs(url, env["GITLAB_READ_TOKEN"])
    except (OSError, ValueError):
        return False
    return any(j.get("name") == STOP_JOB and stop_pressed(j) for j in jobs)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    yield
    if nextitem is not None and stop_requested():
        item.session.shouldstop = "Stopped from QualityHub after this test."
