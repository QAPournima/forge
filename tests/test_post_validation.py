"""Unit tests for the post_validation CLI: draft by default, --post to send."""

from pathlib import Path

import pytest

from frontend_test.post_validation import main
from frontend_test.validation_report import PASS, AcResult, Evidence, ValidationReport


RUN_ID = "20261005-153000"


def _write_results(tmp_path: Path, approved: bool = True) -> Path:
    stage = tmp_path / "staging"
    run = stage / RUN_ID
    run.mkdir(parents=True)
    if approved:
        (stage / "progress.md").write_text(
            f'# MES-3535\nAPPROVED-POST MES-3535 staging {RUN_ID} -- user said "yes post" (2026-10-05)\n')
    (run / "ac1.png").write_bytes(b"png")
    report = ValidationReport(
        ticket_key="MES-3535", ticket_title="Audio + caption", stage="staging", app="storefront",
        build="abc1234", tested_on="Google Chrome 154", date="2026-10-05",
        acs=[AcResult(ac_id="AC1", title="split", status=PASS, actual="two bubbles",
                      evidence=[Evidence(path="ac1.png")])],
    )
    path = run / "results.json"
    report.save(path)
    return path


class FakeClient:
    base_url = "https://example.atlassian.net"

    def __init__(self):
        self.calls = []

    def upload_attachment_id(self, key, path):
        self.calls.append(("upload", key, Path(path).name))
        return "att-1"

    def media_id_for_attachment(self, attachment_id):
        self.calls.append(("media", attachment_id))
        return "media-1"

    def post_comment(self, key, content):
        self.calls.append(("post", key, content))
        return "777"


def test_draft_is_the_default_and_makes_no_network_calls(tmp_path, capsys):
    results = _write_results(tmp_path)
    client = FakeClient()
    assert main([str(results)], client_factory=lambda: client) == 0
    assert client.calls == []
    preview = (results.parent / "jira_comment_preview.md").read_text()
    assert preview.startswith("# Validation PASSED ✅")
    out = capsys.readouterr().out
    assert "DRAFT" in out and "ac1.png" in out and "--post" in out
    assert f"APPROVED-POST MES-3535 staging {RUN_ID}" in out


def test_post_uploads_each_file_once_and_posts_one_comment(tmp_path, capsys):
    results = _write_results(tmp_path)
    client = FakeClient()
    assert main([str(results), "--post"], client_factory=lambda: client) == 0
    kinds = [c[0] for c in client.calls]
    assert kinds == ["upload", "media", "post"]
    content = client.calls[-1][2]
    assert content[0]["content"][0]["text"] == "Validation PASSED ✅"
    assert "https://example.atlassian.net/browse/MES-3535?focusedCommentId=777" in capsys.readouterr().out


def test_post_without_credentials_exits_2_and_names_the_variables(tmp_path, capsys, monkeypatch):
    results = _write_results(tmp_path)
    for var in ("JIRA_BASE_URL", "ATLASSIAN_EMAIL", "ATLASSIAN_API_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("frontend_test.post_validation.load_dotenv", lambda *a, **k: None)
    assert main([str(results), "--post"]) == 2
    err = capsys.readouterr().err
    assert "JIRA_BASE_URL" in err and "ATLASSIAN_API_TOKEN" in err


def test_post_stops_before_uploading_when_a_local_file_is_missing(tmp_path, capsys):
    results = _write_results(tmp_path)
    (results.parent / "ac1.png").unlink()
    client = FakeClient()
    assert main([str(results), "--post"], client_factory=lambda: client) == 2
    assert client.calls == []
    assert "ac1.png" in capsys.readouterr().err


def test_post_without_recorded_approval_exits_2_before_any_network_call(tmp_path, capsys):
    results = _write_results(tmp_path, approved=False)
    client = FakeClient()
    assert main([str(results), "--post"], client_factory=lambda: client) == 2
    assert client.calls == []
    assert f"APPROVED-POST MES-3535 staging {RUN_ID}" in capsys.readouterr().err


@pytest.mark.parametrize("line", [
    'APPROVED-POST MES-3535 staging 20261001-090000 -- user said "yes post"',  # older run
    f'APPROVED-POST MES-9999 staging {RUN_ID} -- user said "yes post"',          # other ticket
    f'Draft shown; waiting for APPROVED-POST MES-3535 staging {RUN_ID}',          # not a line start
    f'APPROVED-POST MES-3535 staging {RUN_ID}-rerun -- user said "yes post"',    # run whose name starts with this one
])
def test_approval_for_another_run_or_ticket_does_not_count(tmp_path, line):
    results = _write_results(tmp_path, approved=False)
    (results.parent.parent / "progress.md").write_text(line + "\n")
    client = FakeClient()
    assert main([str(results), "--post"], client_factory=lambda: client) == 2
    assert client.calls == []


def test_bare_approval_line_without_a_note_counts(tmp_path):
    results = _write_results(tmp_path, approved=False)
    (results.parent.parent / "progress.md").write_text(f"APPROVED-POST MES-3535 staging {RUN_ID}\n")
    client = FakeClient()
    assert main([str(results), "--post"], client_factory=lambda: client) == 0


def test_non_utf8_progress_file_is_refused_not_a_crash(tmp_path, capsys):
    results = _write_results(tmp_path, approved=False)
    (results.parent.parent / "progress.md").write_bytes(b"\xff\xfe not utf-8 \x80\n")
    client = FakeClient()
    assert main([str(results), "--post"], client_factory=lambda: client) == 2
    assert client.calls == [] and "APPROVED-POST" in capsys.readouterr().err


def test_non_utf8_progress_file_with_an_approval_line_is_still_refused(tmp_path, capsys):
    results = _write_results(tmp_path, approved=False)
    (results.parent.parent / "progress.md").write_bytes(
        b"\xff stray bytes\n" + f"APPROVED-POST MES-3535 staging {RUN_ID}\n".encode())
    client = FakeClient()
    assert main([str(results), "--post"], client_factory=lambda: client) == 2
    assert client.calls == [] and "not valid UTF-8" in capsys.readouterr().err


def test_approval_for_another_stage_with_the_same_run_name_does_not_count(tmp_path):
    results = _write_results(tmp_path, approved=False)
    (tmp_path / "progress.md").write_text(f'APPROVED-POST MES-3535 preview {RUN_ID} -- user said "yes post"\n')
    client = FakeClient()
    assert main([str(results), "--post"], client_factory=lambda: client) == 2
    assert client.calls == []


def test_unreadable_progress_file_is_skipped_and_the_search_goes_on(tmp_path, capsys, monkeypatch):
    results = _write_results(tmp_path, approved=True)          # approval in the stage folder
    blocked = results.parent / "progress.md"                    # unreadable one in the run folder
    blocked.write_text("notes\n")
    real_read_text = Path.read_text

    def read_text(self, *args, **kwargs):  # chmod(0) doesn't block root, and CI runs as root
        if self.resolve() == blocked.resolve():
            raise PermissionError(13, "Permission denied")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    client = FakeClient()
    assert main([str(results), "--post"], client_factory=lambda: client) == 0
    assert "Skipped" in capsys.readouterr().err
