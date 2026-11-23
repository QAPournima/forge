"""Unit tests for jira_client.py -- a thin, injectable-session Jira REST
client ported from aiqa-messaging-test/auto_qa/jira_client.py, trimmed to
just what the preview/post-merge automation needs. Uses this project's own
hand-written-fake convention (see tests/test_runner.py), not
unittest.mock, even though the upstream repo's own test file does --
deliberate choice, see the plan doc's Global Constraints.

Comment building uses real ADF nodes (build_validation_comment_adf,
video_attachment_or_fallback_paragraph), not markdown-in-a-single-text-node
-- confirmed live (final whole-branch review) that Jira Cloud's ADF
renderer does not apply markdown formatting to plain text nodes, and that
the originally-cited precedent (MES-3535 comment 1918106) is itself stored
as proper structured ADF (real heading/table/strong nodes), not markdown
text. See docs/superpowers/specs/2026-09-24-preview-postmerge-automation-design.md's
"Open items" section for the correction.
"""

import pytest
import requests

from frontend_test.jira_client import (
    JiraClient,
    build_validation_comment_adf,
    parse_ticket_key,
    video_attachment_or_fallback_paragraph,
)


class FakeResponse:
    def __init__(self, status_code=200, json_data=None):
        self.status_code = status_code
        self._json_data = json_data if json_data is not None else {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error")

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


def test_upload_attachment_returns_none_when_jira_rejects_the_file_as_too_large(tmp_path):
    """413 specifically -- Jira rejecting the file itself (size/type) is
    expected, not an error. Must not raise; callers decide the fallback."""
    file_path = tmp_path / "recording.webm"
    file_path.write_bytes(b"fake-video-bytes")
    session = FakeSession([FakeResponse(status_code=413)])

    result = _client(session).upload_attachment("MES-1234", str(file_path))

    assert result is None


def test_upload_attachment_returns_none_when_jira_rejects_the_file_type(tmp_path):
    file_path = tmp_path / "recording.webm"
    file_path.write_bytes(b"fake-video-bytes")
    session = FakeSession([FakeResponse(status_code=415)])

    result = _client(session).upload_attachment("MES-1234", str(file_path))

    assert result is None


def test_upload_attachment_raises_on_auth_failure_instead_of_silently_returning_none(tmp_path):
    """A broken/expired token must surface loudly, not vanish as a silent
    None indistinguishable from an expected size-limit rejection -- real
    finding from the final whole-branch review: the previous blanket
    `except Exception: return None` made a bad token look identical to a
    too-large video, which would hide a real credential problem forever."""
    file_path = tmp_path / "screenshot.png"
    file_path.write_bytes(b"fake-png-bytes")
    session = FakeSession([FakeResponse(status_code=401)])

    with pytest.raises(requests.HTTPError):
        _client(session).upload_attachment("MES-1234", str(file_path))


def test_upload_attachment_raises_on_server_error_instead_of_silently_returning_none(tmp_path):
    file_path = tmp_path / "screenshot.png"
    file_path.write_bytes(b"fake-png-bytes")
    session = FakeSession([FakeResponse(status_code=500)])

    with pytest.raises(requests.HTTPError):
        _client(session).upload_attachment("MES-1234", str(file_path))


def test_upload_attachment_returns_none_when_file_does_not_exist():
    session = FakeSession([])  # no HTTP call should even be attempted

    result = _client(session).upload_attachment("MES-1234", "/no/such/file.png")

    assert result is None
    assert session.post_calls == []


def test_post_comment_returns_new_comment_id():
    session = FakeSession([FakeResponse(json_data={"id": "1920500"})])

    result = _client(session).post_comment(
        "MES-1234", [{"type": "paragraph", "content": [{"type": "text", "text": "hi"}]}]
    )

    assert result == "1920500"


def test_post_comment_sends_the_given_adf_content_array_verbatim():
    session = FakeSession([FakeResponse(json_data={"id": "1"})])
    content = [{"type": "paragraph", "content": [{"type": "text", "text": "hello world"}]}]

    _client(session).post_comment("MES-1234", content)

    call = session.post_calls[0]
    assert call["url"] == "https://example.atlassian.net/rest/api/3/issue/MES-1234/comment"
    assert call["json"]["body"] == {"type": "doc", "version": 1, "content": content}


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


def test_video_attachment_or_fallback_paragraph_links_to_jira_attachment_when_present():
    node = video_attachment_or_fallback_paragraph(
        "https://example.atlassian.net/rest/api/3/attachment/content/500",
        "https://ci.example.com/example/group/checks/-/merge_requests/12",
    )

    assert node["type"] == "paragraph"
    text_node = node["content"][0]
    assert text_node["text"] == "🎥 video"
    assert text_node["marks"] == [
        {"type": "link", "attrs": {"href": "https://example.atlassian.net/rest/api/3/attachment/content/500"}}
    ]


def test_video_attachment_or_fallback_paragraph_falls_back_to_gitlab_link_when_jira_url_is_none():
    gitlab_url = "https://ci.example.com/example/group/checks/-/merge_requests/12"
    node = video_attachment_or_fallback_paragraph(None, gitlab_url)

    assert node["type"] == "paragraph"
    texts = [n["text"] for n in node["content"]]
    assert any("Video too large for Jira" in t for t in texts)
    assert gitlab_url in texts
    link_node = next(n for n in node["content"] if n["text"] == gitlab_url)
    assert link_node["marks"] == [{"type": "link", "attrs": {"href": gitlab_url}}]


def test_build_validation_comment_adf_matches_expected_structure():
    video_paragraph = video_attachment_or_fallback_paragraph(
        "https://example.atlassian.net/rest/api/3/attachment/content/501",
        "https://ci.example.com/x",
    )

    content = build_validation_comment_adf(
        ticket_key="MES-1234",
        ticket_summary="Fix the thing",
        tested_on="Chromium (Playwright) — QualityHub Storefront — preview build",
        date="2026-09-24",
        description="Send SMS with a valid destination number should succeed",
        screenshot_url="https://example.atlassian.net/rest/api/3/attachment/content/500",
        actual_result_note="Confirmed",
        passed=True,
        video_paragraph=video_paragraph,
        stage="preview",
        timestamp="2026-09-24T12:00:00Z",
    )

    # Ticket line -- bold label, then the value as plain text.
    ticket_para = content[0]
    assert ticket_para["type"] == "paragraph"
    assert ticket_para["content"][0] == {"type": "text", "text": "Ticket: ", "marks": [{"type": "strong"}]}
    assert ticket_para["content"][1]["text"] == "MES-1234: Fix the thing"

    # Tested on / Date line.
    tested_para = content[1]
    tested_texts = [n["text"] for n in tested_para["content"]]
    assert "Chromium (Playwright) — QualityHub Storefront — preview build" in "".join(tested_texts)
    assert "2026-09-24" in "".join(tested_texts)

    # A real heading node, not "### Test Scenarios" text.
    heading = content[2]
    assert heading["type"] == "heading"
    assert heading["content"][0]["text"] == "Test Scenarios"

    # A real table node -- header row + one data row.
    table = content[3]
    assert table["type"] == "table"
    header_row, data_row = table["content"]
    assert header_row["type"] == "tableRow"
    assert all(cell["type"] == "tableHeader" for cell in header_row["content"])
    assert [cell["content"][0]["content"][0]["text"] for cell in header_row["content"]] == [
        "Step",
        "Description",
        "Actual Result",
        "Status",
    ]
    assert all(cell["type"] == "tableCell" for cell in data_row["content"])
    assert data_row["content"][0]["content"][0]["content"][0]["text"] == "AC1"
    assert data_row["content"][1]["content"][0]["content"][0]["text"] == "Send SMS with a valid destination number should succeed"

    # Screenshot cell: a real link mark, not markdown brackets.
    screenshot_runs = data_row["content"][2]["content"][0]["content"]
    screenshot_link_run = next(r for r in screenshot_runs if r["text"] == "📷 screenshot")
    assert screenshot_link_run["marks"] == [
        {"type": "link", "attrs": {"href": "https://example.atlassian.net/rest/api/3/attachment/content/500"}}
    ]
    assert any("Confirmed" in r["text"] for r in screenshot_runs)

    # Status cell: pass emoji.
    status_text = data_row["content"][3]["content"][0]["content"][0]["text"]
    assert status_text == "✅"

    # Video paragraph passed through as-is, then the bot footer.
    assert content[4] == video_paragraph
    footer = content[5]
    assert footer["content"][0]["text"] == "🤖 canary-auto-rerun | preview | 2026-09-24T12:00:00Z"


def test_build_validation_comment_adf_uses_fail_emoji_when_not_passed():
    video_paragraph = video_attachment_or_fallback_paragraph(None, "https://ci.example.com/x")

    content = build_validation_comment_adf(
        ticket_key="MES-1234",
        ticket_summary="Fix the thing",
        tested_on="Chromium (Playwright) — QualityHub Storefront — staging",
        date="2026-09-24",
        description="Send SMS with a valid destination number should succeed",
        screenshot_url="https://example.atlassian.net/rest/api/3/attachment/content/500",
        actual_result_note="Regression: message never sent",
        passed=False,
        video_paragraph=video_paragraph,
        stage="post-merge",
        timestamp="2026-09-24T13:00:00Z",
    )

    table = content[3]
    data_row = table["content"][1]
    status_text = data_row["content"][3]["content"][0]["content"][0]["text"]
    assert status_text == "❌"
    footer = content[5]
    assert footer["content"][0]["text"] == "🤖 canary-auto-rerun | post-merge | 2026-09-24T13:00:00Z"


class _RedirectResponse(FakeResponse):
    def __init__(self, status_code, location=""):
        super().__init__(status_code=status_code)
        self.headers = {"Location": location}


class _GetSession(FakeSession):
    def __init__(self, post_responses=(), get_responses=()):
        super().__init__(post_responses)
        self._get_responses = list(get_responses)
        self.get_calls = []

    def get(self, url, **kwargs):
        self.get_calls.append({"url": url, **kwargs})
        return self._get_responses.pop(0)


def test_upload_attachment_id_returns_the_attachment_id(tmp_path):
    file_path = tmp_path / "shot.png"
    file_path.write_bytes(b"x")
    session = FakeSession([FakeResponse(json_data=[{"id": "508797"}])])
    assert _client(session).upload_attachment_id("MES-3535", str(file_path)) == "508797"


def test_upload_attachment_id_is_none_when_jira_rejects_the_file(tmp_path):
    file_path = tmp_path / "big.webm"
    file_path.write_bytes(b"x")
    session = FakeSession([FakeResponse(status_code=413)])
    assert _client(session).upload_attachment_id("MES-3535", str(file_path)) is None


def test_upload_attachment_id_raises_on_server_error(tmp_path):
    file_path = tmp_path / "shot.png"
    file_path.write_bytes(b"x")
    session = FakeSession([FakeResponse(status_code=500)])
    with pytest.raises(requests.HTTPError):
        _client(session).upload_attachment_id("MES-3535", str(file_path))


def test_media_id_is_read_from_the_redirect_without_following_it():
    location = "https://api.media.atlassian.com/file/4e1e689d-2313-40b4-8d78-4635823af1ba/binary?token=abc"
    session = _GetSession(get_responses=[_RedirectResponse(303, location)])
    assert _client(session).media_id_for_attachment("508797") == "4e1e689d-2313-40b4-8d78-4635823af1ba"
    assert session.get_calls[0]["allow_redirects"] is False
    assert session.get_calls[0]["url"].endswith("/rest/api/3/attachment/content/508797")


def test_media_id_is_none_when_the_redirect_has_no_media_uuid():
    session = _GetSession(get_responses=[_RedirectResponse(302, "https://elsewhere.example/x")])
    assert _client(session).media_id_for_attachment("1") is None
