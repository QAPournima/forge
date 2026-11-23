"""Create and read GitLab pipelines. Callers pass an allowlisted variable map."""

import json
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen


class GitLabError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class GitLabClient:
    def __init__(self, token: str, api_base: str = "https://ci.example.com/api/v4"):
        self.token = token.strip()
        self.api_base = api_base.rstrip("/")

    def create_pipeline(self, project: str, ref: str, variables: dict) -> dict:
        if not self.token:
            raise GitLabError(401, "GITLAB_TOKEN is not set")
        body = {
            "ref": ref,
            "variables": [{"key": key, "value": value} for key, value in variables.items()],
        }
        return self._json("POST", f"/projects/{quote(project, safe='')}/pipeline", body)

    def get_pipeline(self, project: str, pipeline_id: int) -> dict:
        if not self.token:
            raise GitLabError(401, "GITLAB_TOKEN is not set")
        return self._json("GET", f"/projects/{quote(project, safe='')}/pipelines/{pipeline_id}")

    def get_pipeline_jobs(self, project: str, pipeline_id: int) -> list[dict]:
        if not self.token:
            raise GitLabError(401, "GITLAB_TOKEN is not set")
        return self._json("GET", f"/projects/{quote(project, safe='')}/pipelines/{pipeline_id}/jobs")

    def get_job_artifact(self, project: str, job_id: int, path: str) -> bytes:
        if not self.token:
            raise GitLabError(401, "GITLAB_TOKEN is not set")
        return self._raw("GET", f"/projects/{quote(project, safe='')}/jobs/{job_id}/artifacts/{path}")

    def get_job_trace(self, project: str, job_id: int) -> str:
        if not self.token:
            raise GitLabError(401, "GITLAB_TOKEN is not set")
        return self._raw("GET", f"/projects/{quote(project, safe='')}/jobs/{job_id}/trace").decode(errors="replace")

    def get_job_artifacts_archive(self, project: str, job_id: int) -> bytes:
        if not self.token:
            raise GitLabError(401, "GITLAB_TOKEN is not set")
        return self._raw("GET", f"/projects/{quote(project, safe='')}/jobs/{job_id}/artifacts")

    def cancel_pipeline(self, project: str, pipeline_id: int) -> dict:
        if not self.token:
            raise GitLabError(401, "GITLAB_TOKEN is not set")
        return self._json("POST", f"/projects/{quote(project, safe='')}/pipelines/{pipeline_id}/cancel")

    def play_job(self, project: str, job_id: int) -> dict:
        if not self.token:
            raise GitLabError(401, "GITLAB_TOKEN is not set")
        return self._json("POST", f"/projects/{quote(project, safe='')}/jobs/{job_id}/play")

    def _json(self, method: str, path: str, body: dict | None = None):
        return json.loads(self._raw(method, path, body).decode())

    def _raw(self, method: str, path: str, body: dict | None = None) -> bytes:
        data = None if body is None else json.dumps(body).encode()
        request = Request(
            self.api_base + path,
            data=data,
            method=method,
            headers={"PRIVATE-TOKEN": self.token, "Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=20) as response:
                return response.read()
        except HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            raise GitLabError(exc.code, detail or f"GitLab HTTP {exc.code}") from None
