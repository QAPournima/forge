# Backend_Test Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a local, dev-invoked Python tool that verifies backend/API-level messaging fixes against real staging using real data, starting with a one-off check for MES-5291 (Legos webhook carries a synthetic message ID instead of the real one).

**Architecture:** Two small library modules (`lib/public_api_client.py` to send a real message via the staging Public API, `lib/webhook_receiver.py` to poll a pre-registered webhook.site endpoint for the resulting webhook payload) wired together by one check script per ticket under `checks/`. No browser automation, no server, no CI — a dev runs the check file directly with `python`.

**Tech Stack:** Python 3, `requests`, `python-dotenv`, `pytest` (with `unittest.mock` for the unit tests — see Global Constraints).

## Global Constraints

- Local-only project. No GitLab repo, no remote, in this plan — see spec's Non-goals.
- No CI schedule, no overview, no Slack channel in v1.
- No browser automation of any kind — HTTP/API calls only.
- **Never** target company `488261` (MES-5291's real production company) or any other production account. This must be a hard-coded, testable code guard (`DENYLISTED_COMPANY_IDS` in `lib/public_api_client.py`), not just a comment or convention.
- Workflow has exactly two dev-invoked stages: `local` and `post-merge`. No `preview` stage — confirmed `example/group/service` has no per-MR preview environment.
- Draft-before-posting applies to any content this project's skill writes to an MR description or Jira comment — show it in full before posting, every time.
- Payload capture uses a webhook.site receiver, not Datadog logs — confirmed by reading `packages/messaging/infrastructure/domain-adapters/publicApiMessaging/sendMessagingWebhook.ts` and its axios request interceptor directly: the full payload is only logged on retries, never on a normal successful send.
- Public API SMS-send endpoint, confirmed via QualityHub's own Postman storefront ("Messaging" collection → "Public-api" folder → "sendMessage" request): `POST {base_url}/v1/numbers/{line_id}/messages/send`, HTTP Basic Auth (`api_id` as username, `api_token` as password), JSON body. The exact response-body key for the returned message ID was not independently confirmed from Postman (the example response wasn't inspected) — Task 6 (the live run) is where this gets confirmed for real; the code assumes `{"message": {"id": ...}}`, matching QualityHub's other single-resource API responses, and must be corrected on the spot if the real response differs.
- Test convention for this project (new, no prior precedent to follow): unit tests use `unittest.mock` (`@patch`) against `requests` calls — hand-written fakes aren't practical here since there's no local staging service to fake against, unlike `example/group/service`'s own TestContainers-backed integration tests or `Frontend_Test`'s hand-written-fakes convention. Apply this consistently across all three test files in this plan; don't mix in a different mocking style.

**Correction (found during Task 4's task review, fixed in commit `3c6a234`):** Task 3's original design for `get_webhook_payload(message_id, ...)` filtered captured requests by `data.id == message_id`, silently skipping any non-matching request. That made Task 4's whole point — detecting a webhook whose `data.id` is WRONG — unreachable against a real webhook: when the real bug is present, the wrong-id webhook arrives but gets filtered out, so the function just times out instead of ever returning a mismatched payload for `run()` to compare. Fixed by removing the id filter entirely: `list_request_ids(receiver_uuid=None) -> set` snapshots existing request UUIDs *before* the send, and `get_webhook_payload(known_request_ids, timeout_s=60, poll_interval_s=2, receiver_uuid=None) -> dict` now returns the payload of the first captured request whose UUID isn't in that snapshot — regardless of what `data.id` it carries. The caller does the id comparison itself, which is what makes the mismatch case genuinely observable. Task 3 and Task 4's text below still describes the original (superseded) design — this note is the correction; the shipped code matches the description in this note, not the two tasks' original code blocks.

---

### Task 1: Project scaffolding

**Files:**
- Create: `.gitignore`
- Create: `requirements.txt`
- Create: `pytest.ini`
- Create: `.env.example`
- Create: `README.md`

**Interfaces:**
- Produces: `pytest.ini`'s `pythonpath = .` setting, which every later task's tests rely on to import `lib.*` and `checks.*` as top-level packages from `tests/`.

- [ ] **Step 1: Create `.gitignore`**

```
.env
__pycache__/
*.pyc
.pytest_cache/
```

- [ ] **Step 2: Create `requirements.txt`**

```
requests==2.32.3
python-dotenv==1.0.1
pytest==8.3.3
```

- [ ] **Step 3: Install dependencies**

Run: `pip install -r requirements.txt`
Expected: all three packages install without error.

- [ ] **Step 4: Create `pytest.ini`**

```ini
[pytest]
pythonpath = .
```

- [ ] **Step 5: Create `.env.example`**

```bash
# Copy to .env and fill in real values. .env is gitignored -- never commit real credentials.

# Staging Public API auth (HTTP Basic: api_id as username, api_token as password).
# Use a staging-only API key, never a production one.
STAGING_PUBLIC_API_BASE_URL=https://api.example.com
STAGING_PUBLIC_API_ID=
STAGING_PUBLIC_API_TOKEN=

# The staging test company/line routed through Legos, provided by the project owner.
# NEVER set this to a real customer's company/line -- see lib/public_api_client.py's
# denylist guard, which hard-fails if this matches a known-real company ID.
STAGING_LEGOS_COMPANY_ID=
STAGING_LEGOS_LINE_ID=
STAGING_TEST_DESTINATION_NUMBER=

# The persistent webhook.site endpoint UUID already registered (via the QualityHub
# Overview's company-integration settings, a one-time manual step) as the staging
# test company's Public API webhook callback URL. Create one at https://webhook.site,
# copy its UUID from the URL (https://webhook.site/#!/<uuid>), and use that UUID here.
WEBHOOK_RECEIVER_UUID=
```

- [ ] **Step 6: Create `README.md`**

```markdown
# Backend_Test

Local, dev-invoked tool for verifying backend/API-level messaging fixes against
real staging, using real data. The backend-side sibling to `Frontend_Test`
(which only covers browser/UI-visible regressions) -- see
`docs/superpowers/specs/2026-09-25-Backend_Test-design.md` for the full design.

## Setup

1. `pip install -r requirements.txt`
2. `cp .env.example .env` and fill in real values:
   - `STAGING_PUBLIC_API_ID` / `STAGING_PUBLIC_API_TOKEN` -- a staging-only Public API key.
   - `STAGING_LEGOS_COMPANY_ID` / `STAGING_LEGOS_LINE_ID` / `STAGING_TEST_DESTINATION_NUMBER` --
     a staging company/line already routed through Legos, safe for automated test sends.
     Never a real customer's company/line.
   - `WEBHOOK_RECEIVER_UUID` -- create a persistent endpoint at https://webhook.site,
     then register its URL (`https://webhook.site/<uuid>`) as the staging test company's
     Public API webhook callback URL via the QualityHub Overview's integration settings.
     This is a one-time manual step, not automated by this project.

## Running a check

```bash
python checks/mes_5291_legos_webhook_id.py
```

Prints a `PASS`/`FAIL` summary formatted to paste directly into an MR description
or Jira comment. Exits non-zero on failure.

## Running the unit tests

```bash
pytest
```

## Safety

Every check targets a staging-only company/line, provided via `.env`, never derived
from the ticket being verified. `lib/public_api_client.py` hard-fails before sending
if the configured company ID matches a known real (production) account -- see
`DENYLISTED_COMPANY_IDS` in that file.
```

- [ ] **Step 7: Commit**

```bash
git add .gitignore requirements.txt pytest.ini .env.example README.md
git commit -m "Add project scaffolding"
```

---

### Task 2: `lib/public_api_client.py` — send a real message via staging Public API

**Files:**
- Create: `lib/__init__.py`
- Create: `lib/public_api_client.py`
- Test: `tests/test_public_api_client.py`

**Interfaces:**
- Produces: `send_message(company_id, line_id, to_number, body, base_url=None, api_id=None, api_token=None) -> str` (returns the real message ID). `DenylistedCompanyError` (exception). `DENYLISTED_COMPANY_IDS` (set of strings).
- Consumes: nothing from earlier tasks besides `pytest.ini`'s `pythonpath` setting (Task 1).

- [ ] **Step 1: Create `lib/__init__.py`**

Empty file (marks `lib/` as a package).

```bash
touch lib/__init__.py
```

- [ ] **Step 2: Write the failing tests**

Create `tests/test_public_api_client.py`:

```python
from unittest.mock import MagicMock, patch

import pytest

from lib.public_api_client import DENYLISTED_COMPANY_IDS, DenylistedCompanyError, send_message


def test_send_message_refuses_denylisted_company():
    with pytest.raises(DenylistedCompanyError):
        send_message(
            company_id="488261",
            line_id="810742",
            to_number="+15550001003",
            body="test",
            base_url="https://example.invalid",
            api_id="id",
            api_token="token",
        )


@patch("lib.public_api_client.requests.post")
def test_send_message_denylist_guard_blocks_before_network_call(mock_post):
    with pytest.raises(DenylistedCompanyError):
        send_message(
            company_id="488261",
            line_id="810742",
            to_number="+15550001003",
            body="test",
            base_url="https://example.invalid",
            api_id="id",
            api_token="token",
        )

    mock_post.assert_not_called()


@patch("lib.public_api_client.requests.post")
def test_send_message_returns_message_id_on_success(mock_post):
    mock_response = MagicMock()
    mock_response.json.return_value = {"message": {"id": "msg-123"}}
    mock_post.return_value = mock_response

    result = send_message(
        company_id="999999",
        line_id="111111",
        to_number="+15550001003",
        body="test",
        base_url="https://staging.example",
        api_id="id",
        api_token="token",
    )

    assert result == "msg-123"
    mock_post.assert_called_once_with(
        "https://staging.example/v1/numbers/111111/messages/send",
        json={"to": "+15550001003", "body": "test"},
        auth=("id", "token"),
        timeout=10,
    )
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `pytest tests/test_public_api_client.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'lib.public_api_client'`

- [ ] **Step 4: Write the minimal implementation**

Create `lib/public_api_client.py`:

```python
"""Sends a real message via the staging Public API. Hard-fails before any
network call if the configured company is a known real (non-staging)
account -- see DENYLISTED_COMPANY_IDS.
"""

import os

import requests

DENYLISTED_COMPANY_IDS = {"488261"}


class DenylistedCompanyError(Exception):
    """Raised when a configured company ID matches a known real account."""


def send_message(company_id, line_id, to_number, body, base_url=None, api_id=None, api_token=None):
    if str(company_id) in DENYLISTED_COMPANY_IDS:
        raise DenylistedCompanyError(
            f"Refusing to send: company_id {company_id} is on the denylist "
            "of known real (non-staging) accounts."
        )

    base_url = base_url or os.environ["STAGING_PUBLIC_API_BASE_URL"]
    api_id = api_id or os.environ["STAGING_PUBLIC_API_ID"]
    api_token = api_token or os.environ["STAGING_PUBLIC_API_TOKEN"]

    response = requests.post(
        f"{base_url}/v1/numbers/{line_id}/messages/send",
        json={"to": to_number, "body": body},
        auth=(api_id, api_token),
        timeout=10,
    )
    response.raise_for_status()
    return response.json()["message"]["id"]
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest tests/test_public_api_client.py -v`
Expected: PASS (3 passed)

- [ ] **Step 6: Commit**

```bash
git add lib/__init__.py lib/public_api_client.py tests/test_public_api_client.py
git commit -m "Add public_api_client with denylist guard"
```

---

### Task 3: `lib/webhook_receiver.py` — capture the outbound webhook payload

**Files:**
- Create: `lib/webhook_receiver.py`
- Test: `tests/test_webhook_receiver.py`

**Interfaces:**
- Produces: `get_webhook_payload(message_id, timeout_s=60, poll_interval_s=2, receiver_uuid=None) -> dict` (the parsed JSON payload). `WebhookNotReceivedError` (exception, subclass of `TimeoutError`).
- Consumes: nothing from Task 2 — independent module, wired together only in Task 4.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_webhook_receiver.py`:

```python
import json
from unittest.mock import MagicMock, patch

import pytest

from lib.webhook_receiver import WebhookNotReceivedError, get_webhook_payload


@patch("lib.webhook_receiver.time.sleep", return_value=None)
@patch("lib.webhook_receiver.requests.get")
def test_get_webhook_payload_returns_matching_payload(mock_get, mock_sleep):
    matching_payload = {"data": {"id": "real-msg-id"}}
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": [{"content": json.dumps(matching_payload)}]}
    mock_get.return_value = mock_response

    result = get_webhook_payload("real-msg-id", timeout_s=5, receiver_uuid="test-uuid")

    assert result == matching_payload


@patch("lib.webhook_receiver.time.sleep", return_value=None)
@patch("lib.webhook_receiver.time.monotonic")
@patch("lib.webhook_receiver.requests.get")
def test_get_webhook_payload_ignores_non_matching_and_raises_on_timeout(mock_get, mock_monotonic, mock_sleep):
    other_payload = {"data": {"id": "some-other-id"}}
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": [{"content": json.dumps(other_payload)}]}
    mock_get.return_value = mock_response
    # 1st call sets the deadline (0 + 60 = 60), 2nd call passes the loop's
    # "still time left" check, 3rd call is past the deadline -- ends the loop.
    mock_monotonic.side_effect = [0, 0, 61]

    with pytest.raises(WebhookNotReceivedError):
        get_webhook_payload("real-msg-id", timeout_s=60, poll_interval_s=0, receiver_uuid="test-uuid")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_webhook_receiver.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'lib.webhook_receiver'`

- [ ] **Step 3: Write the minimal implementation**

Create `lib/webhook_receiver.py`:

```python
"""Polls a persistent webhook.site endpoint for a captured request whose
JSON body's data.id matches the given message_id.
"""

import json
import os
import time

import requests

WEBHOOK_SITE_BASE_URL = "https://webhook.site"


class WebhookNotReceivedError(TimeoutError):
    """Raised when no matching webhook request is captured before timeout."""


def get_webhook_payload(message_id, timeout_s=60, poll_interval_s=2, receiver_uuid=None):
    receiver_uuid = receiver_uuid or os.environ["WEBHOOK_RECEIVER_UUID"]
    deadline = time.monotonic() + timeout_s

    while time.monotonic() < deadline:
        response = requests.get(
            f"{WEBHOOK_SITE_BASE_URL}/token/{receiver_uuid}/requests",
            params={"sorting": "newest"},
            timeout=10,
        )
        response.raise_for_status()
        for captured in response.json().get("data", []):
            payload = _parse_content(captured.get("content"))
            if payload and payload.get("data", {}).get("id") == message_id:
                return payload
        time.sleep(poll_interval_s)

    raise WebhookNotReceivedError(
        f"No webhook payload for message_id={message_id} captured within {timeout_s}s."
    )


def _parse_content(content):
    if not content:
        return None
    try:
        return json.loads(content)
    except (ValueError, TypeError):
        return None
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_webhook_receiver.py -v`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add lib/webhook_receiver.py tests/test_webhook_receiver.py
git commit -m "Add webhook_receiver to capture outbound webhook payloads"
```

---

### Task 4: `checks/mes_5291_legos_webhook_id.py` — the MES-5291 check

**Files:**
- Create: `checks/__init__.py`
- Create: `checks/mes_5291_legos_webhook_id.py`
- Test: `tests/test_mes_5291_legos_webhook_id.py`

**Interfaces:**
- Consumes: `lib.public_api_client.send_message` (Task 2), `lib.webhook_receiver.get_webhook_payload` / `WebhookNotReceivedError` (Task 3).
- Produces: `run() -> str` (a multi-line pass/fail summary string, first line either `"MES-5291 check: PASS"` or `"MES-5291 check: FAIL"`).

- [ ] **Step 1: Create `checks/__init__.py`**

Empty file (marks `checks/` as a package).

```bash
touch checks/__init__.py
```

- [ ] **Step 2: Write the failing tests**

Create `tests/test_mes_5291_legos_webhook_id.py`:

```python
from unittest.mock import patch

from checks.mes_5291_legos_webhook_id import run

ENV = {
    "STAGING_LEGOS_COMPANY_ID": "999999",
    "STAGING_LEGOS_LINE_ID": "111111",
    "STAGING_TEST_DESTINATION_NUMBER": "+15550001003",
}


@patch.dict("os.environ", ENV)
@patch("checks.mes_5291_legos_webhook_id.get_webhook_payload")
@patch("checks.mes_5291_legos_webhook_id.send_message")
def test_run_passes_when_webhook_id_matches_real_message_id(mock_send, mock_get_payload):
    mock_send.return_value = "real-msg-id"
    mock_get_payload.return_value = {"data": {"id": "real-msg-id"}}

    result = run()

    assert result.splitlines()[0] == "MES-5291 check: PASS"


@patch.dict("os.environ", ENV)
@patch("checks.mes_5291_legos_webhook_id.get_webhook_payload")
@patch("checks.mes_5291_legos_webhook_id.send_message")
def test_run_fails_when_webhook_id_is_synthetic(mock_send, mock_get_payload):
    mock_send.return_value = "real-msg-id"
    mock_get_payload.return_value = {
        "data": {"id": "575969fe-f66c-4fd9-a509-5daa62b36f1c_111111_15559876543"}
    }

    result = run()

    assert result.splitlines()[0] == "MES-5291 check: FAIL"
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `pytest tests/test_mes_5291_legos_webhook_id.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'checks.mes_5291_legos_webhook_id'`

- [ ] **Step 4: Write the minimal implementation**

Create `checks/mes_5291_legos_webhook_id.py`:

```python
"""One-off live check for MES-5291: confirms a Legos-routed message's
outbound webhook carries the real QualityHub message id in data.id, not a
synthetic <uuid>_<lineId>_<externalNumber> placeholder.

Run this against staging only -- see lib/public_api_client.py's denylist
guard for the concrete safety mechanism preventing accidental production use.
"""

import os
import sys

from lib.public_api_client import send_message
from lib.webhook_receiver import WebhookNotReceivedError, get_webhook_payload


def run():
    company_id = os.environ["STAGING_LEGOS_COMPANY_ID"]
    line_id = os.environ["STAGING_LEGOS_LINE_ID"]
    to_number = os.environ["STAGING_TEST_DESTINATION_NUMBER"]

    message_id = send_message(
        company_id=company_id,
        line_id=line_id,
        to_number=to_number,
        body="Backend_Test MES-5291 check",
    )

    try:
        payload = get_webhook_payload(message_id, timeout_s=60)
    except WebhookNotReceivedError as error:
        return _summary(passed=False, message_id=message_id, detail=str(error))

    actual_id = payload.get("data", {}).get("id")
    passed = actual_id == message_id
    detail = (
        f"webhook data.id ({actual_id!r}) matches the real message_id ({message_id!r})"
        if passed
        else f"webhook data.id ({actual_id!r}) does NOT match the real message_id ({message_id!r})"
    )
    return _summary(passed=passed, message_id=message_id, detail=detail)


def _summary(passed, message_id, detail):
    status = "PASS" if passed else "FAIL"
    return f"MES-5291 check: {status}\nmessage_id: {message_id}\n{detail}"


if __name__ == "__main__":
    result = run()
    print(result)
    sys.exit(0 if result.splitlines()[0] == "MES-5291 check: PASS" else 1)
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest tests/test_mes_5291_legos_webhook_id.py -v`
Expected: PASS (2 passed)

- [ ] **Step 6: Run the full test suite**

Run: `pytest -v`
Expected: PASS (7 passed — 3 from Task 2, 2 from Task 3, 2 from this task)

- [ ] **Step 7: Commit**

```bash
git add checks/__init__.py checks/mes_5291_legos_webhook_id.py tests/test_mes_5291_legos_webhook_id.py
git commit -m "Add MES-5291 check wiring public_api_client and webhook_receiver"
```

---

### Task 5: `backend-validation-in-dev` skill — document the two-stage workflow

**Files:**
- Create: `.claude/skills/backend-validation-in-dev/SKILL.md`

**Interfaces:**
- Consumes: nothing (documentation only).

- [ ] **Step 1: Create the skill file**

Create `.claude/skills/backend-validation-in-dev/SKILL.md`:

```markdown
---
name: backend-validation-in-dev
description: Use when verifying a backend/API-level messaging fix (a Public API behavior, an outbound webhook payload, a carrier callback) against real staging, before or after merging a fix in example/group/service. Not for anything visible in the QualityHub Storefront UI -- see Frontend_Test's qa-validation-in-dev skill for that.
---

# Backend Validation In Dev

Two dev-invoked stages, no automation beyond what a human triggers by hand. Mirrors
`Frontend_Test`'s `qa-validation-in-dev` skill's shape, adapted for
backend/API-only checks -- no browser, no preview environment (backend has none).

## Stage 1: local

Run any time during MR review, once the check's target ticket has a corresponding
file under `checks/` (see `ticket-regression-suite` for when a ticket earns one).
The code under test isn't deployed yet -- this validates the check's own logic and
staging reachability, not that the fix is live.

```bash
python checks/<ticket>_<short_description>.py
```

Read the printed summary. If it fails, that's expected until the fix is actually
merged and deployed -- don't treat a Stage 1 failure as evidence the check itself
is broken unless the failure message points at a real script bug (a traceback,
not a clean FAIL line).

## Stage 2: post-merge

Once the merge commit's EKS deploy job for `example/group/service` reaches
`success` (same kind of check `qa-validation-in-dev` already does before its own
post-merge rerun -- confirm via `glab api` against the deploy pipeline, don't
assume merged means deployed), rerun the same check:

```bash
python checks/<ticket>_<short_description>.py
```

A `PASS` here is the actual proof the fix is live on staging.

## Draft-before-posting

Whatever this check's summary says, if it's going into an MR description or a
Jira comment, show the full drafted text before posting it -- no exception for
"the check already proved it, so posting is just a formality." Same standing rule
as everywhere else in this discipline.
```

- [ ] **Step 2: Commit**

```bash
git add .claude/skills/backend-validation-in-dev/SKILL.md
git commit -m "Document backend-validation-in-dev's two-stage workflow"
```

---

### Task 6: Live run against real staging

**Files:** none (execution only).

**Interfaces:**
- Consumes: `checks/mes_5291_legos_webhook_id.py` (Task 4), a real `.env` with staging credentials the project owner provides, and a webhook.site endpoint manually registered as the staging test company's Public API webhook callback (README's Setup section, Task 1).

- [ ] **Step 1: Confirm `.env` is filled in with real staging values**

Verify (without printing secrets): `test -f .env && grep -q '^STAGING_LEGOS_COMPANY_ID=.\+' .env && echo "looks configured"`

- [ ] **Step 2: Confirm the webhook.site receiver is registered**

Visit `https://webhook.site/#!/<WEBHOOK_RECEIVER_UUID>` and confirm the staging test company's Public API webhook callback URL (in the QualityHub Overview's integration settings) is set to `https://webhook.site/<WEBHOOK_RECEIVER_UUID>`.

- [ ] **Step 3: Run the check for real**

Run: `python checks/mes_5291_legos_webhook_id.py`

Expected: prints a `MES-5291 check: PASS` or `FAIL` summary. If it errors instead
(a traceback, not a clean PASS/FAIL) — most likely causes, in order to check:
the Public API endpoint path/response shape from Global Constraints wasn't
exactly right (inspect the real response body and adjust `lib/public_api_client.py`
accordingly), or the webhook.site registration from Step 2 isn't actually live yet.

- [ ] **Step 4: Fold the result into the MES-5291 MR**

Take the printed summary and add it to the MES-5291 MR description in
`example/group/service`, alongside the existing integration-test result
(`Test Suites: 2 passed, 2 total`, `Tests: 29 passed, 29 total`) already noted for
that MR. Draft the full MR description and show it before posting — per
draft-before-posting, no exception here.
```
