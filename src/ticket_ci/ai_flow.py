"""What the AI validate flow shares between the CI job and the local entry point."""

from __future__ import annotations

import os

# The test process never gets these; GITLAB_READ_TOKEN stays for the stop plugin.
STRIP_ENV = ("ANTHROPIC_API_KEY", "QA_LLM_API_KEY", "QA_LLM_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN",
             "ATLASSIAN_EMAIL", "ATLASSIAN_API_TOKEN", "PROJECT_READ_TOKEN", "GITLAB_TOKEN",
             "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SLACK_TOKEN", "CI_JOB_TOKEN")


def pytest_env(environ=os.environ) -> dict:
    # Set to "" rather than deleted: load_dotenv(override=False) would bring a deleted key back from .env.
    return {**environ, **{k: "" for k in STRIP_ENV}}
