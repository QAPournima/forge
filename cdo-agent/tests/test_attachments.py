from cdo_agent.attachments import fetch_attachments
from cdo_agent.jira import JiraClient, issue_brief
from tests.fakes import FakeResponse, FakeSession


def _att(i, name, mime="image/png", size=10, who="Felipe", created="2026-10-06T13:27:52.160+0200"):
    return {"id": i, "filename": name, "mimeType": mime, "size": size, "created": created,
            "author": {"displayName": who}}


ISSUE = {"key": "ADP-1", "fields": {"attachment": [
    _att("2", "shot.png"),
    _att("1", "../evil|name.png", created="2026-10-05T10:00:00.000+0200"),
    _att("3", "video.mov", mime="video/quicktime", size=99 * 1024 * 1024),
]}}


def _client(*responses):
    s = FakeSession(responses)
    return JiraClient("https://jira.example/", "a@b.c", "tok", session=s), s


def test_downloads_images_oldest_first_with_safe_names_and_skips_big_non_images(tmp_path):
    c, s = _client(FakeResponse(content=b"one"), FakeResponse(content=b"two"))
    rows = fetch_attachments(c, ISSUE, tmp_path)
    assert [r["status"] for r in rows] == ["saved", "saved", "skipped (too large)"]
    assert (tmp_path / "1-evil_name.png").read_bytes() == b"one"
    assert (tmp_path / "2-shot.png").read_bytes() == b"two"
    assert s.calls[0][1] == "https://jira.example/rest/api/3/attachment/content/1"
    assert s.calls[0][2]["stream"] is True


def test_a_failed_download_is_recorded_and_leaves_no_file(tmp_path):
    c, _ = _client(FakeResponse(status=500), FakeResponse(content=b"two"))
    rows = fetch_attachments(c, ISSUE, tmp_path)
    assert rows[0]["status"].startswith("failed") and rows[1]["status"] == "saved"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["2-shot.png"]


def test_already_downloaded_files_are_not_fetched_again(tmp_path):
    (tmp_path / "1-evil_name.png").write_bytes(b"old")
    c, s = _client(FakeResponse(content=b"two"))
    rows = fetch_attachments(c, ISSUE, tmp_path)
    assert [r["status"] for r in rows][:2] == ["saved", "saved"] and len(s.calls) == 1


def test_no_attachments_means_no_folder_and_no_calls(tmp_path):
    c, s = _client()
    assert fetch_attachments(c, {"key": "MES-1", "fields": {}}, tmp_path / "attachments") == []
    assert not (tmp_path / "attachments").exists() and s.calls == []


def test_brief_lists_the_downloaded_files_and_asks_to_look_at_them(tmp_path):
    c, _ = _client(FakeResponse(content=b"one"), FakeResponse(content=b"two"))
    rows = fetch_attachments(c, ISSUE, tmp_path)
    brief = issue_brief(ISSUE, attachments=rows)
    assert "Attachments" in brief and str(tmp_path / "2-shot.png") in brief
    assert "Felipe" in brief and "skipped (too large)" in brief
    assert "look at every image" in brief.lower()
