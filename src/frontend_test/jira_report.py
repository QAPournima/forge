"""Render a ValidationReport as one Jira comment (real ADF nodes).

Two layouts, picked by whether the report has scenarios.

Standard (no scenarios), top to bottom: verdict line, context,
acceptance-criteria table, AC evidence, findings (each fully written out with
its annotated screenshot inline), exploratory checks, test video, disclaimer,
tool footer.

Before vs after (report.scenarios set), top to bottom: title line
("<after> vs <before>"), result summary, context, what changed, Test
Scenarios table (one before/after column pair), acceptance criteria table
(with notes) plus steps to reproduce for failed ACs, "Why scenario N fails"
blocks with steps to reproduce, findings as "Also noted", exploratory checks,
next step, one Evidence section grouped by scenario, test video, disclaimer,
tool footer.

Images and videos render inline through ADF media nodes, which need the
Media Services id behind each Jira attachment (see
JiraClient.media_id_for_attachment). A file Jira rejects is stated in the
comment, never silently dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from frontend_test.jira_client import (
    _adf_heading,
    _adf_paragraph,
    _adf_table_cell,
    _adf_table_row,
    _adf_text,
    video_attachment_or_fallback_paragraph,
)
from frontend_test.validation_report import (
    APP_LABELS,
    BLOCKED,
    DISCLAIMER,
    FAIL,
    STAGE_LABELS,
    STATUS_CELL,
    Evidence,
    Scenario,
    ValidationReport,
)


BLOCKING_SEVERITIES = ("bug", "risk")


@dataclass
class UploadResult:
    """A file Jira accepted. media_id is None when Jira didn't hand back an id
    for inline display (the file is still attached; link to it instead)."""
    media_id: str | None
    attachment_url: str


def _media_entry(media: dict, path: str) -> tuple[str | None, str | None, bool]:
    """(media id, attachment url, was it uploaded) for a path; media values may be
    a plain media id string, an UploadResult, or None (Jira rejected the file)."""
    value = media.get(path)
    if isinstance(value, UploadResult):
        return value.media_id, value.attachment_url, True
    return value, None, value is not None


def _italic(text: str) -> dict:
    return {"type": "text", "text": text, "marks": [{"type": "em"}]}


# Playwright's record_video_size (login.create_context): used when a file's
# own size can't be read.
_DEFAULT_SIZE = (1280, 800)
_DISPLAY_WIDTH = 760


def _ebml_uint(data: bytes, element_id: bytes) -> int:
    """First unsigned-int value (1-4 bytes) of an EBML element, 0 if absent."""
    found = re.search(re.escape(element_id) + rb"([\x81-\x84])", data)
    if not found:
        return 0
    start = found.end()
    return int.from_bytes(data[start:start + found.group(1)[0] - 0x80], "big")


def _mp4_size(path: str) -> tuple[int, int] | None:
    """Video track size from an MP4's moov box. moov can sit after the video
    data, so walk the top-level boxes with seeks instead of reading the file."""
    with open(path, "rb") as f:
        while header := f.read(8):
            if len(header) < 8:
                return None
            size, kind = int.from_bytes(header[:4], "big"), header[4:]
            body = 8
            if size == 1:
                size, body = int.from_bytes(f.read(8), "big"), 16
            if kind == b"moov":
                moov = f.read((size - body) if size else -1)
                break
            if size == 0 or size < body:
                return None
            f.seek(size - body, 1)
        else:
            return None
    # Each track's tkhd box (84 bytes after the type in v0, 96 in v1) ends
    # with width and height as 16.16 fixed point; audio tracks have 0x0.
    for found in re.finditer(b"tkhd", moov):
        end = found.end() + (96 if moov[found.end():found.end() + 1] == b"\x01" else 84)
        w, h = int.from_bytes(moov[end - 8:end - 6], "big"), int.from_bytes(moov[end - 4:end - 2], "big")
        if w and h:
            return w, h
    return None


def media_size(path: str) -> tuple[int, int]:
    """(width, height) in pixels of a PNG, MP4 or WebM file; the canary video
    size when the file is missing or in another format."""
    try:
        with open(path, "rb") as f:
            head = f.read(1 << 20)
    except OSError:
        return _DEFAULT_SIZE
    if head[:8] == b"\x89PNG\r\n\x1a\n" and len(head) >= 24:
        return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    if head[4:8] == b"ftyp":
        size = _mp4_size(path)
        if size:
            return size
    if head[:4] == b"\x1a\x45\xdf\xa3":
        # WebM: PixelWidth (0xB0) and PixelHeight (0xBA) inside Tracks.
        tracks = head.find(b"\x16\x54\xae\x6b")
        if tracks >= 0:
            w, h = _ebml_uint(head[tracks:], b"\xb0"), _ebml_uint(head[tracks:], b"\xba")
            if w and h:
                return w, h
    return _DEFAULT_SIZE


def _media(media_id: str, path: str) -> dict:
    """An inline image/video the way Jira's own editor writes it. Without
    width, height and alt Jira shows a small box that won't open full screen."""
    width, height = media_size(path)
    return {
        "type": "mediaSingle",
        "attrs": {"layout": "align-start", "width": _DISPLAY_WIDTH, "widthType": "pixel"},
        "content": [{"type": "media", "attrs": {"type": "file", "id": media_id, "collection": "",
                                                "alt": Path(path).name, "width": width, "height": height}}],
    }


def _code_block(text: str) -> dict:
    return {"type": "codeBlock", "attrs": {}, "content": [{"type": "text", "text": text}]}


def _list(kind: str, items: list[list[dict]]) -> dict:
    return {"type": kind, "content": [{"type": "listItem", "content": [_adf_paragraph(*inline)]} for inline in items]}


def _labelled(label: str, value: str) -> dict:
    return _adf_paragraph(_adf_text(f"{label}: ", bold=True), _adf_text(value))


def evidence_files(report: ValidationReport) -> list[str]:
    """Every image/video file to upload, resolved and in comment order, once each."""
    seen, files = set(), []
    pieces = [e for ac in report.acs for e in ac.evidence]
    pieces += [e for sc in report.scenarios for e in sc.evidence]
    pieces += [e for f in report.findings for e in f.evidence]
    pieces += list(report.videos)
    for ev in pieces:
        if ev.kind == "text" or not ev.path:
            continue
        path = report.resolve(ev.path)
        if path not in seen:
            seen.add(path)
            files.append(path)
    return files


def upload_evidence(client, issue_key: str, files: list[str]) -> dict[str, UploadResult | None]:
    """Upload each file; return path -> UploadResult, or None when Jira rejected it."""
    media = {}
    base = getattr(client, "base_url", "")
    for path in files:
        attachment_id = client.upload_attachment_id(issue_key, path)
        if attachment_id is None:
            media[path] = None
            continue
        media[path] = UploadResult(media_id=client.media_id_for_attachment(attachment_id),
                                   attachment_url=f"{base}/rest/api/3/attachment/content/{attachment_id}")
    return media


def _file_node(report: ValidationReport, ev: Evidence, media: dict) -> dict:
    media_id, attachment_url, uploaded = _media_entry(media, report.resolve(ev.path))
    what, name = ("Video" if ev.kind == "video" else "Screenshot"), Path(ev.path).name
    if media_id:
        return _media(media_id, report.resolve(ev.path))
    if uploaded and attachment_url:
        return _adf_paragraph(_adf_text(f"{what} attached but could not be shown inline: "),
                              _adf_text(name, link=attachment_url))
    return _adf_paragraph(_adf_text(f"{what} could not be attached (Jira rejected the file): {name}"))


def _evidence_nodes(report: ValidationReport, items: list[Evidence], media: dict) -> list[dict]:
    nodes = []
    for ev in items:
        if ev.caption:
            nodes.append(_adf_paragraph(_italic(ev.caption)))
        if ev.kind == "text":
            nodes.append(_code_block(ev.text))
            continue
        nodes.append(_file_node(report, ev, media))
    return nodes


def _steps_nodes(preconditions: str, steps: list[str], expected: str, actual: str) -> list[dict]:
    """Preconditions (if any), numbered steps, then Expected and Actual."""
    nodes = [_labelled("Preconditions", preconditions)] if preconditions else []
    nodes.append(_list("orderedList", [[_adf_text(s)] for s in steps if s.strip()]))
    return nodes + [_labelled("Expected", expected), _labelled("Actual", actual)]


def _finding_nodes(report: ValidationReport, f, media: dict) -> list[dict]:
    nodes = [{"type": "heading", "attrs": {"level": 4}, "content": [_adf_text(f"{f.severity_label} · {f.title}")]},
             _labelled("Where", f.where), _adf_paragraph(_adf_text("Steps to reproduce", bold=True)),
             _list("orderedList", [[_adf_text(s)] for s in f.steps if s.strip()])]
    nodes += [_labelled("Expected", f.expected), _labelled("Actual", f.actual),
              _labelled("Why it matters", f.why), _labelled("Suggested fix", f.fix)]
    return nodes + _evidence_nodes(report, f.evidence, media)


def _probe_nodes(report: ValidationReport) -> list[dict]:
    return [_adf_heading("Exploratory checks"),
            _list("bulletList", [[_adf_text(f"{STATUS_CELL[p.status]} "), _adf_text(p.title, bold=True),
                                  _adf_text(f" — {p.detail}")] for p in report.probes])]


def _video_nodes(report: ValidationReport, media: dict) -> list[dict]:
    nodes = [_adf_heading("Test video")]
    for video in report.videos:
        _, _, uploaded = _media_entry(media, report.resolve(video.path))
        if video.caption:
            nodes.append(_adf_paragraph(_italic(video.caption)))
        if not uploaded and report.mr_url:
            nodes.append(video_attachment_or_fallback_paragraph(None, report.mr_url))
        else:
            nodes.append(_file_node(report, video, media))
    return nodes


def build_report_adf(report: ValidationReport, media: dict[str, str | None]) -> list[dict]:
    if report.scenarios:
        return _build_scenarios_adf(report, media)
    nodes = [{"type": "heading", "attrs": {"level": 2}, "content": [_adf_text(report.verdict_line)]}]
    if report.blocked_reason:
        nodes.append(_adf_paragraph(_adf_text(f"Blocked: {report.blocked_reason}")))
    if report.ac_mismatch_summary:
        nodes.append(_adf_paragraph(_adf_text(report.ac_mismatch_summary, bold=True)))
    nodes += [
        _adf_paragraph(_adf_text("Ticket: ", bold=True), _adf_text(f"{report.ticket_key}: {report.ticket_title}")),
        _adf_paragraph(
            _adf_text("Stage: ", bold=True), _adf_text(f"{STAGE_LABELS[report.stage]}   |   "),
            _adf_text("App: ", bold=True), _adf_text(f"{APP_LABELS[report.app]}   |   "),
            _adf_text("Build: ", bold=True), _adf_text(f"{report.build}   |   "),
            _adf_text("Tested on: ", bold=True), _adf_text(f"{report.tested_on}   |   "),
            _adf_text("Date: ", bold=True), _adf_text(report.date),
        ),
    ]
    if report.mr_url:
        nodes.append(_adf_paragraph(_adf_text("MR: ", bold=True), _adf_text(report.mr_url, link=report.mr_url)))

    nodes.append(_adf_heading("Acceptance criteria"))
    header = _adf_table_row([_adf_table_cell(_adf_text(h), header=True)
                             for h in ("AC", "What was checked", "Actual result", "Status")])
    rows = [_adf_table_row([_adf_table_cell(_adf_text(ac.ac_id)), _adf_table_cell(_adf_text(ac.title)),
                            _adf_table_cell(_adf_text(ac.actual)), _adf_table_cell(_adf_text(STATUS_CELL[ac.status]))])
            for ac in report.acs]
    nodes.append({"type": "table", "content": [header, *rows]})
    nodes += [_adf_paragraph(_adf_text(ln)) for ln in _mismatch_lines(report)]
    if report.decisions:
        nodes += [_adf_heading("Ticket decisions used")] + [_adf_paragraph(_adf_text(ln)) for ln in _decision_lines(report)]
    if report.covered_elsewhere:
        nodes += [_adf_heading(COVERED_HEADING)] + [_adf_paragraph(_adf_text(f"- {c}")) for c in report.covered_elsewhere]
    for ac in report.acs:
        if ac.status == FAIL:
            nodes.append(_adf_heading(f"{ac.ac_id}: steps to reproduce", level=4))
            nodes += _steps_nodes(ac.preconditions, ac.steps, ac.expected, ac.actual)
        elif ac.evidence:
            nodes.append(_adf_paragraph(_adf_text(f"{ac.ac_id} evidence", bold=True)))
        nodes += _evidence_nodes(report, ac.evidence, media)

    if report.findings:
        nodes.append(_adf_heading("Findings beyond the ACs"))
        for f in report.findings:
            nodes += _finding_nodes(report, f, media)

    if report.probes:
        nodes += _probe_nodes(report)

    if report.videos:
        nodes += _video_nodes(report, media)

    nodes.append(_adf_paragraph(_adf_text(DISCLAIMER)))
    nodes.append(_adf_paragraph(_adf_text(report.footer_line)))
    return nodes


def _mismatch_lines(report: ValidationReport) -> list[str]:
    return [f"{ac.ac_id}, AC mismatch: {ac.ac_mismatch}" for ac in report.mismatched]


COVERED_HEADING = "Not testable on staging (check elsewhere)"


def _decision_lines(report: ValidationReport) -> list[str]:
    return [f"- {d}" for d in report.decisions]


def _table(headers: list[str], rows: list[list[str]]) -> dict:
    header = _adf_table_row([_adf_table_cell(_adf_text(h), header=True) for h in headers])
    body = [_adf_table_row([_adf_table_cell(_adf_text(c)) for c in row]) for row in rows]
    return {"type": "table", "content": [header, *body]}


def _scenario_row(sc: Scenario) -> list[str]:
    return [sc.number, sc.title, sc.data, sc.before, sc.after, STATUS_CELL[sc.status]]


def _ac_row(ac) -> list[str]:
    note = ac.note or (ac.actual if ac.status == BLOCKED else "")
    return [f"{ac.ac_id}. {ac.title}", STATUS_CELL[ac.status] + (f" {note}" if note else "")]


def _build_scenarios_adf(report: ValidationReport, media: dict[str, str | None]) -> list[dict]:
    """The before/after layout (see the module docstring for the order)."""
    nodes = [{"type": "heading", "attrs": {"level": 2}, "content": [_adf_text(report.title_line)]}]
    if report.blocked_reason:
        nodes.append(_adf_paragraph(_adf_text(f"Blocked: {report.blocked_reason}")))
    if report.ac_mismatch_summary:
        nodes.append(_adf_paragraph(_adf_text(report.ac_mismatch_summary, bold=True)))
    if report.summary:
        nodes.append(_adf_paragraph(_adf_text("Result: ", bold=True), _adf_text(report.summary)))
    nodes.append(_adf_paragraph(_adf_text("Ticket: ", bold=True), _adf_text(f"{report.ticket_key}: {report.ticket_title}")))
    nodes.append(_adf_paragraph(
        _adf_text("Stage: ", bold=True), _adf_text(f"{STAGE_LABELS[report.stage]}   |   "),
        _adf_text("App: ", bold=True), _adf_text(f"{APP_LABELS[report.app]}   |   "),
        _adf_text("Tested on: ", bold=True), _adf_text(f"{report.tested_on}   |   "),
        _adf_text("Build: ", bold=True), _adf_text(f"{report.build}   |   "),
        _adf_text("Date: ", bold=True), _adf_text(report.date),
    ))
    if report.mr_url:
        nodes.append(_adf_paragraph(_adf_text("MR: ", bold=True), _adf_text(report.mr_url, link=report.mr_url)))
    if report.what_changed:
        nodes += [_adf_heading("What changed since the last test"), _adf_paragraph(_adf_text(report.what_changed))]

    nodes.append(_adf_heading("Test Scenarios"))
    nodes.append(_table(["#", "Scenario", "Test data", report.before_heading, report.after_heading, "Status"],
                        [_scenario_row(sc) for sc in report.scenarios]))

    nodes.append(_adf_heading("Acceptance criteria"))
    nodes.append(_table(["AC", "Status"], [_ac_row(ac) for ac in report.acs]))
    nodes += [_adf_paragraph(_adf_text(ln)) for ln in _mismatch_lines(report)]
    if report.decisions:
        nodes += [_adf_heading("Ticket decisions used")] + [_adf_paragraph(_adf_text(ln)) for ln in _decision_lines(report)]
    if report.covered_elsewhere:
        nodes += [_adf_heading(COVERED_HEADING)] + [_adf_paragraph(_adf_text(f"- {c}")) for c in report.covered_elsewhere]
    for ac in report.acs:
        if ac.status == FAIL:
            nodes.append(_adf_heading(f"{ac.ac_id}: steps to reproduce", level=4))
            nodes += _steps_nodes(ac.preconditions, ac.steps, ac.expected, ac.actual)
            nodes += _evidence_nodes(report, ac.evidence, media)

    for sc in report.scenarios:
        if sc.status == FAIL:
            nodes += [_adf_heading(f"Why scenario {sc.number} fails"), _adf_paragraph(_adf_text(sc.why)),
                      _adf_heading(f"Scenario {sc.number}: steps to reproduce", level=4)]
            nodes += _steps_nodes(sc.preconditions, sc.steps, sc.expected, sc.after)

    if report.findings:
        nodes.append(_adf_heading(_findings_heading(report)))
        for f in report.findings:
            nodes += _finding_nodes(report, f, media)

    if report.probes:
        nodes += _probe_nodes(report)

    if report.next_step:
        nodes += [_adf_heading("Next"), _adf_paragraph(_adf_text(report.next_step))]

    # One Evidence section: scenario evidence first, then the AC evidence not
    # already shown inside a failed AC's steps block.
    groups = [(f"Scenario {sc.number}: {sc.title}", sc.evidence) for sc in report.scenarios if sc.evidence]
    groups += [(ac.ac_id, ac.evidence) for ac in report.acs if ac.evidence and ac.status != FAIL]
    if groups:
        nodes.append(_adf_heading("Evidence"))
        for label, items in groups:
            nodes.append(_adf_paragraph(_adf_text(label, bold=True)))
            nodes += _evidence_nodes(report, items, media)

    if report.videos:
        nodes += _video_nodes(report, media)

    nodes.append(_adf_paragraph(_adf_text(DISCLAIMER)))
    nodes.append(_adf_paragraph(_adf_text(report.footer_line)))
    return nodes


def _evidence_lines(items: list[Evidence]) -> list[str]:
    lines = []
    for ev in items:
        if ev.kind == "text":
            lines += [f"*{ev.caption}*" if ev.caption else "", "```", ev.text, "```"]
        else:
            lines.append(f"[{'video' if ev.kind == 'video' else 'image'}: {Path(ev.path).name}]"
                         + (f" — {ev.caption}" if ev.caption else ""))
    return lines


def _md_steps(preconditions: str, steps: list[str], expected: str, actual: str) -> list[str]:
    out = [f"**Preconditions:** {preconditions}"] if preconditions else []
    out += [f"{i}. {s}" for i, s in enumerate([s for s in steps if s.strip()], 1)]
    return out + [f"**Expected:** {expected}", f"**Actual:** {actual}"]


def _md_finding(f) -> list[str]:
    out = ["", f"#### {f.severity_label} · {f.title}", f"**Where:** {f.where}", "**Steps to reproduce**"]
    out += [f"{i}. {s}" for i, s in enumerate([s for s in f.steps if s.strip()], 1)]
    return out + [f"**Expected:** {f.expected}", f"**Actual:** {f.actual}",
                  f"**Why it matters:** {f.why}", f"**Suggested fix:** {f.fix}", *_evidence_lines(f.evidence)]


def _findings_heading(report: ValidationReport) -> str:
    """A bug or risk may block the ticket, so it is never filed under "not blocking"."""
    if any(f.severity in BLOCKING_SEVERITIES for f in report.findings):
        return "Findings beyond the ACs"
    return "Also noted (not blocking)"


def _md_cell(text: str) -> str:
    """A pipe or line break inside a cell would shift the draft table's columns."""
    return " ".join(str(text).split()).replace("|", "\\|")


def _md_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    return [f"| {' | '.join(_md_cell(h) for h in headers)} |", "|" + "---|" * len(headers),
            *[f"| {' | '.join(_md_cell(c) for c in r)} |" for r in rows]]


def _render_scenarios_markdown(report: ValidationReport) -> str:
    out = [f"# {report.title_line}", ""]
    if report.blocked_reason:
        out += [f"Blocked: {report.blocked_reason}", ""]
    if report.ac_mismatch_summary:
        out += [f"**{report.ac_mismatch_summary}**", ""]
    if report.summary:
        out += [f"**Result:** {report.summary}", ""]
    out += [f"**Ticket:** {report.ticket_key}: {report.ticket_title}",
            f"**Stage:** {STAGE_LABELS[report.stage]} | **App:** {APP_LABELS[report.app]} | "
            f"**Tested on:** {report.tested_on} | **Build:** {report.build} | **Date:** {report.date}"]
    if report.mr_url:
        out.append(f"**MR:** {report.mr_url}")
    if report.what_changed:
        out += ["", "## What changed since the last test", "", report.what_changed]
    out += ["", "## Test Scenarios", ""]
    out += _md_table(["#", "Scenario", "Test data", report.before_heading, report.after_heading, "Status"],
                     [_scenario_row(sc) for sc in report.scenarios])
    out += ["", "## Acceptance criteria", ""]
    out += _md_table(["AC", "Status"], [_ac_row(ac) for ac in report.acs])
    out += ["", *_mismatch_lines(report)] if report.mismatched else []
    out += ["", "## Ticket decisions used", "", *_decision_lines(report)] if report.decisions else []
    out += ["", f"## {COVERED_HEADING}", "", *[f"- {c}" for c in report.covered_elsewhere]] if report.covered_elsewhere else []
    for ac in report.acs:
        if ac.status == FAIL:
            out += ["", f"#### {ac.ac_id}: steps to reproduce",
                    *_md_steps(ac.preconditions, ac.steps, ac.expected, ac.actual), *_evidence_lines(ac.evidence)]
    for sc in report.scenarios:
        if sc.status == FAIL:
            out += ["", f"## Why scenario {sc.number} fails", "", sc.why, "",
                    f"#### Scenario {sc.number}: steps to reproduce",
                    *_md_steps(sc.preconditions, sc.steps, sc.expected, sc.after)]
    if report.findings:
        out += ["", f"## {_findings_heading(report)}"]
        for f in report.findings:
            out += _md_finding(f)
    if report.probes:
        out += ["", "## Exploratory checks"] + [f"- {STATUS_CELL[p.status]} **{p.title}** — {p.detail}" for p in report.probes]
    if report.next_step:
        out += ["", "## Next", "", report.next_step]
    groups = [(f"Scenario {sc.number}: {sc.title}", sc.evidence) for sc in report.scenarios if sc.evidence]
    groups += [(ac.ac_id, ac.evidence) for ac in report.acs if ac.evidence and ac.status != FAIL]
    if groups:
        out += ["", "## Evidence"]
        for label, items in groups:
            out += ["", f"**{label}**", *_evidence_lines(items)]
    if report.videos:
        out += ["", "## Test video", *_evidence_lines(report.videos)]
    out += ["", DISCLAIMER, "", report.footer_line]
    return "\n".join(out) + "\n"


def render_markdown(report: ValidationReport) -> str:
    """The same content as plain markdown -- the draft shown for review
    before anything is posted."""
    if report.scenarios:
        return _render_scenarios_markdown(report)
    out = [f"# {report.verdict_line}", ""]
    if report.blocked_reason:
        out += [f"Blocked: {report.blocked_reason}", ""]
    if report.ac_mismatch_summary:
        out += [f"**{report.ac_mismatch_summary}**", ""]
    out += [f"**Ticket:** {report.ticket_key}: {report.ticket_title}",
           f"**Stage:** {STAGE_LABELS[report.stage]} | **App:** {APP_LABELS[report.app]} | **Build:** {report.build} | "
           f"**Tested on:** {report.tested_on} | **Date:** {report.date}"]
    if report.mr_url:
        out.append(f"**MR:** {report.mr_url}")
    out += ["", "## Acceptance criteria", "", "| AC | What was checked | Actual result | Status |", "|---|---|---|---|"]
    out += [f"| {ac.ac_id} | {ac.title} | {ac.actual} | {STATUS_CELL[ac.status]} |" for ac in report.acs]
    out += ["", *_mismatch_lines(report)] if report.mismatched else []
    out += ["", "## Ticket decisions used", "", *_decision_lines(report)] if report.decisions else []
    out += ["", f"## {COVERED_HEADING}", "", *[f"- {c}" for c in report.covered_elsewhere]] if report.covered_elsewhere else []

    for ac in report.acs:
        if ac.status == FAIL:
            out += ["", f"#### {ac.ac_id}: steps to reproduce", *_md_steps(ac.preconditions, ac.steps, ac.expected, ac.actual),
                    *_evidence_lines(ac.evidence)]
        elif ac.evidence:
            out += ["", f"**{ac.ac_id} evidence**", *_evidence_lines(ac.evidence)]
    if report.findings:
        out += ["", "## Findings beyond the ACs"]
        for f in report.findings:
            out += _md_finding(f)
    if report.probes:
        out += ["", "## Exploratory checks"] + [f"- {STATUS_CELL[p.status]} **{p.title}** — {p.detail}" for p in report.probes]
    if report.videos:
        out += ["", "## Test video", *_evidence_lines(report.videos)]
    out += ["", DISCLAIMER, "", report.footer_line]
    return "\n".join(out) + "\n"
