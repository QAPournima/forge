"""Unit tests for reading a ticket's attachments (screenshots) before investigating it.

The Atlassian MCP shows inline images only as blob: placeholders, so the
screenshots in a ticket are easy to miss; these helpers list and download them
through the Jira REST API. Hand-written fakes, as in test_jira_client.py.
"""

import requests

from frontend_test.jira_attachments import fetch_attachments, main
from frontend_test.jira_client import JiraClient


class _Response:
    def __init__(self, status_code=200, json_data=None, content=b""):
        self.status_code = status_code
        self._json = json_data
        self.content = content

    def close(self):
        pass

    def iter_content(self, chunk_size=1):
        for i in range(0, len(self.content), chunk_size):
            yield self.content[i:i + chunk_size]

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error")

    def json(self):
        return self._json


class _Session:
    def __init__(self, routes):
        self.routes = routes  # url suffix -> response
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        for suffix, response in self.routes.items():
            if url.endswith(suffix):
                return response
        raise AssertionError(f"unexpected GET {url}")


_ATTACHMENTS = {"fields": {"attachment": [
    {"id": "509295", "filename": "image-20261006-112509.png", "mimeType": "image/png", "size": 12,
     "created": "2026-10-06T13:27:52.160+0200", "author": {"displayName": "Felipe Meirelles"}},
    {"id": "509296", "filename": "../../etc/passwd", "mimeType": "image/png", "size": 9,
     "created": "2026-10-06T13:27:53.000+0200", "author": {"displayName": "Felipe Meirelles"}},
    {"id": "1", "filename": "huge.mov", "mimeType": "video/quicktime", "size": 999_999_999,
     "created": "2026-10-05T10:00:00.000+0200", "author": {"displayName": "Omar"}},
]}}


def _client(session):
    return JiraClient("https://example.atlassian.net", "a@b.com", "tok", session=session)


def _session():
    return _Session({
        "/rest/api/3/issue/ADP-1?fields=attachment": _Response(json_data=_ATTACHMENTS),
        "/rest/api/3/attachment/content/509295": _Response(content=b"png-bytes-1"),
        "/rest/api/3/attachment/content/509296": _Response(content=b"png-bytes"),
    })


def test_list_attachments_returns_id_name_author_and_time():
    items = _client(_session()).list_attachments("ADP-1")
    assert items[0] == {"id": "509295", "filename": "image-20261006-112509.png", "mime_type": "image/png",
                        "size": 12, "created": "2026-10-06T13:27:52.160+0200", "author": "Felipe Meirelles"}


def test_download_attachment_follows_the_redirect_and_writes_the_bytes(tmp_path):
    session = _session()
    path = _client(session).download_attachment("509295", tmp_path / "a.png")
    assert path.read_bytes() == b"png-bytes-1"
    assert session.calls[-1]["allow_redirects"] is True


def test_fetch_saves_files_with_safe_names_skips_oversized_and_writes_an_index(tmp_path):
    saved, skipped, _failed = fetch_attachments(_client(_session()), "ADP-1", tmp_path)
    assert [p.name for p in saved] == ["509295-image-20261006-112509.png", "509296-passwd"]
    assert all(p.parent == tmp_path for p in saved)
    assert [s["id"] for s in skipped] == ["1"]
    index = (tmp_path / "index.md").read_text()
    assert "509295" in index and "Felipe Meirelles" in index and "2026-10-06T13:27" in index
    assert "huge.mov" in index and "skipped" in index


def test_fetch_with_no_attachments_writes_an_index_saying_so(tmp_path):
    session = _Session({"/rest/api/3/issue/ADP-2?fields=attachment": _Response(json_data={"fields": {"attachment": []}})})
    saved, skipped, _failed = fetch_attachments(_client(session), "ADP-2", tmp_path)
    assert saved == [] and skipped == []
    assert "No attachments" in (tmp_path / "index.md").read_text()


def test_main_rejects_a_bad_key_without_calling_jira(tmp_path, capsys):
    assert main(["not a key", str(tmp_path)], client_factory=lambda: None) == 2
    assert "Jira key" in capsys.readouterr().err


def test_main_prints_the_saved_files(tmp_path, capsys):
    assert main(["ADP-1", str(tmp_path)], client_factory=lambda: _client(_session())) == 0
    out = capsys.readouterr().out
    assert "509295-image-20261006-112509.png" in out and "index.md" in out


def test_one_failed_download_is_recorded_and_the_rest_still_download(tmp_path):
    session = _session()
    session.routes["/rest/api/3/attachment/content/509295"] = _Response(status_code=404)
    saved, skipped, _failed = fetch_attachments(_client(session), "ADP-1", tmp_path)
    assert [p.name for p in saved] == ["509296-passwd"]
    index = (tmp_path / "index.md").read_text()
    assert "509295" in index and "failed" in index


def test_large_images_are_still_downloaded_only_other_large_files_are_skipped(tmp_path):
    big_image = {"id": "7", "filename": "big.png", "mimeType": "image/png", "size": 999_999_999,
                 "created": "2026-10-06T10:00:00.000+0200", "author": {"displayName": "Omar"}}
    session = _Session({
        "/rest/api/3/issue/ADP-3?fields=attachment": _Response(json_data={"fields": {"attachment": [big_image]}}),
        "/rest/api/3/attachment/content/7": _Response(content=b"big"),
    })
    saved, skipped, _failed = fetch_attachments(_client(session), "ADP-3", tmp_path)
    assert [p.name for p in saved] == ["7-big.png"] and skipped == []


def test_download_streams_to_disk_in_chunks(tmp_path):
    session = _session()
    _client(session).download_attachment("509295", tmp_path / "a.png")
    assert session.calls[-1]["stream"] is True


def test_main_exits_1_when_an_attachment_failed(tmp_path, capsys):
    session = _session()
    session.routes["/rest/api/3/attachment/content/509295"] = _Response(status_code=500)
    assert main(["ADP-1", str(tmp_path)], client_factory=lambda: _client(session)) == 1
    assert "failed: 509295" in capsys.readouterr().err


def test_index_escapes_pipes_and_line_breaks_in_jira_values(tmp_path):
    item = {"id": "8", "filename": "a|b\nc.png", "mimeType": "image/png", "size": 1,
            "created": "2026-10-06T10:00:00.000+0200", "author": {"displayName": "Evil | Name"}}
    session = _Session({
        "/rest/api/3/issue/ADP-4?fields=attachment": _Response(json_data={"fields": {"attachment": [item]}}),
        "/rest/api/3/attachment/content/8": _Response(content=b"x"),
    })
    fetch_attachments(_client(session), "ADP-4", tmp_path)
    row = (tmp_path / "index.md").read_text().splitlines()[-1]
    assert row.count(" | ") == 4 and "Evil \\| Name" in row and "a\\|b c.png" in row


class _BrokenStream(_Response):
    def iter_content(self, chunk_size=1):
        yield b"partial"
        raise requests.ConnectionError("dropped")


def test_a_download_that_breaks_midway_leaves_no_partial_file_and_closes_the_response(tmp_path):
    session = _session()
    broken = _BrokenStream(content=b"")
    broken.closed = False
    broken.close = lambda: setattr(broken, "closed", True)
    session.routes["/rest/api/3/attachment/content/509295"] = broken
    saved, _skipped, failed = fetch_attachments(_client(session), "ADP-1", tmp_path)
    assert [f["id"] for f in failed] == ["509295"]
    assert not [p for p in tmp_path.iterdir() if p.name.startswith("509295")]
    assert broken.closed is True


def test_index_escapes_backslashes_before_pipes():
    from frontend_test.jira_attachments import _cell
    assert _cell("A\\|B") == "A\\\\\\|B"


def test_a_big_screenshot_with_a_missing_mime_type_is_still_downloaded(tmp_path):
    item = {"id": "9", "filename": "Screen Shot.PNG", "mimeType": "", "size": 999_999_999,
            "created": "2026-10-06T10:00:00.000+0200", "author": {"displayName": "Omar"}}
    session = _Session({
        "/rest/api/3/issue/ADP-5?fields=attachment": _Response(json_data={"fields": {"attachment": [item]}}),
        "/rest/api/3/attachment/content/9": _Response(content=b"img"),
    })
    saved, skipped, _failed = fetch_attachments(_client(session), "ADP-5", tmp_path)
    assert [p.name for p in saved] == ["9-Screen_Shot.PNG"] and skipped == []


def test_the_index_shows_why_a_download_failed(tmp_path):
    session = _session()
    session.routes["/rest/api/3/attachment/content/509295"] = _Response(status_code=403)
    fetch_attachments(_client(session), "ADP-1", tmp_path)
    row = [r for r in (tmp_path / "index.md").read_text().splitlines() if r.startswith("| 509295")][0]
    assert "failed (HTTPError: 403" in row
