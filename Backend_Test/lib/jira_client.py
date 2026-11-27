"""Uploads a local file as a real Jira attachment. Ported from
Frontend_Test/src/frontend_test/jira_client.py -- owned here,
not imported cross-repo, matching that project's own no-cross-repo-runtime-
dependency principle.
"""

import os

import requests

# Jira rejecting the file itself (too large, wrong type, malformed) -- an
# expected outcome callers must have a fallback for, not an error.
_UPLOAD_REJECTED_STATUS_CODES = frozenset({400, 413, 415})


def upload_attachment(issue_key, file_path, base_url=None, email=None, api_token=None):
    """Uploads file_path as an attachment on issue_key. Returns the
    attachment's content URL, or None if the file doesn't exist locally or
    Jira rejects the file itself (400/413/415 -- size or type). Any other
    failure (auth, network, server error) raises rather than returning
    None -- a broken token must not look identical to an expected
    size-limit rejection."""
    if not os.path.isfile(file_path):
        return None

    base_url = (base_url or os.environ["JIRA_BASE_URL"]).rstrip("/")
    email = email or os.environ["ATLASSIAN_EMAIL"]
    api_token = api_token or os.environ["ATLASSIAN_API_TOKEN"]

    url = f"{base_url}/rest/api/3/issue/{issue_key}/attachments"
    file_name = os.path.basename(file_path)
    with open(file_path, "rb") as fh:
        response = requests.post(
            url,
            headers={"X-Atlassian-Token": "no-check"},
            files={"file": (file_name, fh)},
            auth=(email, api_token),
            timeout=60,
        )
    if response.status_code in _UPLOAD_REJECTED_STATUS_CODES:
        return None
    response.raise_for_status()
    attachment_id = response.json()[0]["id"]
    return f"{base_url}/rest/api/3/attachment/content/{attachment_id}"
