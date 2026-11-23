"""QualityHub's own report for one canary run, built from the canary's results.json.

Writes <run folder>/report/index.html with copies of the screenshots (img/) and videos (vid/), so the
folder can be published as it is. Traces are only linked. An optional notes.json (written by Claude)
adds a verdict, per-scenario notes and manual checks; it never changes pass/fail.
"""

import html
import json
import logging
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from ondemand.report_page import CLASSIFICATION, LOGO, SCRIPT, STATUS, STYLE

log = logging.getLogger(__name__)

_PHONE = re.compile(r"\+\d(?:[ .-]?\d){6,13}[ .-]?(\d{4})\b")
_SID = re.compile(r"\b(AC|SM|MM|ME|XE)[0-9a-f]{28}([0-9a-f]{4})\b")


@dataclass
class ReportMeta:
    public_id: str
    subtitle: str
    details: list[str] = field(default_factory=list)
    status_url: str | None = None
    generated_at: str | None = None
    duration_seconds: int | None = None


def mask(text: str) -> str:
    """Phone numbers and Twilio SIDs keep their last 4 characters only."""
    return _SID.sub(r"\1…\2", _PHONE.sub(r"…\1", text))


def _t(text) -> str:
    return html.escape(mask(str(text)))


def load_notes(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        notes = json.loads(path.read_text())
    except ValueError as error:
        log.warning("ignoring invalid %s: %s", path.name, error)
        return None
    if not isinstance(notes, dict):
        log.warning("ignoring %s: expected a JSON object", path.name)
        return None
    return notes


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value) -> list:
    return value if isinstance(value, list) else []


def _text(value) -> str | None:
    return value if isinstance(value, str) and value else None


def _status(result: dict) -> str:
    if result.get("skipped"):
        return "skip"
    return "pass" if result.get("passed") else "fail"


def _copy(run_dir: Path, name: str | None, folder: Path) -> str | None:
    if not name or not (run_dir / name).is_file():
        return None
    target = folder / name
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        shutil.copyfile(run_dir / name, target)
    return (Path(folder.name) / name).as_posix()


def _evidence_path(path: str, run_dir: Path, report_dir: Path) -> str | None:
    """A file already in report/img/ is used as it is; one in the run folder is copied there."""
    name = Path(path).name
    if (report_dir / "img" / name).is_file():
        return f"img/{name}"
    return _copy(run_dir, name, report_dir / "img")


def _trace_url(name: str, files_url: str | None) -> str:
    if not files_url:
        return f"../{quote(name)}"
    return f"https://trace.playwright.dev/?trace={quote(files_url + name, safe='')}"


def _summary_row(status: str, name: str, meta: str, duration: str = "", tag: str = "") -> str:
    label, icon, css = STATUS.get(status, STATUS["not-run"])
    return (f'<summary><span class="row-status-icon {css}">{icon}</span>'
            f'<span class="row-name">{tag}{name}<span class="row-meta">{meta}</span></span>'
            f'<span class="row-duration">{duration}</span><span class="status-badge {css}">{label}</span></summary>')


def _boxes(expected: str | None, actual: str | None, note: dict) -> str:
    expected, actual = _text(expected), _text(actual)
    parts = []
    if expected:
        parts.append(f"<div><h4>Expected</h4><p>{_t(expected)}</p></div>")
    if actual:
        parts.append(f"<div><h4>Actual</h4><p>{_t(actual)}</p></div>")
    classification = _text(note.get("classification"))
    if classification:
        text = CLASSIFICATION.get(classification, classification)
        extra = f" {_t(note['note'])}" if _text(note.get("note")) else ""
        parts.append(f"<div><h4>Classification</h4><p><b>{_t(text)}</b>{extra}</p></div>")
    elif _text(note.get("note")):
        parts.append(f"<div><h4>Note</h4><p>{_t(note['note'])}</p></div>")
    return f'<div class="assertion-block">{"".join(parts)}</div>' if parts else ""


def _evidence(shot: str | None, video: str | None, trace: str | None) -> str:
    cards = []
    if shot:
        cards.append(f'<figure class="artifact-card"><a href="{shot}"><img src="{shot}" alt="Screenshot" '
                     f'loading="lazy"></a><figcaption>Screenshot</figcaption></figure>')
    if video:
        cards.append(f'<figure class="artifact-card"><video src="{video}" controls preload="none"></video>'
                     f'<figcaption>Video</figcaption></figure>')
    if trace:
        cards.append(f'<div class="artifact-card link"><a href="{html.escape(trace)}" target="_blank" '
                     f'rel="noopener">Open trace</a></div>')
    return f'<div class="artifact-cards">{"".join(cards)}</div>' if cards else ""


def _scenario(result: dict, run_dir: Path, report_dir: Path, expected: str | None, note: dict,
              files_url: str | None, opened: bool = False) -> str:
    status = _status(result)
    name = result.get("scenario_name", "")
    meta = " · ".join(filter(None, [result.get("category"), result.get("set_label")]))
    duration = f"{result['duration_ms'] / 1000:.1f}s" if result.get("duration_ms") else ""
    actual = _text(note.get("actual")) or (result.get("error") if status == "fail" else None)
    shot = _copy(run_dir, result.get("screenshot_path"), report_dir / "img")
    video = _copy(run_dir, result.get("video_path"), report_dir / "vid")
    trace = result.get("trace_path")
    trace_link = _trace_url(trace, files_url) if trace and status == "fail" else None
    body = []
    if result.get("category_description"):
        body.append(f'<p class="category-description">About this group: {_t(result["category_description"])}</p>')
    if status == "skip" and _text(result.get("error")):
        body.append(f'<div class="assertion-block"><div><h4>Why skipped</h4><p>{_t(result["error"])}</p></div></div>')
    body.append(_boxes(expected, actual, note))
    if result.get("developer_details"):
        body.append(f"<h4>Bug details</h4><pre>{_t(result['developer_details'])}</pre>")
    body.append(_evidence(shot, video, trace_link))
    return (f'<details class="accordion-row" data-s="{status}"{" open" if status == "fail" or opened else ""}>'
            f'{_summary_row(status, _t(name), _t(meta), duration)}<div class="row-body">{"".join(body)}</div>'
            f"</details>")


def _manual(check: dict, run_dir: Path, report_dir: Path) -> str:
    status = check.get("status") if _text(check.get("status")) in STATUS else "not-run"
    paths = [_evidence_path(p, run_dir, report_dir) for p in _list(check.get("evidence")) if isinstance(p, str)]
    evidence = "".join(
        f'<figure class="artifact-card"><a href="{html.escape(p)}"><img src="{html.escape(p)}" alt="Evidence" '
        f'loading="lazy"></a><figcaption>{html.escape(Path(p).name)}</figcaption></figure>'
        for p in paths if p)
    body = _boxes(check.get("expected"), check.get("actual"), check)
    if evidence:
        body += f'<div class="artifact-cards">{evidence}</div>'
    tag = '<span class="manual-tag">Manual check</span>'
    title = f"{_t(check.get('id', ''))} {_t(check.get('name', ''))}".strip()
    return (f'<details class="accordion-row" data-s="{status}">{_summary_row(status, title, "", "", tag)}'
            f'<div class="row-body">{body}</div></details>')


def _tile(key: str, count: int, label: str, color: str | None = None) -> str:
    style = f' style="color:var(--{color})"' if color else ""
    return (f'<div class="summary-tile"><div class="n"{style} data-tile="{key}">{count}</div>'
            f'<div class="l">{label}</div></div>')


def _when(raw: str | None) -> str:
    try:
        moment = datetime.fromisoformat((raw or "").replace("Z", "+00:00"))
    except ValueError:
        return ""
    return moment.strftime("%-d %b %Y, %-I:%M %p UTC").replace("AM", "am").replace("PM", "pm")


def build_report(run_dir: Path, meta: ReportMeta, expectations: dict[str, str], files_url: str | None) -> Path | None:
    """None when the run has no results.json (older canary runs)."""
    try:
        results = json.loads((run_dir / "results.json").read_text())
    except (FileNotFoundError, ValueError):
        return None
    notes = load_notes(run_dir / "notes.json") or {}
    report_dir = run_dir / "report"
    report_dir.mkdir(exist_ok=True)

    statuses = [_status(r) for r in results]
    counts = {s: statuses.count(s) for s in ("pass", "fail", "skip")}
    manual = [c for c in _list(notes.get("manual_checks")) if isinstance(c, dict)]
    overall = "fail" if counts["fail"] else ("pass" if counts["pass"] else "skip")
    scenario_notes = _dict(notes.get("scenarios"))

    rows = "".join(_scenario(r, run_dir, report_dir, expectations.get(r.get("scenario_name", "")),
                             _dict(scenario_notes.get(r.get("scenario_name", ""))), files_url, opened=i == 0)
                   for i, r in enumerate(results))
    manual_rows = "".join(_manual(c, run_dir, report_dir) for c in manual)

    tiles = [_tile("total", len(results), "Scenarios"), _tile("passed", counts["pass"], "Passed", "good"),
             _tile("failed", counts["fail"], "Failed", "danger"), _tile("skipped", counts["skip"], "Skipped", "skipped")]
    if manual:
        tiles.append(_tile("manual", len(manual), "Manual checks", "info"))

    chips = [("all", f"All {len(results) + len(manual)}")]
    present = statuses + [c.get("status") for c in manual]
    chips += [(key, f"{STATUS[key][0]} {present.count(key)}") for key in STATUS if present.count(key)]
    chip_html = "".join(f'<button class="filter-chip" aria-pressed="{"true" if key == "all" else "false"}" '
                        f'data-f="{key}">{label}</button>' for key, label in chips)

    verdict = notes.get("verdict") if isinstance(notes.get("verdict"), dict) else None
    verdict_html = ""
    if verdict:
        points = "".join(f"<li>{_t(p)}</li>" for p in _list(verdict.get("points")))
        verdict_html = (f'<section class="verdict"><h2>Verdict</h2><p>{_t(verdict.get("summary", ""))}</p>'
                        f'{f"<ul>{points}</ul>" if points else ""}</section>')
    observations = [o for o in _list(notes.get("observations")) if isinstance(o, str)]
    notes_html = ""
    if observations:
        items = "".join(f"<li>{_t(o)}</li>" for o in observations)
        notes_html = f'<section class="notes"><h2>Other observations</h2><ul>{items}</ul></section>'

    label, icon, css = STATUS[overall]
    duration = (f" · {meta.duration_seconds // 60}m {meta.duration_seconds % 60}s"
                if meta.duration_seconds else "")
    detail_lines = "".join(f"<p>{_t(line)}</p>" for line in meta.details)
    status_link = f'<p><a href="{html.escape(meta.status_url)}">Run summary</a></p>' if meta.status_url else ""
    manual_section = f'<h3 class="group-title">Manual checks</h3>{manual_rows}' if manual_rows else ""

    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="claude:viewport-fit-sides" content="cover">
<title>QualityHub {_t(meta.public_id)}</title>
<style>{STYLE}</style>
</head>
<body>
<div class="wrap">
<header class="report-topbar">
  <div class="report-brand">{LOGO}QualityHub test report <span class="run-number">· {_t(meta.public_id)}</span></div>
  <span class="status-badge {css}">{icon} {label}</span>
</header>
<h1>{_t(meta.subtitle or meta.public_id)}</h1>
<p class="subtitle">{_when(meta.generated_at)}{duration}</p>
<div class="score-bar">{"".join(
    f'<span class="{key}" style="width:{100 * counts[key] / max(len(results), 1):.2f}%"></span>'
    for key in ("pass", "fail", "skip") if counts[key])}</div>
<div class="report-meta">{detail_lines}{status_link}</div>
<section class="summary-tiles" aria-label="Summary">{"".join(tiles)}</section>
{verdict_html}
<div class="filters" role="group" aria-label="Filter by status">{chip_html}</div>
<h3 class="group-title">Automated checks</h3>
{rows}
{manual_section}
{notes_html}
<p class="footer">Built by QualityHub.</p>
</div>
<script>{SCRIPT}</script>
</body>
</html>
"""
    index = report_dir / "index.html"
    index.write_text(page)
    return index
