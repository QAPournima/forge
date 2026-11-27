import os
from unittest.mock import MagicMock, patch

import pytest

from lib.jira_client import upload_attachment


def test_upload_attachment_returns_none_when_file_does_not_exist():
    result = upload_attachment(
        "MES-4892", "/no/such/file.png", base_url="https://example.invalid", email="e", api_token="t"
    )
    assert result is None


@patch("lib.jira_client.requests.post")
def test_upload_attachment_returns_none_when_jira_rejects_the_file(mock_post, tmp_path):
    fake_png = tmp_path / "shot.png"
    fake_png.write_bytes(b"fake")
    mock_response = MagicMock()
    mock_response.status_code = 413
    mock_post.return_value = mock_response

    result = upload_attachment(
        "MES-4892", str(fake_png), base_url="https://example.invalid", email="e", api_token="t"
    )

    assert result is None


@patch("lib.jira_client.requests.post")
def test_upload_attachment_returns_content_url_on_success(mock_post, tmp_path):
    fake_png = tmp_path / "shot.png"
    fake_png.write_bytes(b"fake")
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = [{"id": "10123"}]
    mock_post.return_value = mock_response

    result = upload_attachment(
        "MES-4892", str(fake_png), base_url="https://example.invalid", email="e", api_token="t"
    )

    assert result == "https://example.invalid/rest/api/3/attachment/content/10123"
    call_kwargs = mock_post.call_args.kwargs
    assert call_kwargs["auth"] == ("e", "t")
    assert call_kwargs["headers"] == {"X-Atlassian-Token": "no-check"}


@patch("lib.jira_client.requests.post")
def test_upload_attachment_raises_on_a_real_server_error(mock_post, tmp_path):
    fake_png = tmp_path / "shot.png"
    fake_png.write_bytes(b"fake")
    mock_response = MagicMock()
    mock_response.status_code = 500
    mock_response.raise_for_status.side_effect = Exception("boom")
    mock_post.return_value = mock_response

    with pytest.raises(Exception, match="boom"):
        upload_attachment("MES-4892", str(fake_png), base_url="https://example.invalid", email="e", api_token="t")


@patch("lib.jira_client.requests.post")
def test_upload_attachment_reads_credentials_from_env_when_not_passed(mock_post, tmp_path, monkeypatch):
    monkeypatch.setenv("JIRA_BASE_URL", "https://from-env.invalid")
    monkeypatch.setenv("ATLASSIAN_EMAIL", "env-email")
    monkeypatch.setenv("ATLASSIAN_API_TOKEN", "env-token")
    fake_png = tmp_path / "shot.png"
    fake_png.write_bytes(b"fake")
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = [{"id": "1"}]
    mock_post.return_value = mock_response

    result = upload_attachment("MES-4892", str(fake_png))

    assert result == "https://from-env.invalid/rest/api/3/attachment/content/1"
    assert mock_post.call_args.kwargs["auth"] == ("env-email", "env-token")
