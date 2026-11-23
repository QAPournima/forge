"""Multi-run overview backing store.

html_report.py renders one run in isolation; this module is what makes a
run durable across the NEXT run. runner.py reuses the same tmp-artifacts
paths every invocation (see its module docstring), so without this,
yesterday's screenshots/videos are gone the moment today's suite runs --
there would be nothing to build a "past 15 days" overview from at all.

record_run() copies each result's screenshot/video into a dedicated,
timestamped folder (history_dir/<run_id>/) immediately after the run,
writes that run's own self-contained report.html against the COPIED
paths (so it keeps working even after tmp-artifacts gets overwritten),
zips the whole folder for one-click local download, and appends a
summary to a flat JSON index (history_dir/index.json) -- no database,
consistent with this project's plain-file-only conventions.

prune_old_runs() deletes any run folder older than the retention window
(15 days by default, per user feedback 2026-09-22 -- "save memory") and
removes it from the index. write_overview() renders index.json as a
single landing page, newest run first, each linking to its own report
and its own download.zip.

Callers pass `recorded_at`/`now` explicitly rather than this module
calling datetime.now() itself, so record_run/prune_old_runs stay pure
and deterministically testable. conftest.py's pytest_sessionfinish calls
persist_suite_results() with datetime.now(timezone.utc).isoformat().
"""

import contextlib
import fcntl
import html as html_module
import json
import os
import re
import shutil
import zipfile
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone

from .categorization import group_results_by_category
from .html_report import _COLOR_HEX, _category_description, _developer_details_text, _donut_chart_html
from .html_report import _format_generated_at, _score_color
from .html_report import _slugify, _unique_videos, video_display_name, write_html_report
from .runner import ScenarioResult
from .ui_theme import app_document, sidebar_html, status_style, topbar_right_html

DEFAULT_RETENTION_DAYS = 15

# Raw media (report.html/screenshots/videos/download.zip) is far bigger than
# a run's JSON summary -- this is the accumulation that hit GitLab's artifact
# upload size limit (413) once the Generic Package Registry history-persistence
# mechanism was fixed to actually keep runs across ephemeral CI runners (see
# prune_old_media). The JSON index entry a run leaves behind for trend graphs
# still lives for the full DEFAULT_RETENTION_DAYS above.
#
# Bounded by run COUNT, not calendar days -- confirmed live (2026-09-28): the
# original "1 day" age-based cutoff still let a full calendar day's worth of
# accumulated media reach ~950MB compressed at this project's actual
# ~hourly schedule, over GitLab Pages' own deploy-artifact size cap (a
# tighter, separate limit from the CI job artifact upload's 413 threshold
# this constant was originally sized against). 5 runs' worth of media
# (~40MB/run observed) comfortably clears that cap with room to spare,
# regardless of how often the schedule actually fires.
MEDIA_RETENTION_RUN_COUNT = 5

# Relative to the repo root when a real pytest run wires this up (see
# conftest.py's pytest_sessionfinish) -- same "bare relative constant,
# overridable, gitignored" pattern as runner.py's DEFAULT_ARTIFACTS_DIR.
DEFAULT_HISTORY_DIR = "history"


@dataclass
class RunSummary:
    run_id: str
    recorded_at: str
    total: int
    passed: int
    failed: int
    skipped: int
    score: int
    duration_seconds: int | None = None
    run_number: int | None = None
    categories: dict = field(default_factory=dict)


def _run_id_for(recorded_at: str) -> str:
    try:
        parsed = datetime.fromisoformat(recorded_at)
        # Microseconds included (%f), not just whole seconds -- confirmed
        # real (2026-09-23, matches a Qodo review finding): two suite runs
        # recorded within the same second used to collide on this id and
        # silently overwrite each other's directory. _make_run_dir below is
        # the second, belt-and-suspenders layer for the astronomically
        # unlikely case even microseconds collide (e.g. a clock with lower
        # real resolution than its string representation implies).
        return parsed.strftime("%Y%m%dT%H%M%S%fZ")
    except ValueError:
        return re.sub(r"[^0-9A-Za-z]+", "-", recorded_at).strip("-")


def _make_run_dir(history_dir: str, run_id: str) -> tuple[str, str]:
    """Creates the run's directory exclusively, retrying with a numeric
    suffix if it already exists, instead of silently reusing (and
    overwriting the contents of) an existing directory. Returns
    (possibly-suffixed run_id, its full path)."""
    suffix = 0
    while True:
        candidate_id = run_id if suffix == 0 else f"{run_id}-{suffix}"
        run_dir = os.path.join(history_dir, candidate_id)
        try:
            os.makedirs(run_dir, exist_ok=False)
            return candidate_id, run_dir
        except FileExistsError:
            suffix += 1


def _index_path(history_dir: str) -> str:
    return os.path.join(history_dir, "index.json")


def _read_index(history_dir: str) -> list[dict]:
    path = _index_path(history_dir)
    if not os.path.isfile(path):
        return []
    with open(path) as f:
        return json.load(f)


def _write_index(history_dir: str, entries: list[dict]) -> None:
    """Writes via a temp file + atomic os.replace, not a direct truncating
    write -- confirmed real (2026-09-23, matches a Qodo review finding): a
    process interrupted (or a write failure) mid-write to index.json
    directly could leave truncated/invalid JSON, after which every future
    read/persist/overview-generation call fails at json.load. A temp file
    that fails to write leaves the ORIGINAL index.json untouched."""
    path = _index_path(history_dir)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w") as f:
        json.dump(entries, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, path)


@contextlib.contextmanager
def _locked_index(history_dir: str):
    """Serializes the index's whole read-modify-write critical section
    across processes -- confirmed real (2026-09-23, matches a Qodo review
    finding): two suite processes sharing a history directory (e.g. a
    scheduled run overlapping a manual local one) could both read the same
    index snapshot and have the last writer silently drop the other's
    entry. POSIX-only (fcntl.flock) -- this project's dev/CI targets are
    macOS/Linux, same assumption runner.py's ffmpeg subprocess call already
    makes."""
    os.makedirs(history_dir, exist_ok=True)
    lock_path = os.path.join(history_dir, ".index.lock")
    with open(lock_path, "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


def record_run(results: list[ScenarioResult], history_dir: str, recorded_at: str) -> RunSummary:
    with _locked_index(history_dir):
        run_id, run_dir = _make_run_dir(history_dir, _run_id_for(recorded_at))

        # Copy artifacts into the run's OWN folder before writing the report,
        # then rewrite each result to point at the copy -- the report must
        # still render correctly after tmp-artifacts gets reused by the next
        # run (see module docstring).
        video_name_by_original_path = {
            path: video_display_name(set_label, path) for path, set_label in _unique_videos(results)
        }
        rewritten_results = []
        for r in results:
            set_prefix = _slugify(r.set_label)

            screenshot_path = r.screenshot_path
            if screenshot_path and os.path.isfile(screenshot_path):
                # Prefixed with the set label -- some screenshot names (e.g.
                # runner.py's fixed "onboarding-failure.png") aren't unique
                # across scenario SETS, only within one, so flattening every
                # set's artifacts into this one shared run_dir by basename
                # alone let one set's screenshot silently overwrite another's
                # (confirmed real via Qodo review, 2026-09-28).
                dest = os.path.join(run_dir, f"{set_prefix}-{os.path.basename(screenshot_path)}")
                shutil.copyfile(screenshot_path, dest)
                screenshot_path = dest

            video_path = r.video_path
            if video_path and video_path in video_name_by_original_path and os.path.isfile(video_path):
                dest = os.path.join(run_dir, video_name_by_original_path[video_path])
                if not os.path.isfile(dest):  # multiple results share one video -- copy once
                    shutil.copyfile(video_path, dest)
                video_path = dest

            trace_path = r.trace_path
            if trace_path and os.path.isfile(trace_path):
                dest = os.path.join(run_dir, f"{set_prefix}-{os.path.basename(trace_path)}")
                shutil.copyfile(trace_path, dest)
                trace_path = dest

            rewritten_results.append(
                replace(r, screenshot_path=screenshot_path, video_path=video_path, trace_path=trace_path)
            )

        index = _read_index(history_dir)
        run_number = len(index) + 1
        durations = [r.duration_ms for r in results if r.duration_ms is not None]
        duration_seconds = round(sum(durations) / 1000) if durations else None

        write_html_report(
            rewritten_results,
            os.path.join(run_dir, "report.html"),
            generated_at=recorded_at,
            overview_link="../overview.html",
            run_number=run_number,
            run_duration_seconds=duration_seconds,
            download_link="download.zip",
        )
        _write_results_json(rewritten_results, run_dir)

        total = len(results)
        passed = sum(1 for r in results if r.passed and not r.skipped)
        failed = sum(1 for r in results if not r.passed and not r.skipped)
        skipped = sum(1 for r in results if r.skipped)
        score = round(100 * passed / total) if total else 100
        summary = RunSummary(
            run_id=run_id,
            recorded_at=recorded_at,
            total=total,
            passed=passed,
            failed=failed,
            skipped=skipped,
            score=score,
            duration_seconds=duration_seconds,
            run_number=run_number,
            categories=_category_stats(results),
        )

        _zip_run_dir(run_dir)

        index.append(asdict(summary))
        _write_index(history_dir, index)

        return summary


def _write_results_json(results: list[ScenarioResult], run_dir: str) -> None:
    """Per-scenario data for other report builders (QualityHub); file paths are relative to run_dir."""
    category_by_id = {id(r): cat for cat, rs in group_results_by_category(results).items() for r in rs}
    entries = []
    for r in results:
        entry = asdict(r)
        for key in ("screenshot_path", "video_path", "trace_path"):
            path = entry[key]
            entry[key] = os.path.basename(path) if path and os.path.dirname(path) == run_dir else None
        category = category_by_id.get(id(r), "")
        entry["category"] = category
        entry["category_description"] = _category_description(category)
        entry["developer_details"] = None if r.passed or r.skipped else _developer_details_text(r)
        entries.append(entry)
    with open(os.path.join(run_dir, "results.json"), "w") as f:
        json.dump(entries, f, indent=1)


def _category_stats(results: list[ScenarioResult]) -> dict:
    stats = {}
    for cat, cat_results in group_results_by_category(results).items():
        short = cat.replace("Frontend_Test - ", "").replace("Frontend_Test", "sms/mms")
        stats[short] = {
            "total": len(cat_results),
            "passed": sum(1 for r in cat_results if r.passed and not r.skipped),
            "failed": sum(1 for r in cat_results if not r.passed and not r.skipped),
            "skipped": sum(1 for r in cat_results if r.skipped),
        }
    return stats


def _zip_run_dir(run_dir: str) -> str:
    zip_path = os.path.join(run_dir, "download.zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for entry in sorted(os.listdir(run_dir)):
            full_path = os.path.join(run_dir, entry)
            if os.path.isfile(full_path) and entry != "download.zip":
                zf.write(full_path, arcname=entry)
    return zip_path


def list_runs(history_dir: str) -> list[RunSummary]:
    entries = _read_index(history_dir)
    known = {f.name for f in RunSummary.__dataclass_fields__.values()}
    runs = [RunSummary(**{k: v for k, v in e.items() if k in known}) for e in entries]
    return sorted(runs, key=lambda r: r.recorded_at, reverse=True)


@dataclass
class DaySummary:
    day: str  # "YYYY-MM-DD"
    run_ids: list[str]
    total_runs: int
    total: int
    passed: int
    failed: int
    skipped: int
    avg_score: int
    avg_duration_seconds: int | None = None


def _day_for(recorded_at: str) -> str:
    return recorded_at[:10]


def list_days(history_dir: str) -> list[DaySummary]:
    """Groups list_runs() by calendar day -- a schedule running multiple
    times a day (e.g. hourly) produces multiple runs sharing one day, per
    user feedback (2026-09-22): the overview's unit of display is a full
    day's worth of runs, not each individual invocation."""
    by_day: dict[str, list[RunSummary]] = {}
    for run in list_runs(history_dir):
        by_day.setdefault(_day_for(run.recorded_at), []).append(run)

    days = []
    for day, day_runs in by_day.items():
        durations = [r.duration_seconds for r in day_runs if r.duration_seconds is not None]
        days.append(
            DaySummary(
                day=day,
                run_ids=[r.run_id for r in day_runs],
                total_runs=len(day_runs),
                total=sum(r.total for r in day_runs),
                passed=sum(r.passed for r in day_runs),
                failed=sum(r.failed for r in day_runs),
                skipped=sum(r.skipped for r in day_runs),
                avg_score=round(sum(r.score for r in day_runs) / len(day_runs)),
                avg_duration_seconds=round(sum(durations) / len(durations)) if durations else None,
            )
        )
    return sorted(days, key=lambda d: d.day, reverse=True)


def prune_old_runs(history_dir: str, now: str, retention_days: int = DEFAULT_RETENTION_DAYS) -> list[str]:
    cutoff = datetime.fromisoformat(now) - timedelta(days=retention_days)
    with _locked_index(history_dir):  # same read-modify-write hazard as record_run -- see _locked_index's docstring
        entries = _read_index(history_dir)
        kept, removed = [], []
        for entry in entries:
            recorded_at = datetime.fromisoformat(entry["recorded_at"])
            if recorded_at < cutoff:
                removed.append(entry["run_id"])
                run_dir = os.path.join(history_dir, entry["run_id"])
                if os.path.isdir(run_dir):
                    shutil.rmtree(run_dir)
            else:
                kept.append(entry)
        _write_index(history_dir, kept)
        return removed


def prune_old_media(history_dir: str, keep_latest: int = MEDIA_RETENTION_RUN_COUNT) -> list[str]:
    """Deletes every run's on-disk folder (report.html/screenshots/videos/
    download.zip) EXCEPT the keep_latest most recently recorded run(s),
    WITHOUT touching any index.json entry -- unlike prune_old_runs, whose
    longer, calendar-day-based cutoff prunes the trend-graph data too.
    Read-only against the index (like list_runs/list_days), so no lock:
    nothing here writes index.json."""
    entries = sorted(
        _read_index(history_dir),
        key=lambda e: datetime.fromisoformat(e["recorded_at"]),
        reverse=True,
    )
    keep_ids = {e["run_id"] for e in entries[:keep_latest]}
    pruned = []
    for entry in entries:
        if entry["run_id"] in keep_ids:
            continue
        run_dir = os.path.join(history_dir, entry["run_id"])
        if os.path.isdir(run_dir):
            shutil.rmtree(run_dir)
            pruned.append(entry["run_id"])
    return pruned


def _run_media_available(history_dir: str, run_id: str) -> bool:
    """True as long as the run's own folder is still on disk -- checking the
    filesystem directly (instead of recomputing MEDIA_RETENTION_RUN_COUNT's
    rank at render time) means rendering never has to duplicate
    prune_old_media's own logic for which runs it kept."""
    return os.path.isfile(os.path.join(history_dir, run_id, "report.html"))


_TREND_BAR_AREA_HEIGHT = 110
_TREND_TOP_MARGIN = 22
_TREND_BOTTOM_MARGIN = 28
_TREND_LEFT_PAD = 28
_TREND_CHART_HEIGHT = _TREND_TOP_MARGIN + _TREND_BAR_AREA_HEIGHT + _TREND_BOTTOM_MARGIN
_TREND_BAR_WIDTH = 22
_TREND_BAR_GAP = 16


def _score_trend_svg(days: list[DaySummary]) -> str:
    """Stacked pass/fail/skip bars + success-rate line, one column per DAY
    (oldest left, newest right). Score % and date stay visible on the
    chart (not hover-only). Each day is wrapped in data-day-bar so tests
    can assert day-grain (not per-run) without depending on rect count.
    """
    oldest_first = list(reversed(days))
    max_total = max((day.total for day in oldest_first), default=1) or 1
    bars = []
    line_points = []
    for i, day in enumerate(oldest_first):
        x = _TREND_LEFT_PAD + i * (_TREND_BAR_WIDTH + _TREND_BAR_GAP)
        center_x = x + _TREND_BAR_WIDTH / 2
        stack_h = max(6, round(day.total / max_total * (_TREND_BAR_AREA_HEIGHT - 4)))
        y_cursor = _TREND_TOP_MARGIN + _TREND_BAR_AREA_HEIGHT
        fragments = []
        for count, color_key in (
            (day.passed, "good"),
            (day.failed, "danger"),
            (day.skipped, "skipped"),
        ):
            if not count:
                continue
            h = max(2, round(count / day.total * stack_h)) if day.total else 0
            y_cursor -= h
            fragments.append(
                f'<rect x="{x}" y="{y_cursor}" width="{_TREND_BAR_WIDTH}" height="{h}" '
                f'fill="{_COLOR_HEX[color_key]}"></rect>'
            )
        rate_y = _TREND_TOP_MARGIN + _TREND_BAR_AREA_HEIGHT - round(day.avg_score / 100 * _TREND_BAR_AREA_HEIGHT)
        line_points.append((center_x, rate_y))
        try:
            weekday = datetime.fromisoformat(day.day).strftime("%a")
        except ValueError:
            weekday = ""
        date_label = day.day[5:]
        tooltip = f"{html_module.escape(day.day)} -- {day.avg_score}% ({day.total_runs} run(s))"
        bars.append(
            f'<g data-day-bar="{day.day}"><title>{tooltip}</title>'
            f'<text x="{center_x}" y="{_TREND_TOP_MARGIN - 6}" text-anchor="middle" '
            f'class="trend-score-label" fill="{_COLOR_HEX[_score_color(day.avg_score)]}">{day.avg_score}%</text>'
            f"{''.join(fragments)}"
            f'<text x="{center_x}" y="{_TREND_TOP_MARGIN + _TREND_BAR_AREA_HEIGHT + 12}" text-anchor="middle" '
            f'class="trend-date-label">{html_module.escape(date_label)}</text>'
            f'<text x="{center_x}" y="{_TREND_TOP_MARGIN + _TREND_BAR_AREA_HEIGHT + 24}" text-anchor="middle" '
            f'class="trend-date-label">{html_module.escape(weekday)}</text></g>'
        )
    poly = " ".join(f"{x},{y}" for x, y in line_points)
    dots = "".join(
        f'<circle cx="{x}" cy="{y}" r="3" fill="#60a5fa"></circle>' for x, y in line_points
    )
    line = f'<polyline fill="none" stroke="#60a5fa" stroke-width="2" points="{poly}"></polyline>{dots}' if line_points else ""
    width = max(
        _TREND_BAR_WIDTH + _TREND_LEFT_PAD,
        _TREND_LEFT_PAD + len(oldest_first) * (_TREND_BAR_WIDTH + _TREND_BAR_GAP),
    )
    legend = (
        '<div class="chart-legend">'
        f'<span><span class="legend-dot" style="background:{_COLOR_HEX["good"]}"></span> Passed</span>'
        f'<span><span class="legend-dot" style="background:{_COLOR_HEX["danger"]}"></span> Failed</span>'
        f'<span><span class="legend-dot" style="background:{_COLOR_HEX["skipped"]}"></span> Skipped</span>'
        '<span><span class="legend-dot" style="background:#60a5fa"></span> Success Rate</span>'
        "</div>"
    )
    return (
        f'<div class="trend-card"><span class="trend-label">15-Day STABILITY HISTORY</span>'
        f'<span class="muted" style="font-size:12px">Daily average results (all runs)</span>'
        f'<svg class="score-trend" width="{width}" height="{_TREND_CHART_HEIGHT}" '
        f'viewBox="0 0 {width} {_TREND_CHART_HEIGHT}">{"".join(bars)}{line}</svg>{legend}</div>'
    )


def write_overview(history_dir: str, output_path: str | None = None, now: str | None = None) -> str:
    """Master-detail, day-grain landing page (per user reference,
    2026-09-22: a real test-management tool's run list + detail view) --
    left column lists each day within the retention window (sortable
    newest/oldest first), right column shows that day's own runs (score,
    pass/fail/skip, view + download links), same interaction pattern as
    generate_html_report's scenario list/detail."""
    output_path = output_path or os.path.join(history_dir, "overview.html")
    runs = list_runs(history_dir)
    days = list_days(history_dir)

    last_updated = _format_generated_at(runs[0].recorded_at) if runs else ""
    topbar = f"""<div class="topbar">
  <div>
    <h1 class="topbar-title">Frontend-Messaging-Canary</h1>
    <p class="topbar-sub">Last {DEFAULT_RETENTION_DAYS} days, newest first. Older days are pruned automatically. Only the {MEDIA_RETENTION_RUN_COUNT} most recent runs keep their screenshots/videos/report for download — older runs show stats only.</p>
  </div>
  {topbar_right_html(last_updated or "—")}
</div>"""

    if not runs:
        body_main = topbar + '<div class="view active" id="view-overview"><p class="empty-state">No runs yet -- run the suite once to see it here.</p></div>'
    else:
        total_passed = sum(r.passed for r in runs)
        total_failed = sum(r.failed for r in runs)
        total_skipped = sum(r.skipped for r in runs)
        total_all = sum(r.total for r in runs)
        avg_score = round(sum(r.score for r in runs) / len(runs))
        success_rate = round(100 * total_passed / total_all) if total_all else 100
        durations = [r.duration_seconds for r in runs if r.duration_seconds is not None]
        avg_duration = round(sum(durations) / len(durations)) if durations else None
        prev = _previous_period_totals(days)

        stat_tiles = _kpi_tiles_html(
            total_passed=total_passed,
            total_failed=total_failed,
            total_skipped=total_skipped,
            total_all=total_all,
            success_rate=success_rate,
            avg_score=avg_score,
            avg_duration=avg_duration,
            run_count=len(runs),
            previous=prev,
        )

        donut_html = _donut_chart_html(
            total_passed,
            total_failed,
            total_skipped,
            total_all,
            avg_score,
            center_value=len(runs),
            center_label="Total runs",
            heading=f"Run Summary (Last {DEFAULT_RETENTION_DAYS} days)",
        )
        suite_html, most_failed_html, insights_html = _suite_and_insight_cards(
            runs, avg_score, success_rate=success_rate, avg_duration=avg_duration, previous=prev
        )
        as_of = now or datetime.now(timezone.utc).isoformat()
        today_runs = [r for r in runs if _day_for(r.recorded_at) == _day_for(as_of)]
        overview_runs_table = _daily_runs_table_html(
            today_runs,
            table_id="runs-table-overview",
            empty_message="No runs recorded today.",
            history_dir=history_dir,
        )
        daily_runs_table = _days_table_html(days)
        write_day_pages(history_dir, runs, days)

        overview_view = (
            stat_tiles
            + f'<div class="chart-row">{_score_trend_svg(days)}{insights_html}</div>'
            + f'<div class="chart-row-3">{suite_html}{donut_html}{most_failed_html}</div>'
            + f'<div class="card" id="todays-run"><h2>Today\'s run</h2>{overview_runs_table}</div>'
        )
        daily_runs_view = (
            f'<div class="card"><h2>Test Run</h2>'
            f'<p class="muted">Last {DEFAULT_RETENTION_DAYS} days, newest first. View opens that day\'s Test Run History.</p>'
            f"{daily_runs_table}</div>"
        )
        body_main = (
            topbar
            + f'<div class="view active" id="view-overview">{overview_view}</div>'
            + f'<div class="view" id="view-test-runs">{daily_runs_view}</div>'
            + f'<div class="view" id="view-test-suites"><div class="card"><h2>Test Suites</h2>{suite_html}</div></div>'
        )

    extra_js = ""
    content = app_document(
        title="Frontend-Messaging-Canary",
        body_main=body_main,
        sidebar=sidebar_html("overview", "overview.html"),
        extra_js=extra_js,
    )

    with open(output_path, "w") as f:
        f.write(content)
    return output_path


def should_persist_suite(results: list[ScenarioResult]) -> bool:
    """A unit-test session that only collected skipped *_live.py tests must
    not write a history folder into the repo."""
    return any(not r.skipped for r in results)


def persist_suite_results(
    results: list[ScenarioResult],
    history_dir: str | None = None,
    now: str | None = None,
) -> str | None:
    """record_run + prune + write_overview for one finished pytest session."""
    if not should_persist_suite(results):
        return None
    history_dir = history_dir or DEFAULT_HISTORY_DIR
    recorded_at = now or datetime.now(timezone.utc).isoformat()
    record_run(results, history_dir=history_dir, recorded_at=recorded_at)
    prune_old_media(history_dir)
    prune_old_runs(history_dir, now=recorded_at)
    return write_overview(history_dir, now=recorded_at)


def _previous_period_totals(days: list[DaySummary]) -> dict | None:
    """Older half of the retention window vs the newer half -- we only keep
    15 days, so a true previous-15-day window is not available."""
    oldest_first = list(reversed(days))
    if len(oldest_first) < 2:
        return None
    mid = max(1, len(oldest_first) // 2)
    previous, current = oldest_first[:mid], oldest_first[mid:]
    def _sum(part: list[DaySummary]) -> dict:
        total = sum(d.total for d in part) or 1
        passed = sum(d.passed for d in part)
        durations = [d.avg_duration_seconds for d in part if d.avg_duration_seconds is not None]
        return {
            "passed": passed,
            "failed": sum(d.failed for d in part),
            "skipped": sum(d.skipped for d in part),
            "total": sum(d.total for d in part),
            "success": round(100 * passed / total),
            "avg_duration": round(sum(durations) / len(durations)) if durations else None,
        }
    return {"previous": _sum(previous), "current": _sum(current)}


def _delta_html(current: float, previous: float | None, invert: bool = False, unit: str = "%") -> str:
    if previous is None:
        return f'<span class="stat-delta flat">→ 0.0{unit} vs previous 15 days</span>'
    diff = round(current - previous, 1)
    if diff == 0:
        return f'<span class="stat-delta flat">→ 0.0{unit} vs previous 15 days</span>'
    improved = diff >= 0
    if invert:
        improved = diff <= 0
    cls = "up" if improved else "down"
    arrow = "↑" if diff >= 0 else "↓"
    return f'<span class="stat-delta {cls}">{arrow} {abs(diff):.1f}{unit} vs previous 15 days</span>'


def _kpi_tiles_html(
    *,
    total_passed: int,
    total_failed: int,
    total_skipped: int,
    total_all: int,
    success_rate: int,
    avg_score: int,
    avg_duration: int | None,
    run_count: int,
    previous: dict | None,
) -> str:
    from .html_report import _format_run_duration

    prev = previous["previous"] if previous else None
    passed_pct = round(100 * total_passed / total_all) if total_all else 0
    failed_pct = round(100 * total_failed / total_all) if total_all else 0
    skipped_pct = round(100 * total_skipped / total_all) if total_all else 0
    duration_text = _format_run_duration(avg_duration) or "—"
    prev_failed_pct = round(100 * prev["failed"] / prev["total"], 1) if prev and prev["total"] else None
    prev_skipped_pct = round(100 * prev["skipped"] / prev["total"], 1) if prev and prev["total"] else None
    prev_success = prev["success"] if prev else None
    # Avg score / Total runs stay in the page (insights + donut) so existing tests still find them.
    return f"""<div class="stats-grid">
  <div class="stat-tile">
    <div class="stat-head"><span class="stat-badge stat-badge-good">&check;</span><span class="stat-label stat-label-good">Total passed</span></div>
    <div class="stat-value-row"><span class="stat-value stat-value-good">{total_passed}</span><span class="tile-pct">({passed_pct}%)</span></div>
    {_delta_html(passed_pct, prev_success)}
  </div>
  <div class="stat-tile">
    <div class="stat-head"><span class="stat-badge stat-badge-danger">&#10005;</span><span class="stat-label stat-label-danger">Total failed</span></div>
    <div class="stat-value-row"><span class="stat-value stat-value-danger">{total_failed}</span><span class="tile-pct">({failed_pct}%)</span></div>
    {_delta_html(failed_pct, prev_failed_pct, invert=True)}
  </div>
  <div class="stat-tile">
    <div class="stat-head"><span class="stat-badge stat-badge-skipped">&#10074;&#10074;</span><span class="stat-label stat-label-skipped">Total skipped</span></div>
    <div class="stat-value-row"><span class="stat-value stat-value-skipped">{total_skipped}</span><span class="tile-pct">({skipped_pct}%)</span></div>
    {_delta_html(skipped_pct, prev_skipped_pct)}
  </div>
  <div class="stat-tile">
    <div class="stat-head"><span class="stat-badge stat-badge-rate">◎</span><span class="stat-label">Overall Success Rate</span></div>
    <div class="stat-value-row"><span class="stat-value">{success_rate}%</span></div>
    {_delta_html(success_rate, prev_success)}
  </div>
  <div class="stat-tile">
    <div class="stat-head"><span class="stat-badge stat-badge-duration">&#9711;</span><span class="stat-label">Average Duration</span></div>
    <div class="stat-value-row"><span class="stat-value">{html_module.escape(duration_text)}</span></div>
    {_delta_html(avg_duration or 0, prev.get("avg_duration") if prev else None, invert=True, unit="s")}
  </div>
</div>"""


def _format_day_label(day: str) -> str:
    try:
        return datetime.strptime(day, "%Y-%m-%d").strftime("%d %b %Y")
    except ValueError:
        return day


def _daily_runs_table_html(
    runs: list[RunSummary],
    table_id: str = "runs-table",
    empty_message: str | None = None,
    href_prefix: str = "",
    history_dir: str | None = None,
) -> str:
    """Newest-first table. View is the entry point into that run's report.
    When history_dir is given, a run whose media has already been pruned
    (see prune_old_media) shows a muted note instead of View/Download."""
    from .html_report import _format_run_duration

    rows = []
    for i, run in enumerate(runs):  # list_runs is already newest first
        color = _score_color(run.score)
        status_label = "Latest" if i == 0 else ("Failed" if run.failed else "Passed")
        status_key = "warning" if i == 0 else ("danger" if run.failed else "good")
        number = f"#{run.run_number:05d}" if run.run_number is not None else run.run_id
        duration = _format_run_duration(run.duration_seconds) or "—"
        if history_dir is not None and not _run_media_available(history_dir, run.run_id):
            actions_cell = '<span class="muted">Media expired (1-day retention)</span>'
        else:
            report_href = f"{href_prefix}{run.run_id}/report.html"
            download_href = f"{href_prefix}{run.run_id}/download.zip"
            actions_cell = (
                f'<a class="view-btn" href="{html_module.escape(report_href)}">View</a> '
                f'<a class="download-link" href="{html_module.escape(download_href)}">Download</a>'
            )
        rows.append(
            f'<tr data-added="{html_module.escape(run.recorded_at)}">'
            f'<td><span class="status-dot" style="background:{_COLOR_HEX[color]}"></span>'
            f'<span class="run-id-cell"><strong>{html_module.escape(_format_generated_at(run.recorded_at))}</strong>'
            f'<span class="muted">{html_module.escape(number)}</span></span></td>'
            f"<td>{run.total}</td><td>{run.passed}</td><td>{run.failed}</td><td>{run.skipped}</td>"
            f'<td style="color:{_COLOR_HEX[color]};font-weight:700">{run.score}%</td>'
            f"<td>{html_module.escape(duration)}</td>"
            f'<td><span class="status-pill" style="{status_style(status_key)}">{status_label}</span></td>'
            f"<td>{actions_cell}</td>"
            "</tr>"
        )
    if not rows and empty_message:
        rows.append(f'<tr><td colspan="9" class="muted">{html_module.escape(empty_message)}</td></tr>')
    return (
        f'<div class="runs-table-wrap"><table class="runs-table" id="{html_module.escape(table_id)}">'
        "<thead><tr><th>Date / ID</th><th>Total</th><th>Passed</th><th>Failed</th>"
        "<th>Skipped</th><th>Success</th><th>Duration</th><th>Status</th><th>Actions</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
        f'<div class="pager" data-table="{html_module.escape(table_id)}" data-page-size="10">'
        '<button type="button" class="pager-btn" data-dir="-1">Previous</button>'
        '<span class="pager-numbers"></span>'
        '<button type="button" class="pager-btn" data-dir="1">Next</button>'
        '<span class="pager-meta">Page 1 of 1</span>'
        "</div></div>"
    )


def _days_table_html(days: list[DaySummary], table_id: str = "days-table-daily") -> str:
    """One row per calendar day. View opens that day's run-history page."""
    rows = []
    for i, day in enumerate(days):
        color = _score_color(day.avg_score)
        status_label = "Latest" if i == 0 else ("Failed" if day.failed else "Passed")
        status_key = "warning" if i == 0 else ("danger" if day.failed else "good")
        label = _format_day_label(day.day)
        rows.append(
            "<tr>"
            f'<td><span class="status-dot" style="background:{_COLOR_HEX[color]}"></span>'
            f'<span class="run-id-cell"><strong>{html_module.escape(label)}</strong>'
            f'<span class="muted">{html_module.escape(day.day)}</span></span></td>'
            f"<td>{day.total_runs}</td><td>{day.total}</td><td>{day.passed}</td>"
            f"<td>{day.failed}</td><td>{day.skipped}</td>"
            f'<td style="color:{_COLOR_HEX[color]};font-weight:700">{day.avg_score}%</td>'
            f'<td><span class="status-pill" style="{status_style(status_key)}">{status_label}</span></td>'
            f'<td><a class="view-btn" href="days/{html_module.escape(day.day)}.html">View</a></td>'
            "</tr>"
        )
    return (
        f'<div class="runs-table-wrap"><table class="runs-table" id="{html_module.escape(table_id)}">'
        "<thead><tr><th>Date</th><th>Runs</th><th>Total</th><th>Passed</th><th>Failed</th>"
        "<th>Skipped</th><th>Success</th><th>Status</th><th>Actions</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
        f'<div class="pager" data-table="{html_module.escape(table_id)}" data-page-size="10">'
        '<button type="button" class="pager-btn" data-dir="-1">Previous</button>'
        '<span class="pager-numbers"></span>'
        '<button type="button" class="pager-btn" data-dir="1">Next</button>'
        '<span class="pager-meta">Page 1 of 1</span>'
        "</div></div>"
    )


def write_day_pages(history_dir: str, runs: list[RunSummary], days: list[DaySummary]) -> list[str]:
    """One static page per day listing every run recorded that day."""
    days_dir = os.path.join(history_dir, "days")
    os.makedirs(days_dir, exist_ok=True)
    runs_by_day: dict[str, list[RunSummary]] = {}
    for run in runs:
        runs_by_day.setdefault(_day_for(run.recorded_at), []).append(run)

    wanted = {f"{day.day}.html" for day in days}
    for name in os.listdir(days_dir):
        if name.endswith(".html") and name not in wanted:
            os.remove(os.path.join(days_dir, name))

    paths = []
    for day in days:
        day_runs = runs_by_day.get(day.day, [])
        label = _format_day_label(day.day)
        table = _daily_runs_table_html(
            day_runs,
            table_id=f"runs-table-{day.day}",
            href_prefix="../",
            history_dir=history_dir,
        )
        topbar = f"""<div class="topbar">
  <div>
    <h1 class="topbar-title">{html_module.escape(label)} &mdash; Test Run History</h1>
    <p class="topbar-sub">{day.total_runs} run(s) on this day. View opens that run's report. Only the {MEDIA_RETENTION_RUN_COUNT} most recent runs (across all days) keep their media -- older runs are stats only.</p>
  </div>
  {topbar_right_html(_format_generated_at(day_runs[0].recorded_at) if day_runs else "—")}
</div>"""
        body_main = (
            topbar
            + f'<p class="muted"><a class="back-to-overview" href="../overview.html#test-runs">'
            f"&larr; Back to Test Run</a></p>"
            + '<div class="sort-control">Sort by added: '
            + '<button id="sort-desc-btn" type="button" class="sort-btn active" onclick="sortRuns(\'desc\')">Newest first</button>'
            + '<button id="sort-asc-btn" type="button" class="sort-btn" onclick="sortRuns(\'asc\')">Oldest first</button>'
            + "</div>"
            + f'<div class="card">{table}</div>'
        )
        path = os.path.join(days_dir, f"{day.day}.html")
        content = app_document(
            title=f"{html_module.escape(label)} — Test Run History",
            body_main=body_main,
            sidebar=sidebar_html("test-runs", "../overview.html"),
        )
        with open(path, "w") as f:
            f.write(content)
        paths.append(path)
    return paths


def _suite_and_insight_cards(
    runs: list[RunSummary],
    avg_score: int,
    success_rate: int | None = None,
    avg_duration: int | None = None,
    previous: dict | None = None,
) -> tuple[str, str, str]:
    aggregated: dict[str, dict[str, int]] = {}
    for run in runs:
        for name, stats in (run.categories or {}).items():
            bucket = aggregated.setdefault(name, {"total": 0, "passed": 0, "failed": 0, "skipped": 0})
            for key in bucket:
                bucket[key] += int(stats.get(key, 0))

    if not aggregated:
        suite_html = '<div class="card"><h2>Test Suite Performance</h2><p class="muted">Suite breakdown is recorded from the next run onward.</p></div>'
        most_failed_html = '<div class="card"><h2>Most Failed Test Suite</h2><p class="muted">No suite failures recorded yet.</p></div>'
    else:
        suite_rows = []
        ranked = sorted(aggregated.items(), key=lambda kv: kv[1]["failed"], reverse=True)
        max_failed = max((s["failed"] for _, s in ranked), default=1) or 1
        for name, stats in ranked:
            rate = round(100 * stats["passed"] / stats["total"]) if stats["total"] else 100
            color = _score_color(rate)
            suite_rows.append(
                f'<tr><td><span class="status-dot" style="background:{_COLOR_HEX[color]}"></span> {html_module.escape(name)}</td>'
                f'<td style="color:{_COLOR_HEX[color]};font-weight:700">{rate}%</td>'
                f'<td>{stats["failed"]}</td><td>{stats["total"]}</td></tr>'
            )
        suite_html = (
            '<div class="card"><h2>Test Suite Performance</h2>'
            '<table class="suite-table"><thead><tr><th>Test Suite</th><th>Pass %</th><th>Failed</th><th>Total</th></tr></thead>'
            f"<tbody>{''.join(suite_rows)}</tbody></table></div>"
        )
        fail_rows = []
        total_failures = sum(s["failed"] for _, s in ranked)
        for name, stats in ranked[:5]:
            if not stats["failed"]:
                continue
            width = round(100 * stats["failed"] / max_failed)
            share = round(100 * stats["failed"] / total_failures, 1) if total_failures else 0
            fail_rows.append(
                f"<div><div style='display:flex;justify-content:space-between;font-size:12.5px;margin-bottom:4px'>"
                f"<span>{html_module.escape(name)}</span><span class='muted'>{stats['failed']} &middot; {share}%</span></div>"
                f'<div class="fail-bar"><span style="width:{width}%"></span></div></div>'
            )
        most_failed_html = (
            '<div class="card"><h2>Most Failed Test Suites</h2>'
            + ("".join(fail_rows) or "<p class='muted'>No failures in the window.</p>")
            + "<p class='muted' style='margin-top:10px;font-size:11.5px'>Showing top 5 by failure count</p></div>"
        )

    most_failed_name = None
    most_failed_count = 0
    for name, stats in aggregated.items():
        if stats["failed"] > most_failed_count:
            most_failed_name, most_failed_count = name, stats["failed"]
    from .html_report import _format_run_duration

    failed_runs = sum(1 for r in runs if r.failed)
    rate = success_rate if success_rate is not None else avg_score
    prev_success = previous["previous"]["success"] if previous else None
    rate_delta = ""
    if prev_success is not None:
        diff = rate - prev_success
        word = "improved" if diff >= 0 else "declined"
        rate_delta = f" ({word} vs {prev_success}% previous period)"
    duration_text = _format_run_duration(avg_duration) if avg_duration is not None else None
    insights = [
        f"<li>Success rate {rate}%{rate_delta}. Avg score {avg_score}% over {len(runs)} run(s).</li>",
        (
            f"<li>Most failed test suite: {html_module.escape(most_failed_name)} ({most_failed_count} failures).</li>"
            if most_failed_name
            else "<li>No suite-level failures recorded yet.</li>"
        ),
        (
            f"<li>Average test duration: {html_module.escape(duration_text)}.</li>"
            if duration_text
            else f"<li>{failed_runs} run(s) had at least one failure.</li>"
        ),
        "<li>Stability trend: daily stacked pass/fail/skip with success-rate line (newest day on the right).</li>",
    ]
    insights_html = f'<div class="card"><h2>Key Insights</h2><ul class="insights-list">{"".join(insights)}</ul></div>'
    return suite_html, most_failed_html, insights_html


