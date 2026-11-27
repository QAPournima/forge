# Preview + Post-Merge Rerun Automation — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an opt-in (`CANARY_AUTO_RERUN=1`) automated assist to the `qa-validation-in-dev` skill's preview and post-merge steps: find the target, rerun the dev's script, and upload evidence to both the GitLab MR and the ticket's Jira comment (real attachment, not just a link) — with a fallback to a link if Jira rejects the video.

**Architecture:** A new `src/frontend_test/jira_client.py` provides a thin, injectable-session Jira REST client (`upload_attachment`, `post_comment`) plus three pure helper functions (`parse_ticket_key`, `build_validation_comment_text`, `video_attachment_or_fallback_line`). Everything else is a new "Automated mode" section in `.claude/skills/qa-validation-in-dev/SKILL.md` — procedural steps for Claude to follow, calling into `jira_client.py`, not a standalone orchestration script. No change to `html_report.py`/`history_store.py` (report UI redesign in progress separately) or the 24/7 scheduled canary.

**Tech Stack:** Python 3.11, `requests` (already a transitive Playwright dependency; add explicitly to `requirements.txt` since this is the first *direct* use of it), pytest, this project's own hand-written-fake test convention (no `unittest.mock` — see below).

## Global Constraints

- **Off by default, everywhere.** `CANARY_AUTO_RERUN` unset or `0` → zero behavior change to the existing manual skill. This must be true after every task, not just the last one.
- **Draft before posting, no exceptions.** Every MR comment, Jira comment, and Slack self-note is shown in full and requires explicit go-ahead before posting — this is Claude-in-the-loop behavior described in the skill file, not something a task automates away.
- **Port, don't import.** `jira_client.py` is a trimmed, owned copy of `aiqa-messaging-test/auto_qa/jira_client.py` — no cross-repo runtime dependency, matching this project's existing "Design note" in `README.md`.
- **Test style: hand-written fakes, not `unittest.mock`.** This project's existing suite (`tests/test_runner.py`) never uses `unittest.mock`, even though `jira_client.py`'s upstream test file in `aiqa-messaging-test` does. Decision for this plan: stay consistent with *this* project's own convention. `JiraClient` takes an injectable `session` object (defaults to a real `requests.Session()`); tests pass a hand-written `FakeSession`, the same DI-over-mocking-library pattern `runner.py` already uses for `browser`/`context`.
- **Never touch `html_report.py`, `history_store.py`.** Report/overview UI redesign is in progress separately (see project memory) — no task in this plan modifies those files.
- **Every task's own worktree.** Per this project's established practice this session: never edit the shared main checkout directly. Each task below starts with its own `git worktree add`.
- **TDD, strictly.** Every code task is RED (write test, confirm it fails for the right reason) → GREEN (minimal implementation) → REFACTOR (clean up, stay green). No production code before a failing test exists for it.

---

## File Structure

| File | Responsibility |
|---|---|
| `src/frontend_test/jira_client.py` | New. `JiraClient` (REST client: upload attachment, post comment) + 3 pure helpers (parse ticket key, build comment text, pick video-or-fallback line). |
| `tests/test_jira_client.py` | New. Unit tests for everything above, hand-written `FakeSession`/`FakeResponse`. |
| `.claude/skills/qa-validation-in-dev/SKILL.md` | Modified. New "Automated mode (opt-in)" section. |
| `.claude/skills/review-comment-live-verification/SKILL.md` | Modified. Corrects the stale "no Jira attachment tool" row in its quick-reference table. |
| `.env.example` | Modified. New vars: `CANARY_AUTO_RERUN`, `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`, `SLACK_SELF_NOTE_ENABLED`, `SLACK_SELF_USER_ID`. |
| `requirements.txt` | Modified. Add `requests` explicitly (currently only a transitive dependency via Playwright). |

---

### Task 1: `jira_client.py` — Jira REST client + comment-building helpers

**Files:**
- Create: `src/frontend_test/jira_client.py`
- Create: `tests/test_jira_client.py`
- Modify: `requirements.txt`

**Interfaces:**
- Produces: `JiraClient(base_url: str, email: str, api_token: str, session: requests.Session | None = None)`, with methods `upload_attachment(self, issue_key: str, file_path: str) -> str | None` and `post_comment(self, issue_key: str, body_text: str) -> str`.
- Produces: `parse_ticket_key(mr_title: str) -> str | None`
- Produces: `build_validation_comment_text(*, ticket_key: str, ticket_summary: str, tested_on: str, date: str, description: str, screenshot_url: str, actual_result_note: str, passed: bool, video_line: str, stage: str, timestamp: str) -> str`
- Produces: `video_attachment_or_fallback_line(video_jira_url: str | None, gitlab_mr_url: str) -> str`
- Later tasks (2, 3) call these by name — do not rename without updating them.

- [ ] **Step 1: Set up the worktree**

```bash
cd /Users/pournima/Documents/Messaging-dev/Frontend_Test
git fetch origin mr6-preview-postmerge-automation
git worktree add -b mr9-jira-client /tmp/mr9-jira-client-wt origin/mr6-preview-postmerge-automation
cd /tmp/mr9-jira-client-wt
python3 -m venv .venv && .venv/bin/pip install --quiet -r requirements.txt
```

- [ ] **Step 2: Add `requests` to `requirements.txt`**

Current `requirements.txt`:
```
playwright>=1.47,<2
pytest>=8.0,<9
python-dotenv>=1.0,<2
requests>=2.31,<3
```

`requests>=2.31,<3` is likely already present (Playwright pulls it in transitively) — open the file and confirm. If the line is missing, add it. If present, no change needed for this step.

- [ ] **Step 3: Write the failing tests for `JiraClient.upload_attachment`**

Create `tests/test_jira_client.py`:

```python
"""Unit tests for jira_client.py -- a thin, injectable-session Jira REST
client ported from aiqa-messaging-test/auto_qa/jira_client.py, trimmed to
just what the preview/post-merge automation needs. Uses this project's own
hand-written-fake convention (see tests/test_runner.py), not
unittest.mock, even though the upstream repo's own test file does --
deliberate choice, see the plan doc's Global Constraints.
"""

import pytest

from frontend_test.jira_client import (
    JiraClient,
    build_validation_comment_text,
    parse_ticket_key,
    video_attachment_or_fallback_line,
)


class FakeResponse:
    def __init__(self, json_data=None, raise_error=None):
        self._json_data = json_data if json_data is not None else {}
        self._raise_error = raise_error

    def raise_for_status(self):
        if self._raise_error is not None:
            raise self._raise_error

    def json(self):
        return self._json_data


class FakeSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.post_calls = []

    def post(self, url, **kwargs):
        self.post_calls.append({"url": url, **kwargs})
        if not self._responses:
            raise AssertionError("FakeSession.post called more times than responses were configured")
        return self._responses.pop(0)


def _client(session):
    return JiraClient(base_url="https://example.atlassian.net", email="a@b.com", api_token="tok", session=session)


def test_upload_attachment_returns_content_url_on_success(tmp_path):
    file_path = tmp_path / "screenshot.png"
    file_path.write_bytes(b"fake-png-bytes")
    session = FakeSession([FakeResponse(json_data=[{"id": "999"}])])

    result = _client(session).upload_attachment("MES-1234", str(file_path))

    assert result == "https://example.atlassian.net/rest/api/3/attachment/content/999"


def test_upload_attachment_sends_multipart_with_no_check_header(tmp_path):
    file_path = tmp_path / "screenshot.png"
    file_path.write_bytes(b"fake-png-bytes")
    session = FakeSession([FakeResponse(json_data=[{"id": "999"}])])

    _client(session).upload_attachment("MES-1234", str(file_path))

    call = session.post_calls[0]
    assert call["url"] == "https://example.atlassian.net/rest/api/3/issue/MES-1234/attachments"
    assert call["headers"] == {"X-Atlassian-Token": "no-check"}
    assert call["auth"] == ("a@b.com", "tok")
    assert "file" in call["files"]


def test_upload_attachment_returns_none_when_jira_rejects_the_file(tmp_path):
    """The size-limit case the design doc flags -- video may exceed Jira's
    attachment cap. Must not raise; callers decide the fallback."""
    file_path = tmp_path / "recording.webm"
    file_path.write_bytes(b"fake-video-bytes")
    session = FakeSession([FakeResponse(raise_error=RuntimeError("413 Payload Too Large"))])

    result = _client(session).upload_attachment("MES-1234", str(file_path))

    assert result is None


def test_upload_attachment_returns_none_when_file_does_not_exist():
    session = FakeSession([])  # no HTTP call should even be attempted

    result = _client(session).upload_attachment("MES-1234", "/no/such/file.png")

    assert result is None
    assert session.post_calls == []
```

- [ ] **Step 4: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_jira_client.py -v`
Expected: `ModuleNotFoundError: No module named 'frontend_test.jira_client'` (or collection error) — all 4 tests error out, not just fail. That confirms the module genuinely doesn't exist yet, not a typo in the test.

- [ ] **Step 5: Write the minimal implementation — `JiraClient.upload_attachment`**

Create `src/frontend_test/jira_client.py`:

```python
"""Thin Jira REST client for the preview/post-merge rerun automation.

Ported from aiqa-messaging-test/auto_qa/jira_client.py -- trimmed to just
upload_attachment() and post_comment(), the two operations this project's
automated mode needs. Owned here, not imported cross-repo, matching this
project's existing no-cross-repo-runtime-dependency principle (see
README.md's "Design note" section).
"""
from __future__ import annotations

import os
import re

import requests

_TICKET_KEY_RE = re.compile(r"^([A-Z]+-\d+):")
_PLACEHOLDER_KEY = "MES-000"


class JiraClient:
    def __init__(self, base_url: str, email: str, api_token: str, session: requests.Session | None = None):
        self.base_url = base_url.rstrip("/")
        self._auth = (email, api_token)
        self._session = session or requests.Session()

    def upload_attachment(self, issue_key: str, file_path: str) -> str | None:
        """Upload a local file as a Jira attachment. Returns the content
        URL, or None if the file doesn't exist or Jira rejects the upload
        (e.g. a size limit) -- callers must have a fallback for None, not
        assume this always succeeds."""
        if not os.path.isfile(file_path):
            return None
        url = f"{self.base_url}/rest/api/3/issue/{issue_key}/attachments"
        file_name = os.path.basename(file_path)
        try:
            with open(file_path, "rb") as fh:
                resp = self._session.post(
                    url,
                    headers={"X-Atlassian-Token": "no-check"},
                    files={"file": (file_name, fh)},
                    auth=self._auth,
                    timeout=60,
                )
            resp.raise_for_status()
            attachment_id = resp.json()[0]["id"]
            return f"{self.base_url}/rest/api/3/attachment/content/{attachment_id}"
        except Exception:  # noqa: BLE001 -- any upload failure (size, type, network) means "no attachment", not a crash
            return None
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_jira_client.py -v`
Expected: 4 passed.

- [ ] **Step 7: Write the failing tests for `JiraClient.post_comment`**

Add to `tests/test_jira_client.py`:

```python
def test_post_comment_returns_new_comment_id():
    session = FakeSession([FakeResponse(json_data={"id": "1920500"})])

    result = _client(session).post_comment("MES-1234", "some comment text")

    assert result == "1920500"


def test_post_comment_wraps_body_text_in_adf_doc():
    session = FakeSession([FakeResponse(json_data={"id": "1"})])

    _client(session).post_comment("MES-1234", "hello world")

    call = session.post_calls[0]
    assert call["url"] == "https://example.atlassian.net/rest/api/3/issue/MES-1234/comment"
    body = call["json"]["body"]
    assert body["type"] == "doc"
    assert body["content"][0]["content"][0]["text"] == "hello world"
```

- [ ] **Step 8: Run to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_jira_client.py -k post_comment -v`
Expected: `AttributeError: 'JiraClient' object has no attribute 'post_comment'` — 2 failed.

- [ ] **Step 9: Implement `post_comment`**

Add to `src/frontend_test/jira_client.py`, inside `JiraClient`:

```python
    def post_comment(self, issue_key: str, body_text: str) -> str:
        """Post a plain-text comment (minimal ADF wrapping a single
        paragraph) and return its id. Matches the real, already-working
        format seen on MES-3535's comment 1918106 -- Jira's own renderer
        applies markdown-style formatting (**bold**, ### headings, pipe
        tables) to plain text content, so body_text can contain that
        markdown directly rather than needing structured ADF nodes."""
        payload = {
            "body": {
                "type": "doc",
                "version": 1,
                "content": [{
                    "type": "paragraph",
                    "content": [{"type": "text", "text": body_text}],
                }],
            }
        }
        resp = self._session.post(
            f"{self.base_url}/rest/api/3/issue/{issue_key}/comment",
            json=payload,
            auth=self._auth,
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json()["id"]
```

- [ ] **Step 10: Run to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_jira_client.py -v`
Expected: 8 passed.

- [ ] **Step 11: Write the failing tests for `parse_ticket_key`**

Add to `tests/test_jira_client.py`:

```python
def test_parse_ticket_key_extracts_key_from_title():
    assert parse_ticket_key("MES-1234: fix the thing") == "MES-1234"


def test_parse_ticket_key_returns_none_when_no_key_prefix():
    assert parse_ticket_key("fix the thing, no ticket") is None


def test_parse_ticket_key_returns_none_for_mes_000_placeholder():
    """MES-000 is this repo's own placeholder for internal, non-ticket
    work -- see every existing commit/MR title in this repo. Must not be
    treated as a real, commentable ticket."""
    assert parse_ticket_key("MES-000: Add core canary suite") is None


def test_parse_ticket_key_handles_other_real_project_prefixes():
    assert parse_ticket_key("ENP-42: some other team's ticket") == "ENP-42"
```

- [ ] **Step 12: Run to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_jira_client.py -k parse_ticket_key -v`
Expected: `ImportError: cannot import name 'parse_ticket_key'` — 4 failed/errored.

- [ ] **Step 13: Implement `parse_ticket_key`**

Add to `src/frontend_test/jira_client.py`, at module level (below the imports, above `JiraClient`):

```python
def parse_ticket_key(mr_title: str) -> str | None:
    """Extract the leading ticket key (e.g. "MES-1234") from an MR title.
    Returns None if no key prefix is found, or if the key is this repo's
    own MES-000 placeholder for internal, non-ticket work -- either way,
    the Jira-posting step gets skipped, not attempted with a bad key."""
    match = _TICKET_KEY_RE.match(mr_title)
    if not match:
        return None
    key = match.group(1)
    if key == _PLACEHOLDER_KEY:
        return None
    return key
```

- [ ] **Step 14: Run to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_jira_client.py -v`
Expected: 12 passed.

- [ ] **Step 15: Write the failing tests for `video_attachment_or_fallback_line` and `build_validation_comment_text`**

Add to `tests/test_jira_client.py`:

```python
def test_video_attachment_or_fallback_line_uses_jira_url_when_present():
    line = video_attachment_or_fallback_line(
        "https://example.atlassian.net/rest/api/3/attachment/content/500",
        "https://ci.example.com/example/group/checks/-/merge_requests/12",
    )
    assert line == "[🎥 video](https://example.atlassian.net/rest/api/3/attachment/content/500)"


def test_video_attachment_or_fallback_line_falls_back_to_gitlab_link_when_jira_url_is_none():
    line = video_attachment_or_fallback_line(
        None,
        "https://ci.example.com/example/group/checks/-/merge_requests/12",
    )
    assert "Video too large for Jira" in line
    assert "https://ci.example.com/example/group/checks/-/merge_requests/12" in line


def test_build_validation_comment_text_matches_expected_structure():
    text = build_validation_comment_text(
        ticket_key="MES-1234",
        ticket_summary="Fix the thing",
        tested_on="Chromium (Playwright) — QualityHub Storefront — preview build",
        date="2026-09-24",
        description="Send SMS with a valid destination number should succeed",
        screenshot_url="https://example.atlassian.net/rest/api/3/attachment/content/500",
        actual_result_note="Confirmed",
        passed=True,
        video_line="[🎥 video](https://example.atlassian.net/rest/api/3/attachment/content/501)",
        stage="preview",
        timestamp="2026-09-24T12:00:00Z",
    )

    assert "**Ticket**: MES-1234: Fix the thing" in text
    assert "**Tested on**: Chromium (Playwright) — QualityHub Storefront — preview build" in text
    assert "**Date**: 2026-09-24" in text
    assert "### Test Scenarios" in text
    assert "| AC1  |" in text or "| AC1 |" in text
    assert "[📷 screenshot](https://example.atlassian.net/rest/api/3/attachment/content/500)" in text
    assert "✅" in text
    assert "[🎥 video](https://example.atlassian.net/rest/api/3/attachment/content/501)" in text
    assert "🤖 canary-auto-rerun | preview | 2026-09-24T12:00:00Z" in text


def test_build_validation_comment_text_uses_fail_emoji_when_not_passed():
    text = build_validation_comment_text(
        ticket_key="MES-1234",
        ticket_summary="Fix the thing",
        tested_on="Chromium (Playwright) — QualityHub Storefront — staging",
        date="2026-09-24",
        description="Send SMS with a valid destination number should succeed",
        screenshot_url="https://example.atlassian.net/rest/api/3/attachment/content/500",
        actual_result_note="Regression: message never sent",
        passed=False,
        video_line="[🎥 video](https://example.atlassian.net/rest/api/3/attachment/content/501)",
        stage="post-merge",
        timestamp="2026-09-24T13:00:00Z",
    )

    assert "❌" in text
    assert "🤖 canary-auto-rerun | post-merge | 2026-09-24T13:00:00Z" in text
```

- [ ] **Step 16: Run to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_jira_client.py -k "video_attachment_or_fallback or build_validation_comment" -v`
Expected: `ImportError` for both names — 4 failed/errored.

- [ ] **Step 17: Implement both helpers**

Add to `src/frontend_test/jira_client.py`, at module level:

```python
def video_attachment_or_fallback_line(video_jira_url: str | None, gitlab_mr_url: str) -> str:
    """Pick the embedded-attachment line, or the stated fallback if Jira
    rejected the video upload (most likely a size limit) -- the comment
    must say explicitly which case happened, never leave it ambiguous."""
    if video_jira_url:
        return f"[🎥 video]({video_jira_url})"
    return f"Video too large for Jira — see the recording in the GitLab MR: {gitlab_mr_url}"


def build_validation_comment_text(
    *,
    ticket_key: str,
    ticket_summary: str,
    tested_on: str,
    date: str,
    description: str,
    screenshot_url: str,
    actual_result_note: str,
    passed: bool,
    video_line: str,
    stage: str,
    timestamp: str,
) -> str:
    """Build the Jira comment body, matching the real, already-working
    format on MES-3535's comment 1918106 -- see the design doc for why
    this exact shape (header, one-row Test Scenarios table, video line,
    bot footer) was chosen over a shorter interim/final split."""
    status_emoji = "✅" if passed else "❌"
    return (
        f"**Ticket**: {ticket_key}: {ticket_summary}\n"
        f"**Tested on**: {tested_on}   |   **Date**: {date}\n"
        "\n"
        "### Test Scenarios\n"
        "| Step | Description | Actual Result | Status |\n"
        f"| AC1  | {description} | [📷 screenshot]({screenshot_url}) — {actual_result_note} | {status_emoji} |\n"
        "\n"
        f"{video_line}\n"
        "\n"
        f"🤖 canary-auto-rerun | {stage} | {timestamp}"
    )
```

- [ ] **Step 18: Run to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_jira_client.py -v`
Expected: 18 passed.

- [ ] **Step 19: Run the full suite**

Run: `.venv/bin/python -m pytest tests/ -q --ignore-glob='*_live.py'`
Expected: all existing tests plus the 18 new ones pass (no regressions).

- [ ] **Step 20: Commit**

```bash
git add src/frontend_test/jira_client.py tests/test_jira_client.py requirements.txt
git commit -m "MES-000: Add ported Jira REST client + comment-building helpers"
```

- [ ] **Step 21: Push and open the MR**

```bash
git push origin HEAD:mr9-jira-client
```

Draft title: `MES-000: Add ported Jira REST client + comment-building helpers`
Draft description (show to the user before running `glab mr create`):
> Ports `upload_attachment()`/`post_comment()` from `aiqa-messaging-test/auto_qa/jira_client.py`, plus three new pure helpers this repo needs that don't exist upstream: `parse_ticket_key` (skips `MES-000`/no-key MR titles), `build_validation_comment_text` (matches the real format on MES-3535 comment 1918106), `video_attachment_or_fallback_line` (explicit fallback when Jira rejects a video). No behavior change to any existing flow — nothing calls this module yet; that's Task 2.
>
> Stacked on `mr6-preview-postmerge-automation`.
>
> **Test plan**: `pytest tests/ -q --ignore-glob='*_live.py'` — all pass, 18 new tests for this file.

```bash
glab mr create -R example/group/checks \
  --source-branch mr9-jira-client \
  --target-branch mr6-preview-postmerge-automation \
  --title "MES-000: Add ported Jira REST client + comment-building helpers" \
  --description "<the drafted description above, after user confirms>"
```

- [ ] **Step 22: Clean up the worktree**

```bash
cd /Users/pournima/Documents/Messaging-dev/Frontend_Test
git worktree remove /tmp/mr9-jira-client-wt --force
```

---

### Task 2: Skill file changes — "Automated mode" + the stale-claim correction

**Files:**
- Modify: `.claude/skills/qa-validation-in-dev/SKILL.md`
- Modify: `.claude/skills/review-comment-live-verification/SKILL.md`

**Interfaces:**
- Consumes: `JiraClient`, `parse_ticket_key`, `build_validation_comment_text`, `video_attachment_or_fallback_line` from Task 1 (`src/frontend_test/jira_client.py`) — referenced by exact name in the skill prose below.
- Produces: nothing new for later tasks to import (this task is documentation/process text, not code).

There is no test suite for skill prose — the "test" is a careful read-back against the spec and against Task 1's actual function signatures, done in Step 3 below.

- [ ] **Step 1: Set up the worktree**

```bash
cd /Users/pournima/Documents/Messaging-dev/Frontend_Test
git fetch origin mr9-jira-client
git worktree add -b mr10-auto-mode-skill /tmp/mr10-skill-wt origin/mr9-jira-client
cd /tmp/mr10-skill-wt
```

(Branched from `mr9-jira-client`, not `mr6-preview-postmerge-automation` directly — this task's skill text references Task 1's real function names, so it should stack on top of Task 1's actual merged-in-sequence branch, same stacking pattern as MR1→MR4 earlier this session.)

- [ ] **Step 2: Add the "Automated mode" section to `qa-validation-in-dev/SKILL.md`**

Append this new section after the existing "## Confirming the staging deploy (post-merge)" section (i.e., at the end of the file):

```markdown

## Automated mode (opt-in)

Off by default. Only applies when `CANARY_AUTO_RERUN=1` is set in `.env` — if it's unset or `0`, ignore everything below and follow the manual steps above exactly as written.

With the flag set, invoking this skill for the **preview** or **post-merge** case does the following in one shot, using `src/frontend_test/jira_client.py`:

1. Do the existing "Getting the preview URL" or "Confirming the staging deploy" steps above, unchanged — including the hostname-allowlist check before ever entering credentials. Do not skip or loosen either check because this is "automated."
2. Rerun the dev's existing script against the validated target (steps 3-4 above, unchanged).
3. Attach evidence to GitLab exactly as step 5 above already describes.
4. Call `parse_ticket_key(mr_title)`. If it returns `None` (no recognizable key, or the repo's own `MES-000` placeholder), skip straight to step 7 — say explicitly that Jira was skipped and why. Otherwise continue.
5. Build a `JiraClient(base_url=os.environ["JIRA_BASE_URL"], email=os.environ["JIRA_EMAIL"], api_token=os.environ["JIRA_API_TOKEN"])`. Call `upload_attachment(ticket_key, screenshot_path)`, then `upload_attachment(ticket_key, video_path)` the same way.
   - If the video upload returns `None` (Jira rejected it — most likely a size limit), that's expected and handled, not an error to report as a failure.
6. Call `video_attachment_or_fallback_line(video_jira_url, gitlab_mr_url)` to get the right line, then `build_validation_comment_text(...)` with that line and the run's real data (ticket summary and MR title come from the MR/issue APIs already in use elsewhere in this skill; `tested_on`/`date`/`timestamp` are the real values from this run, not placeholders). Do not call `post_comment` yet.
7. If `SLACK_SELF_NOTE_ENABLED=1` and `SLACK_SELF_USER_ID` are both set, draft a short self-note (one line: pass/fail, ticket key if any, a link to the MR).
8. Show every drafted piece of content from steps 3, 6, and 7 together — the GitLab comment, the Jira comment text, and the self-note if applicable. Only call `post_comment` (and post the GitLab comment / Slack self-note) after explicit go-ahead. This is the same non-negotiable rule as the manual flow's step 5 — automation changes what gets drafted, never whether posting requires confirmation first.

Never posts to the team `#eng-mes-aiqa-test` Slack channel — that stays scoped to the separate scheduled pipeline run (`.gitlab-ci.yml`), not this per-ticket dev workflow.
```

- [ ] **Step 3: Read-back check (the "test" for this task)**

Confirm, by reading the section you just wrote against `src/frontend_test/jira_client.py`:
- Every function name mentioned (`parse_ticket_key`, `JiraClient`, `upload_attachment`, `post_comment`, `video_attachment_or_fallback_line`, `build_validation_comment_text`) matches Task 1's actual signatures exactly — no invented parameter names.
- The env var names (`CANARY_AUTO_RERUN`, `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`, `SLACK_SELF_NOTE_ENABLED`, `SLACK_SELF_USER_ID`) match what Task 3 is about to add to `.env.example` — if you write Task 3 first, cross-check the other direction instead.
- Nothing here rewrites or loosens the existing hostname-allowlist / staging-deploy-success checks referenced in step 1.

- [ ] **Step 4: Fix the stale claim in `review-comment-live-verification/SKILL.md`**

Find this row in the "Quick reference: what each platform can actually hold" table:

```markdown
| Jira comment | **No** (text/markdown only, confirmed -- no attachment-upload tool exists via the standard MCP toolset) | Link to wherever the video actually lives (e.g. the Slack thread's permalink). |
```

Replace it with:

```markdown
| Jira comment | **Yes, via a direct REST call** (`JiraClient.upload_attachment()` in `src/frontend_test/jira_client.py`, ported from `aiqa-messaging-test` -- confirmed working in production on MES-3535's own comments) -- not via the standard Atlassian MCP toolset, which still has no attachment-upload tool | Use `upload_attachment()` for the screenshot; for video, attempt it the same way and fall back to a GitLab MR link (via `video_attachment_or_fallback_line()`) if Jira rejects it. |
```

- [ ] **Step 5: Run the full test suite (sanity check — this task touches no code)**

Run: `.venv/bin/python -m pytest tests/ -q --ignore-glob='*_live.py'`
Expected: same pass count as the end of Task 1 — this task changed no `.py` files.

- [ ] **Step 6: Commit**

```bash
git add .claude/skills/qa-validation-in-dev/SKILL.md .claude/skills/review-comment-live-verification/SKILL.md
git commit -m "MES-000: Document automated preview/post-merge mode, fix stale Jira-attachment claim"
```

- [ ] **Step 7: Push and open the MR**

```bash
git push origin HEAD:mr10-auto-mode-skill
```

Draft title: `MES-000: Document automated preview/post-merge mode, fix stale Jira-attachment claim`
Draft description (show to the user before running `glab mr create`):
> New "Automated mode (opt-in)" section in `qa-validation-in-dev/SKILL.md`, describing exactly how `CANARY_AUTO_RERUN=1` changes the preview/post-merge steps — calls into Task 1's `jira_client.py`, reuses every existing safety check unchanged, keeps draft-before-posting non-negotiable. Also corrects `review-comment-live-verification/SKILL.md`'s stale claim that Jira has no attachment mechanism — it does, via a direct REST call, not the MCP toolset.
>
> Stacked on `mr9-jira-client`.
>
> **Test plan**: no code changed. `pytest tests/ -q --ignore-glob='*_live.py'` still passes at the same count as Task 1.

```bash
glab mr create -R example/group/checks \
  --source-branch mr10-auto-mode-skill \
  --target-branch mr9-jira-client \
  --title "MES-000: Document automated preview/post-merge mode, fix stale Jira-attachment claim" \
  --description "<the drafted description above, after user confirms>"
```

- [ ] **Step 8: Clean up the worktree**

```bash
cd /Users/pournima/Documents/Messaging-dev/Frontend_Test
git worktree remove /tmp/mr10-skill-wt --force
```

---

### Task 3: `.env.example` + README wiring

**Files:**
- Modify: `.env.example`
- Modify: `README.md`

**Interfaces:**
- Consumes: the exact env var names from Task 2's skill section (`CANARY_AUTO_RERUN`, `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`, `SLACK_SELF_NOTE_ENABLED`, `SLACK_SELF_USER_ID`).
- Produces: nothing for later tasks.

- [ ] **Step 1: Set up the worktree**

```bash
cd /Users/pournima/Documents/Messaging-dev/Frontend_Test
git fetch origin mr10-auto-mode-skill
git worktree add -b mr11-auto-rerun-env /tmp/mr11-env-wt origin/mr10-auto-mode-skill
cd /tmp/mr11-env-wt
```

- [ ] **Step 2: Append the new vars to `.env.example`**

Add at the end of the file:

```
# Preview/post-merge rerun automation (opt-in, off by default) -- see
# docs/superpowers/specs/2026-09-24-preview-postmerge-automation-design.md
# and .claude/skills/qa-validation-in-dev/SKILL.md's "Automated mode"
# section. Set to 1 to enable; leave unset for the existing fully-manual
# behavior with zero change.
# CANARY_AUTO_RERUN=

# Required only when CANARY_AUTO_RERUN=1 -- Basic Auth against Jira's REST
# API for real attachment uploads + comments. Personal Atlassian API token
# per dev (create one at id.atlassian.com/manage-profile/security/api-tokens),
# not a shared service-account secret.
# JIRA_BASE_URL=https://jira.example.com
# JIRA_EMAIL=
# JIRA_API_TOKEN=

# Optional, independent of CANARY_AUTO_RERUN -- a personal Slack DM when an
# automated rerun finishes. BOTH must be set or this step is silently
# skipped, same pattern as SLACK_BOT_TOKEN/SLACK_CHANNEL above. Reuses that
# same SLACK_BOT_TOKEN -- no separate token needed. Find your own member ID
# via your Slack profile's "Copy member ID".
# SLACK_SELF_NOTE_ENABLED=
# SLACK_SELF_USER_ID=
```

- [ ] **Step 3: Update README's existing "Automating steps 4 and 6" section**

Find this paragraph (added earlier this session, currently says "Status: designed, not yet built"):

```markdown
## Automating steps 4 and 6 (opt-in, off by default)

**Status: designed, not yet built** — full design in
`docs/superpowers/specs/2026-09-24-preview-postmerge-automation-design.md`.
```

Change the status line to:

```markdown
## Automating steps 4 and 6 (opt-in, off by default)

**Status: built** — full design in
`docs/superpowers/specs/2026-09-24-preview-postmerge-automation-design.md`,
implementation plan in
`docs/superpowers/plans/2026-09-24-preview-postmerge-automation.md`. See
`.claude/skills/qa-validation-in-dev/SKILL.md`'s "Automated mode" section
for the concrete steps.
```

Leave the rest of that section's existing paragraph as-is — it already accurately describes the behavior.

- [ ] **Step 4: Run the full test suite (sanity check — docs only)**

Run: `.venv/bin/python -m pytest tests/ -q --ignore-glob='*_live.py'`
Expected: same pass count as Task 2.

- [ ] **Step 5: Commit**

```bash
git add .env.example README.md
git commit -m "MES-000: Document CANARY_AUTO_RERUN/JIRA_*/SLACK_SELF_NOTE_* env vars"
```

- [ ] **Step 6: Push and open the MR**

```bash
git push origin HEAD:mr11-auto-rerun-env
```

Draft title: `MES-000: Document CANARY_AUTO_RERUN/JIRA_*/SLACK_SELF_NOTE_* env vars`
Draft description (show to the user before running `glab mr create`):
> Adds the 6 new env vars this feature needs to `.env.example` (all commented out / opt-in by default), and updates README's existing "Automating steps 4 and 6" section from "designed, not yet built" to "built", pointing at both the spec and this plan doc.
>
> Stacked on `mr10-auto-mode-skill`.
>
> **Test plan**: docs only. `pytest tests/ -q --ignore-glob='*_live.py'` still passes at the same count as Task 2.

```bash
glab mr create -R example/group/checks \
  --source-branch mr11-auto-rerun-env \
  --target-branch mr10-auto-mode-skill \
  --title "MES-000: Document CANARY_AUTO_RERUN/JIRA_*/SLACK_SELF_NOTE_* env vars" \
  --description "<the drafted description above, after user confirms>"
```

- [ ] **Step 7: Clean up the worktree**

```bash
cd /Users/pournima/Documents/Messaging-dev/Frontend_Test
git worktree remove /tmp/mr11-env-wt --force
```

---

### Task 4: Live dry run + manual verification

**Files:** none created or modified — this task validates Tasks 1-3 against real services. No worktree needed; this uses whichever checkout has all three prior branches merged (or run it against `mr11-auto-rerun-env`'s tip directly, which contains all of Tasks 1-3 by stacking).

**Interfaces:** none produced — this is the final validation gate before the feature is considered done, matching this project's existing three-layer discipline (unit → live → manual).

- [ ] **Step 1: Get a real Jira API token**

Go to `https://id.atlassian.com/manage-profile/security/api-tokens`, create a token scoped to your own account. Set in a local `.env` (never committed):
```
CANARY_AUTO_RERUN=1
JIRA_BASE_URL=https://jira.example.com
JIRA_EMAIL=<your real QualityHub email>
JIRA_API_TOKEN=<the token just created>
```

- [ ] **Step 2: Confirm the real Jira attachment size limit**

The spec's own open item: verify this Jira Cloud instance's actual attachment size cap (not assumed), so the fallback branch can be tested against something that genuinely exceeds it. Check via:
```bash
curl -s -u "$JIRA_EMAIL:$JIRA_API_TOKEN" \
  "https://jira.example.com/rest/api/3/issue/MES-1234/attachments" | head -c 500
```
Or ask a teammate/admin directly if the API doesn't surface it. Record the real number in this plan's Task 4 notes (or a follow-up comment on the MR) once known — don't leave it as an assumption in the shipped code.

- [ ] **Step 3: Create one disposable Jira ticket for the dry run**

Create a throwaway ticket in the `MES` project (e.g. "TEST — automated rerun dry run, delete after") specifically for this — never test attachment/comment posting against a real ticket someone else is tracking.

- [ ] **Step 4: Create one disposable MR for the dry run**

In `Frontend_Test`, push a trivial throwaway branch/MR titled with the disposable ticket's real key (e.g. `MES-<disposable-key>: dry run for auto-rerun automation`) so `parse_ticket_key` has something real to extract.

- [ ] **Step 5: Invoke the automated preview flow for real**

With the disposable MR's preview URL live, ask Claude (or run manually) the automated preview trigger phrase from `qa-validation-in-dev/SKILL.md`'s new section. Confirm:
- The GitLab MR gets the drafted comment, only after you confirm posting it.
- The disposable Jira ticket gets a comment matching `build_validation_comment_text`'s structure, with a real embedded screenshot.
- The video either embeds directly, or the comment explicitly says it fell back to a GitLab link — whichever happened, confirm it's stated correctly, not silently wrong.

- [ ] **Step 6: Invoke the automated post-merge flow for real**

Merge the disposable MR, wait for the real staging deploy job to succeed, then repeat Step 5's flow for the post-merge trigger phrase. Confirm the same three things.

- [ ] **Step 7: Clean up**

Delete the disposable Jira ticket and close/delete the disposable MR/branch once both dry runs are confirmed correct.

- [ ] **Step 8: Update this plan and the spec doc**

Add a short note to `docs/superpowers/specs/2026-09-24-preview-postmerge-automation-design.md`'s "Open items to confirm during implementation" section with the real Jira attachment size limit found in Step 2, and mark this plan's status as done in whatever tracking the user prefers (e.g. a comment on MR!6, or updating this file's own header).
