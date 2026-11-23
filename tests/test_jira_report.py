"""Unit tests for jira_report.py -- ValidationReport -> Jira ADF comment."""

from pathlib import Path

from frontend_test.jira_report import build_report_adf, evidence_files, render_markdown, upload_evidence
from frontend_test.validation_report import (
    DISCLAIMER,
    FAIL,
    PARTIAL,
    PASS,
    AcResult,
    Evidence,
    Finding,
    ProbeResult,
    Scenario,
    ValidationReport,
)


def _report(tmp_path: Path, **overrides) -> ValidationReport:
    fields = dict(
        ticket_key="MES-3535",
        ticket_title="WhatsApp audio with caption",
        stage="staging",
        app="storefront",
        build="abc1234",
        tested_on="Google Chrome 154",
        date="2026-10-05",
        acs=[
            AcResult(ac_id="AC1", title="Audio sent first", status=PASS, actual="Two bubbles, audio then text",
                     evidence=[Evidence(path="ac1.png", caption="two bubbles")]),
            AcResult(ac_id="AC2", title="Caption delivered", status=PARTIAL, actual="Echo not received"),
        ],
        findings=[Finding(
            severity="ux", title="Timestamp shows the same minute", where="Conversation view",
            steps=["Send audio with caption", "Look at both bubbles"], expected="Distinct order",
            actual="Same minute", why="Order unclear", fix="Show seconds on hover",
            evidence=[Evidence(path="f1.png", caption="annotated"),
                      Evidence(kind="text", caption="GraphQL", text='{"op": "SendMessage"}')],
        )],
        probes=[ProbeResult(title="Double-click Send", status=PASS, detail="one request")],
        videos=[Evidence(path="run.webm", kind="video", caption="full run")],
        mr_url="https://ci.example.com/example/group/app/-/merge_requests/6443",
    )
    fields.update(overrides)
    report = ValidationReport(**fields)
    report.save(tmp_path / "results.json")
    return report


def _texts(node) -> str:
    if isinstance(node, list):
        return "".join(_texts(n) for n in node)
    out = node.get("text", "")
    for child in node.get("content", []):
        out += _texts(child)
    return out


def _media_ids(nodes):
    found = []
    for n in nodes:
        if n.get("type") == "media":
            found.append(n["attrs"]["id"])
        found += _media_ids(n.get("content", []))
    return found


def _all_media(tmp_path, report):
    return {p: f"media-{Path(p).stem}" for p in evidence_files(report)}


def test_first_node_is_the_verdict_line(tmp_path):
    adf = build_report_adf(_report(tmp_path), {})
    assert _texts(adf[0]) == "Validation PARTIAL ⚠️"


def test_failed_verdict(tmp_path):
    report = _report(tmp_path, acs=[AcResult(ac_id="AC1", title="t", status=FAIL, actual="broken",
                                                     steps=["open it"], expected="works")])
    assert _texts(build_report_adf(report, {})[0]) == "Validation FAILED ❌"


def test_context_names_stage_app_build_and_browser(tmp_path):
    text = _texts(build_report_adf(_report(tmp_path), {})[1:3])
    for expected in ("MES-3535", "Staging (post-merge)", "Storefront", "abc1234", "Google Chrome 154", "2026-10-05"):
        assert expected in text


def test_ac_table_has_header_and_one_row_per_ac(tmp_path):
    adf = build_report_adf(_report(tmp_path), {})
    table = next(n for n in adf if n["type"] == "table")
    rows = table["content"]
    assert len(rows) == 3
    assert _texts(rows[0]) == "ACWhat was checkedActual resultStatus"
    assert _texts(rows[1]).endswith("✅") and _texts(rows[2]).endswith("⚠️")


def test_finding_block_has_every_detail_in_order_then_inline_image(tmp_path):
    report = _report(tmp_path)
    adf = build_report_adf(report, _all_media(tmp_path, report))
    text = _texts(adf)
    order = ["UX improvement · Timestamp shows the same minute", "Where:", "Steps to reproduce",
             "Send audio with caption", "Expected:", "Actual:", "Why it matters:", "Suggested fix:"]
    positions = [text.index(s) for s in order]
    assert positions == sorted(positions)
    assert "media-f1" in _media_ids(adf)


def test_text_evidence_renders_as_a_code_block(tmp_path):
    adf = build_report_adf(_report(tmp_path), {})
    blocks = [n for n in adf if n["type"] == "codeBlock"]
    assert blocks and '{"op": "SendMessage"}' in _texts(blocks[0])


def test_rejected_screenshot_is_stated_not_dropped(tmp_path):
    report = _report(tmp_path)
    media = _all_media(tmp_path, report)
    media[report.resolve("f1.png")] = None
    text = _texts(build_report_adf(report, media))
    assert "Screenshot could not be attached (Jira rejected the file): f1.png" in text


def test_video_inline_when_uploaded(tmp_path):
    report = _report(tmp_path)
    assert "media-run" in _media_ids(build_report_adf(report, _all_media(tmp_path, report)))


def test_video_falls_back_to_the_mr_link_when_rejected(tmp_path):
    report = _report(tmp_path)
    media = _all_media(tmp_path, report)
    media[report.resolve("run.webm")] = None
    text = _texts(build_report_adf(report, media))
    assert "Video too large for Jira" in text and report.mr_url in text


def test_disclaimer_is_second_to_last_and_footer_last(tmp_path):
    adf = build_report_adf(_report(tmp_path), {})
    assert _texts(adf[-2]) == DISCLAIMER
    assert _texts(adf[-1]) == "🤖 Verified via messaging-frontend-canary-dev-qa-test"


def test_backend_report_uses_the_api_footer(tmp_path):
    report = _report(tmp_path, app="backend", tested_on="API", videos=[])
    assert _texts(build_report_adf(report, {})[-1]) == "🤖 Verified via Backend_Test-dev-qa-test"


def test_evidence_files_lists_each_image_and_video_once(tmp_path):
    report = _report(tmp_path)
    files = evidence_files(report)
    assert [Path(f).name for f in files] == ["ac1.png", "f1.png", "run.webm"]


class _FakeUploader:
    def __init__(self, rejected=()):
        self.rejected, self.uploads = set(rejected), []

    def upload_attachment_id(self, key, path):
        self.uploads.append((key, path))
        return None if Path(path).name in self.rejected else f"att-{Path(path).stem}"

    def media_id_for_attachment(self, attachment_id):
        return attachment_id.replace("att-", "media-")


def test_upload_evidence_maps_each_file_to_its_media_id(tmp_path):
    uploader = _FakeUploader(rejected={"run.webm"})
    media = upload_evidence(uploader, "MES-3535", ["/x/ac1.png", "/x/run.webm"])
    from frontend_test.jira_report import UploadResult
    assert media == {"/x/ac1.png": UploadResult(media_id="media-ac1", attachment_url="/rest/api/3/attachment/content/att-ac1"),
                     "/x/run.webm": None}
    assert uploader.uploads == [("MES-3535", "/x/ac1.png"), ("MES-3535", "/x/run.webm")]


def test_markdown_preview_starts_with_verdict_and_ends_with_footer(tmp_path):
    md = render_markdown(_report(tmp_path)).strip().splitlines()
    assert md[0] == "# Validation PARTIAL ⚠️"
    assert md[-1] == "🤖 Verified via messaging-frontend-canary-dev-qa-test"
    assert any("Suggested fix" in line for line in md)


def test_uploaded_but_not_inline_file_says_so_and_links_the_attachment(tmp_path):
    from frontend_test.jira_report import UploadResult
    report = _report(tmp_path)
    media = _all_media(tmp_path, report)
    media[report.resolve("f1.png")] = UploadResult(media_id=None, attachment_url="https://example/att/9")
    adf = build_report_adf(report, media)
    text = _texts(adf)
    assert "Screenshot attached but could not be shown inline: f1.png" in text
    assert "rejected" not in text.split("f1.png")[0][-80:]


def test_no_text_node_is_ever_empty(tmp_path):
    report = _report(tmp_path)
    report.videos[0].caption = ""
    def walk(nodes):
        for n in nodes:
            if n.get("type") == "text":
                assert n["text"].strip(), n
            walk(n.get("content", []))
    walk(build_report_adf(report, {}))


def test_upload_evidence_records_lookup_failures_separately_from_rejections():
    from frontend_test.jira_report import UploadResult

    class Uploader(_FakeUploader):
        def media_id_for_attachment(self, attachment_id):
            return None  # uploaded, but no media id came back

    media = upload_evidence(Uploader(), "MES-1", ["/x/ok.png"])
    assert isinstance(media["/x/ok.png"], UploadResult) and media["/x/ok.png"].media_id is None


def _media_nodes(nodes):
    found = []
    for n in nodes:
        if n.get("type") == "mediaSingle":
            found.append(n)
        found += _media_nodes(n.get("content", []))
    return found


def test_inline_media_carries_size_and_name_so_jira_opens_it_full_screen(tmp_path):
    """MES-5425 (2026-10-14): media with only id/collection showed as a small
    box and would not open full screen in Jira."""
    import struct, zlib
    png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 1400, 900) + b"\x08\x02\x00\x00\x00"
    report = _report(tmp_path)
    Path(report.resolve("f1.png")).write_bytes(png + struct.pack(">I", zlib.crc32(png[12:])))
    nodes = {n["content"][0]["attrs"]["alt"]: n for n in _media_nodes(build_report_adf(report, _all_media(tmp_path, report)))}
    single = nodes["f1.png"]
    assert single["attrs"] == {"layout": "align-start", "width": 760, "widthType": "pixel"}
    assert (single["content"][0]["attrs"]["width"], single["content"][0]["attrs"]["height"]) == (1400, 900)
    video = nodes["run.webm"]["content"][0]["attrs"]
    assert (video["width"], video["height"]) == (1280, 800)  # missing file -> canary video size


def test_media_size_reads_mp4_and_webm(tmp_path):
    from frontend_test.jira_report import media_size
    import struct
    tkhd = b"\x00" * 4 + b"tkhd" + b"\x00" * 76 + struct.pack(">II", 1400 << 16, 900 << 16)
    audio = b"\x00" * 4 + b"tkhd" + b"\x00" * 84
    moov = audio + tkhd
    moov = struct.pack(">I", len(moov) + 8) + b"moov" + moov
    ftyp = b"\x00\x00\x00\x20ftypisom" + b"\x00" * 20
    (tmp_path / "a.mp4").write_bytes(ftyp + moov)
    # moov after 2 MB of video data (Qodo, MR !36)
    mdat = struct.pack(">I", 2_000_008) + b"mdat" + b"\x00" * 2_000_000
    (tmp_path / "late.mp4").write_bytes(ftyp + mdat + moov)
    assert media_size(str(tmp_path / "late.mp4")) == (1400, 900)
    (tmp_path / "a.webm").write_bytes(b"\x1a\x45\xdf\xa3" + b"\xb0\x81\x07" + b"\x16\x54\xae\x6b" + b"\x00" * 6 + b"\xb0\x82\x05\x78\xba\x82\x03\x84")
    assert media_size(str(tmp_path / "a.mp4")) == (1400, 900)
    assert media_size(str(tmp_path / "a.webm")) == (1400, 900)


def test_failed_ac_gets_steps_to_reproduce_with_its_evidence(tmp_path):
    """User, 2026-10-14: a failed validation must say how to reproduce it."""
    ac = AcResult(ac_id="AC2", title="Default channel", status=FAIL, actual="SMS",
                  preconditions="Agent 289335, conversation 888632", steps=["Open the conversation", "Look at the composer"],
                  expected="WhatsApp", evidence=[Evidence(path="ac2.png")])
    report = _report(tmp_path, acs=[ac])
    adf = build_report_adf(report, _all_media(tmp_path, report))
    text = _texts(adf)
    order = ["AC2: steps to reproduce", "Preconditions:", "Agent 289335", "Open the conversation",
             "Look at the composer", "Expected:", "WhatsApp", "Actual:", "SMS"]
    at = text.index("Agent 289335") - 1  # after the AC table, which also says "SMS"
    for piece in order[2:]:
        at = text.index(piece, at + 1)
    assert text.index("AC2: steps to reproduce") < text.index("Preconditions:") < text.index("Agent 289335")
    assert "media-ac2" in _media_ids(adf)
    md = render_markdown(report)
    assert "#### AC2: steps to reproduce" in md and "1. Open the conversation" in md and "**Expected:** WhatsApp" in md


# --- before vs after layout ---------------------------------------------------


def _scenario_report(tmp_path: Path, status=FAIL, **overrides) -> ValidationReport:
    fail = status == FAIL
    fields = dict(
        ticket_key="MES-000", ticket_title="Dummy ticket", stage="preview", app="storefront", build="abc1234",
        tested_on="Google Chrome 154", date="2026-10-16",
        acs=[AcResult(ac_id="AC1", title="Caption is sent", status=status, actual="Caption missing" if fail else "Caption sent",
                      note="1 of 2 scenarios fail" if fail else "all scenarios pass",
                      steps=["Send audio with a caption"] if fail else [], expected="Caption sent",
                      evidence=[Evidence(path="ac1.png", caption="ac shot")] if not fail else [])],
        scenarios=[
            Scenario(number="1", title="Audio without caption", data="n/a", before="Sent", after="Sent", status=PASS,
                     evidence=[Evidence(path="s1.png", caption="s1 shot")]),
            Scenario(number="2", title="Audio with caption", data="conversation 100001", before="Caption lost",
                     after="Caption missing" if fail else "Caption sent", status=status,
                     evidence=[Evidence(path="s2.png")],
                     why="The caption is dropped" if fail else "", preconditions="Line with MMS enabled" if fail else "",
                     steps=["Open conversation 100001", "Send audio with a caption"] if fail else [],
                     expected="Caption sent"),
        ],
        findings=[Finding(severity="ux", title="Slow spinner", where="Composer", steps=["Send audio"],
                          expected="Fast", actual="Slow", why="Looks stuck", fix="Show progress")],
        videos=[Evidence(path="run.webm", kind="video", caption="full run")],
        summary="Scenario 2 fails on the preview", what_changed="The dev changed the composer",
        next_step="Fix scenario 2 and retest", mr_url="https://ci.example.com/example/app/-/merge_requests/1",
    )
    fields.update(overrides)
    report = ValidationReport(**fields)
    report.save(tmp_path / "results.json")
    return report


def _headings(nodes) -> list[tuple[int, str]]:
    return [(n["attrs"]["level"], _texts(n)) for n in nodes if n["type"] == "heading"]


def _table_rows(nodes, index=0) -> list[list[str]]:
    table = [n for n in nodes if n["type"] == "table"][index]
    return [[_texts(cell) for cell in row["content"]] for row in table["content"]]


def test_scenario_layout_adf_sections_come_in_the_specified_order(tmp_path):
    report = _scenario_report(tmp_path)
    nodes = build_report_adf(report, {})
    assert _headings(nodes) == [
        (2, "Validation FAILED ❌: MR preview vs Staging main (build abc1234)"),
        (3, "What changed since the last test"),
        (3, "Test Scenarios"),
        (3, "Acceptance criteria"),
        (4, "AC1: steps to reproduce"),
        (3, "Why scenario 2 fails"),
        (4, "Scenario 2: steps to reproduce"),
        (3, "Also noted (not blocking)"),
        (4, "UX improvement · Slow spinner"),
        (3, "Next"),
        (3, "Evidence"),
        (3, "Test video"),
    ]
    paragraphs = [_texts(n) for n in nodes if n["type"] == "paragraph"]
    assert paragraphs[0] == "Result: Scenario 2 fails on the preview"
    assert paragraphs[1] == "Ticket: MES-000: Dummy ticket"
    assert paragraphs[2].startswith("Stage: MR preview   |   App: Storefront   |   Tested on: Google Chrome 154")
    assert "Build: abc1234" in paragraphs[2] and "Date: 2026-10-16" in paragraphs[2]
    assert paragraphs[3].startswith("MR: https://ci.example.com/example/app")
    assert _texts(nodes[-2]) == DISCLAIMER and _texts(nodes[-1]) == report.footer_line


def test_scenario_layout_markdown_sections_come_in_the_specified_order(tmp_path):
    report = _scenario_report(tmp_path)
    lines = render_markdown(report).splitlines()
    assert lines[0] == "# Validation FAILED ❌: MR preview vs Staging main (build abc1234)"
    wanted = ["**Result:** Scenario 2 fails on the preview", "**Ticket:** MES-000: Dummy ticket",
              "**Stage:** MR preview | **App:** Storefront | **Tested on:** Google Chrome 154 | **Build:** abc1234 | **Date:** 2026-10-16",
              "## What changed since the last test", "## Test Scenarios", "## Acceptance criteria",
              "#### AC1: steps to reproduce", "## Why scenario 2 fails", "#### Scenario 2: steps to reproduce",
              "## Also noted (not blocking)", "## Next", "## Evidence", "## Test video", DISCLAIMER]
    positions = [lines.index(w) for w in wanted]
    assert positions == sorted(positions)
    assert lines[-1] == report.footer_line


def test_passed_scenario_report_renders_without_failure_blocks(tmp_path):
    report = _scenario_report(tmp_path, status=PASS)
    md = render_markdown(report)
    assert md.startswith("# Validation PASSED ✅: MR preview vs Staging main (build abc1234)")
    assert "Why scenario" not in md and "steps to reproduce" not in md
    assert "all scenarios pass" in md
    assert all(h[1] != "Why scenario 2 fails" for h in _headings(build_report_adf(report, {})))


def test_scenarios_table_header_uses_default_and_custom_labels(tmp_path):
    default = _table_rows(build_report_adf(_scenario_report(tmp_path), {}))[0]
    assert default == ["#", "Scenario", "Test data", "Staging main", "MR preview", "Status"]
    custom = _scenario_report(tmp_path, before_label="Old build", after_label="New build")
    assert _table_rows(build_report_adf(custom, {}))[0][3:5] == ["Old build", "New build"]
    assert "| # | Scenario | Test data | Old build | New build | Status |" in render_markdown(custom)


def test_scenario_rows_show_data_before_after_and_status_emoji(tmp_path):
    rows = _table_rows(build_report_adf(_scenario_report(tmp_path), {}))
    assert rows[2] == ["2", "Audio with caption", "conversation 100001", "Caption lost", "Caption missing", "❌"]
    assert rows[1][-1] == "✅"


def test_ac_table_shows_the_note_next_to_the_status(tmp_path):
    rows = _table_rows(build_report_adf(_scenario_report(tmp_path), {}), index=1)
    assert rows == [["AC", "Status"], ["AC1. Caption is sent", "❌ 1 of 2 scenarios fail"]]
    assert "| AC1. Caption is sent | ❌ 1 of 2 scenarios fail |" in render_markdown(_scenario_report(tmp_path))


def test_ac_without_a_note_shows_only_the_emoji(tmp_path):
    report = _scenario_report(tmp_path, status=PASS)
    report.acs[0].note = ""
    assert _table_rows(build_report_adf(report, {}), index=1)[1] == ["AC1. Caption is sent", "✅"]


def test_failed_scenario_block_has_preconditions_steps_expected_and_actual(tmp_path):
    nodes = build_report_adf(_scenario_report(tmp_path), {})
    start = [i for i, n in enumerate(nodes) if _texts(n) == "Scenario 2: steps to reproduce"][0]
    block = nodes[start + 1:start + 5]
    assert _texts(block[0]) == "Preconditions: Line with MMS enabled"
    assert block[1]["type"] == "orderedList" and "Open conversation 100001" in _texts(block[1])
    assert _texts(block[2]) == "Expected: Caption sent"
    assert _texts(block[3]) == "Actual: Caption missing"
    assert _texts(nodes[start - 1]) == "The caption is dropped"


def test_scenario_evidence_is_uploaded_and_grouped_under_evidence(tmp_path):
    report = _scenario_report(tmp_path)
    files = evidence_files(report)
    assert [Path(f).name for f in files] == ["s1.png", "s2.png", "run.webm"]
    media = {f: f"media-{Path(f).stem}" for f in files}
    nodes = build_report_adf(report, media)
    after = nodes[[i for i, n in enumerate(nodes) if _texts(n) == "Evidence"][0]:]
    labels = [_texts(n) for n in after if n["type"] == "paragraph"][:3]
    assert labels[0] == "Scenario 1: Audio without caption"
    assert "Scenario 2: Audio with caption" in labels
    assert "media-s1" in str(after) and "media-s2" in str(after)
    md = render_markdown(report)
    assert "**Scenario 1: Audio without caption**" in md and "[image: s1.png] — s1 shot" in md


def test_passed_ac_evidence_is_listed_under_its_ac_id_in_the_evidence_section(tmp_path):
    report = _scenario_report(tmp_path, status=PASS)
    assert "**AC1**" in render_markdown(report)
    assert "ac1.png" in [Path(f).name for f in evidence_files(report)]


def test_report_without_scenarios_keeps_the_standard_layout(tmp_path):
    report = _report(tmp_path)
    md = render_markdown(report)
    assert report.scenarios == []
    assert md.startswith(f"# {report.verdict_line}\n")
    assert "| AC | What was checked | Actual result | Status |" in md
    assert "## Findings beyond the ACs" in md and "Test Scenarios" not in md
    assert "Findings beyond the ACs" in [h[1] for h in _headings(build_report_adf(report, {}))]


def test_scenario_table_cells_escape_pipes_and_line_breaks(tmp_path):
    report = _scenario_report(tmp_path)
    report.scenarios[0].title = "Send | receive\nagain"
    lines = render_markdown(report).splitlines()
    row = next(line for line in lines if line.startswith("| 1 |"))
    assert "Send \\| receive again" in row
    assert row.count(" | ") == 5


def test_a_bug_finding_is_not_filed_as_not_blocking(tmp_path):
    report = _scenario_report(tmp_path)
    report.findings[0].severity = "bug"
    lines = render_markdown(report).splitlines()
    assert "## Findings beyond the ACs" in lines
    assert "## Also noted (not blocking)" not in lines


def test_blocked_reason_is_shown_right_under_the_verdict(tmp_path):
    report = _report(tmp_path, blocked_reason="check exited 1")
    adf = build_report_adf(report, {})
    assert _texts(adf[0]) == "Validation BLOCKED ⛔" and _texts(adf[1]) == "Blocked: check exited 1"
    md = render_markdown(report).splitlines()
    assert md[0] == "# Validation BLOCKED ⛔" and "Blocked: check exited 1" in md[1:3]
    assert "Blocked:" not in render_markdown(_report(tmp_path))


def test_blocked_reason_is_shown_in_the_before_after_layout(tmp_path):
    report = _scenario_report(tmp_path, blocked_reason="check exited 1")
    adf = build_report_adf(report, {})
    assert _texts(adf[1]) == "Blocked: check exited 1"
    assert "Blocked: check exited 1" in render_markdown(report).splitlines()[1:3]
    assert "Blocked:" not in render_markdown(_scenario_report(tmp_path))


def test_ac_mismatch_line_is_shown_in_markdown_and_adf(tmp_path):
    report = _report(tmp_path, acs=[AcResult(ac_id="R0-S", title="t", status=PASS, actual="ok",
                                             ac_mismatch="AC 1 says key; the diff returns code")])
    assert "AC mismatch: AC 1 says key; the diff returns code" in render_markdown(report)
    assert "AC mismatch: AC 1 says key; the diff returns code" in _texts(build_report_adf(report, {}))
    plain = _report(tmp_path)
    assert "AC mismatch" not in render_markdown(plain)


def test_ac_mismatch_line_is_shown_in_the_before_after_layout(tmp_path):
    report = _report(tmp_path, acs=[AcResult(ac_id="AC1", title="t", status=PASS, actual="ok", ac_mismatch="AC 1 says key; diff returns code")],
                     scenarios=[Scenario(number="1", title="s", data="n/a", before="b", after="a", status=PASS)])
    assert "AC mismatch: AC 1 says key; diff returns code" in render_markdown(report)
    assert "AC mismatch: AC 1 says key; diff returns code" in _texts(build_report_adf(report, {}))


def test_ac_mismatch_downgrades_a_pass_to_partial_and_adds_a_summary_line(tmp_path):
    report = _report(tmp_path, acs=[AcResult(ac_id="R0-S", title="t", status=PASS, actual="ok", ac_mismatch="AC 1 says key; the diff returns code"),
                                    AcResult(ac_id="R1-S", title="u", status=PASS, actual="ok")])
    assert report.verdict == PARTIAL and report.verdict_line.startswith("Validation PARTIAL")
    md = render_markdown(report).splitlines()
    assert md[0].startswith("# Validation PARTIAL")
    assert any(ln.strip("*").startswith("AC mismatch: 1 check") and "human decision" in ln for ln in md[:4])
    adf_text = _texts(build_report_adf(report, {}))
    assert "human decision" in adf_text
    failed = _report(tmp_path, acs=[AcResult(ac_id="A", title="t", status=FAIL, actual="x", steps=["s"], expected="e", ac_mismatch="m")])
    assert failed.verdict == FAIL  # a fail stays a fail


def test_decisions_used_are_listed_in_markdown_and_adf(tmp_path):
    report = _report(tmp_path, decisions=["comment 2026-10-21 by Dev: use code, not key"])
    md = render_markdown(report)
    assert "Ticket decisions used" in md and "- comment 2026-10-21 by Dev: use code, not key" in md
    assert "comment 2026-10-21 by Dev: use code, not key" in _texts(build_report_adf(report, {}))
    assert "Ticket decisions used" not in render_markdown(_report(tmp_path))


def test_covered_elsewhere_is_listed_in_markdown_and_adf(tmp_path):
    report = _report(tmp_path, covered_elsewhere=["Twilio 429 still returns 500: unit test in the MR"])
    md = render_markdown(report)
    assert "Not testable on staging (check elsewhere)" in md and "- Twilio 429 still returns 500: unit test in the MR" in md
    assert "Twilio 429 still returns 500" in _texts(build_report_adf(report, {}))
    assert "Not testable on staging" not in render_markdown(_report(tmp_path))
