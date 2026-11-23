"""Single self-contained HTML report for one full pytest run -- a tabbed
view (one tab per category), each showing what that category covers, its
pass/fail/skip counts and color, and per-scenario detail with small
screenshot+recording thumbnails that expand to full size on click.

Built (2026-09-22) as a lower-noise alternative to slack_notifier.py's
send_suite_results (one Slack thread per category, 20+ messages for a
real run) -- the intent is a scheduled run posts ONE Slack message with
this report attached, instead of a message per scenario/category.
A real pytest finish persists the run via history_store.persist_suite_results
(see conftest.py). Slack posting stays independent of that write.

Screenshots ARE embedded (base64) -- small (~100-300KB), cheap to inline.
Recordings are NOT embedded -- an earlier version embedded them too
(even deduplicated once per set, a real full run's total across ~15-25
sets came out to 100-300MB+, impractical). Per user decision
(2026-09-22, option 2): each recording's thumbnail links to a predictable
RELATIVE filename (see _video_display_name) instead -- the SAME filename
slack_notifier.send_single_run_summary uses when uploading that
recording as a separate file into the same Slack thread as the report.
If the report and its recordings are downloaded into the same folder
(the natural result of downloading everything from one Slack thread),
clicking a recording thumbnail plays it; opened without the recordings
present, the thumbnail simply won't have anything to play -- graceful
degradation, not an error.

Per user feedback (2026-09-22, second round): a computed pass-rate
score pill, a styled summary-pill row (replacing plain text), a 24h
HH:MM generated-at timestamp (no seconds/microseconds/offset), an
explicit "no evidence captured" placeholder for a real failure that
truly has no screenshot/video (the only case this happens in practice:
run_scenario_set's onboarding-never-cleared path, which has no page to
capture), and a per-failure Datadog log-search deep-link scoped to a
+/-5min window around ScenarioResult.timestamp.
"""

import base64
import html as html_module
import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from .categorization import group_results_by_category
from .runner import ScenarioResult
from .ui_theme import COLOR_HEX as _COLOR_HEX, app_document, sidebar_html, status_style, theme_toggle_html

# One-line description of what each category actually covers, shown at
# the top of that category's tab. Keys must match categorization.py's
# category_label output exactly. Anything not listed here falls back to
# a generic description rather than raising -- a new category should
# still render even before its description is written.
_CATEGORY_DESCRIPTIONS: dict[str, str] = {
    "Frontend_Test - sms/mms": "Real SMS/MMS sends via Twilio/Bandwidth, across every navigation entry point (keypad, Messages-tab search, Conversations-tab search).",
    "Frontend_Test - whatsapp": "Real WhatsApp sends (free-text, template, document) across every navigation entry point.",
    "Frontend_Test - group message": "Real group-message sends -- create a group, add participants, send -- across every navigation entry point.",
    "Frontend_Test - error msg": "Genuine rejections: a carrier/backend-level bad destination number or policy-violating content, and frontend validation errors (oversized or wrong-type attachment). The correct outcome here is REJECTION, not a successful send.",
    "Frontend_Test - message bubble channel icon": "Pure UI check, no message sent: each channel's message bubble must show the correct channel icon (SMS/MMS/WhatsApp).",
    "Frontend_Test - ui layout correctness": "Pure geometry check, no message sent: the category chip row and message bubble content must not overflow their containers.",
    "Frontend_Test - inbox settings category visibility": "Verifies unchecking a category in Settings > Inbox settings hides its chip from the Messages tab filter row, and re-checking restores it.",
    "Frontend_Test - sms template crud": "SMS/MMS template create, edit, and delete via the composer's template picker.",
    "Frontend_Test - whatsapp template conditional enablement": "WhatsApp's service-window locked-vs-free-text composer state, plus always actually selecting and sending an approved template regardless of that state.",
    "Frontend_Test - whatsapp username only contact": "A WhatsApp contact who only shared a username (no phone number) must show the correct header/warning state, with outbound Send kept disabled.",
    "Frontend_Test - group creation reduced view": "MES-5235: creating a group in a viewport narrower than the lg breakpoint must open the new thread immediately, without a resize -- including the wide-to-narrow-mid-flight edge case.",
    "Frontend_Test - whatsapp audio caption split": "MES-3535: WhatsApp audio+caption must send as two sequential messages (audio first, then text), and if the audio send fails, the caption must never be sent at all -- not sent and not rejected, silently withheld.",
    "Frontend_Test - messaging tab category and filters": "Pure UI regression, no message sent: category chips, infinite scroll, last-card click, and the sort dropdown on the Messages tab.",
}
_DEFAULT_CATEGORY_DESCRIPTION = "Canary coverage for this category."


def _status_icon(result: ScenarioResult) -> str:
    if result.skipped:
        return "⏭️"
    return "✅" if result.passed else "❌"


def _result_color(result: ScenarioResult) -> str:
    if result.skipped:
        return "skipped"
    return "good" if result.passed else "danger"


def _result_status_text(result: ScenarioResult) -> str:
    if result.skipped:
        return "Skipped"
    return "Passed" if result.passed else "Failed"


def _category_description(category: str) -> str:
    if category in _CATEGORY_DESCRIPTIONS:
        return _CATEGORY_DESCRIPTIONS[category]
    for known_category, description in _CATEGORY_DESCRIPTIONS.items():
        if category.startswith(known_category):
            # e.g. "Frontend_Test - legos - sms/mms" isn't a
            # literal key but is clearly a variant of the plain sms/mms
            # description -- reuse it rather than falling back to generic.
            return description
    return _DEFAULT_CATEGORY_DESCRIPTION


def _category_color(cat_results: list[ScenarioResult]) -> str:
    if any((not r.skipped) and (not r.passed) for r in cat_results):
        return "danger"
    if any(r.skipped for r in cat_results):
        return "skipped"
    return "good"


def _embed_data_uri(path: str | None, mime: str) -> str | None:
    if not path or not os.path.isfile(path):
        return None
    with open(path, "rb") as f:
        data = base64.b64encode(f.read()).decode("ascii")
    return f"data:{mime};base64,{data}"


def _unique_videos(results: list[ScenarioResult]) -> list[tuple[str, str]]:
    """(video_path, representative_set_label) once per unique video_path,
    first-seen order -- ScenarioResult.video_path is shared across every
    scenario in the same set (see runner.py's module docstring), so
    referencing one per RESULT would reference the same file once per
    scenario in that set."""
    seen: dict[str, str] = {}
    for result in results:
        if result.video_path and result.video_path not in seen:
            seen[result.video_path] = result.set_label
    return list(seen.items())


def video_display_name(set_label: str, video_path: str) -> str:
    """The filename a recording is referenced by, both in this report's
    relative links AND in slack_notifier.send_single_run_summary's
    separate file upload for that same recording -- MUST match between
    the two, or downloading both from Slack into one folder wouldn't let
    the report's thumbnail actually play it."""
    ext = os.path.splitext(video_path)[1] or ".webm"
    return f"{set_label}-recording{ext}"


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


_DATADOG_WINDOW = timedelta(minutes=5)


def _format_generated_at(raw: str) -> str:
    """24h HH:MM, no seconds/microseconds/offset clutter -- per user
    feedback (2026-09-22) that the raw isoformat() output ("...T17:55:00.
    755469+00:00") was unreadable. Falls back to the raw string if it
    isn't parseable, rather than raising on unexpected input."""
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return raw
    return parsed.strftime("%Y-%m-%d %H:%M UTC")


def _score_color(score: int) -> str:
    if score >= 90:
        return "good"
    if score >= 70:
        return "warning"
    return "danger"


def _format_scenario_duration(duration_ms: float | None) -> str:
    if duration_ms is None:
        return ""
    return f"{duration_ms / 1000:.2f}s"


def _format_run_duration(seconds: int | None) -> str:
    if seconds is None:
        return ""
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}m {secs}s"


def _datadog_log_url(result: ScenarioResult) -> str | None:
    """A time-boxed Datadog log-search link centered on when this
    scenario ran, so a dev debugging a failure doesn't have to guess a
    search window. None when there's no timestamp to scope it with
    (e.g. a result predating this field)."""
    if not result.timestamp:
        return None
    try:
        ts = datetime.fromisoformat(result.timestamp)
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    from_ts = int((ts - _DATADOG_WINDOW).timestamp() * 1000)
    to_ts = int((ts + _DATADOG_WINDOW).timestamp() * 1000)
    # Prefer real, structured facets over scenario_name -- scenario_name is
    # purely an internal test label that never appears in any real log
    # line. Confirmed live (2026-09-29): appending scenario_name as a
    # fallback query term returned "No matching results found" every time,
    # worse than no extra term at all (it reads as "there are no logs" when
    # there actually are). "service" needs the "@" prefix in this org's
    # Datadog index -- the bare "service:messaging" form also confirmed
    # live to return zero results. @line_id:<id> is a real, structured
    # facet -- useful on its own for a scenario with no execution_id (e.g.
    # template CRUD, which never sends a message), and combinable with the
    # execution_id marker to narrow further when both are known.
    query = "@service:messaging"
    if result.line_id is not None:
        query += f" @line_id:{result.line_id}"
    if result.execution_id:
        query += f" {result.execution_id}"
    params = {
        "query": query,
        "from_ts": from_ts,
        "to_ts": to_ts,
        "live": "false",
    }
    return "https://app.datadoghq.com/logs?" + urlencode(params)


def _donut_chart_html(
    passed: int,
    failed: int,
    skipped: int,
    total: int,
    score: int,
    center_value: str | int | None = None,
    center_label: str = "Passed",
    heading: str | None = None,
) -> str:
    """A CSS conic-gradient ring (no chart-library dependency) plus a
    Title-Case legend -- modeled on a real test-management tool's run
    summary (donut + "N Passed"/"N Failed" legend with percentages), per
    user reference (2026-09-22)."""
    if total == 0:
        passed_pct = failed_pct = skipped_pct = 0
    else:
        passed_pct = round(100 * passed / total)
        failed_pct = round(100 * failed / total)
        skipped_pct = round(100 * skipped / total)

    passed_end = passed_pct
    failed_end = passed_end + failed_pct
    gradient = (
        f"conic-gradient({_COLOR_HEX['good']} 0% {passed_end}%, "
        f"{_COLOR_HEX['danger']} {passed_end}% {failed_end}%, "
        f"{_COLOR_HEX['skipped']} {failed_end}% 100%)"
    )
    score_color = _score_color(score)

    display = score if center_value is None else center_value
    heading_html = f"<h2>{html_module.escape(heading)}</h2>" if heading else ""
    return f"""<div class="donut-card">
  {heading_html}
  <div class="donut-body">
  <div class="donut" style="background:{gradient}">
    <div class="donut-hole">
      <span class="donut-score" style="color:{_COLOR_HEX[score_color]}">{display}</span>
      <span class="donut-score-label">{html_module.escape(center_label)}</span>
    </div>
  </div>
  <ul class="donut-legend">
    <li><span class="legend-dot" style="background:{_COLOR_HEX['good']}"></span>{passed} Passed <span class="legend-pct">{passed_pct}%</span></li>
    <li><span class="legend-dot" style="background:{_COLOR_HEX['danger']}"></span>{failed} Failed <span class="legend-pct">{failed_pct}%</span></li>
    <li><span class="legend-dot" style="background:{_COLOR_HEX['skipped']}"></span>{skipped} Skipped <span class="legend-pct">{skipped_pct}%</span></li>
  </ul>
  </div>
</div>"""


def _summary_tiles_html(
    passed: int, failed: int, skipped: int, score: int, duration_seconds: int | None = None
) -> str:
    """Same KPI chrome as the overview for pass/fail/skip/rate, plus a
    dedicated stability-score card. tile-count stays immediately followed
    by tile-label so existing tests keep matching."""
    total = passed + failed + skipped
    passed_pct = round(100 * passed / total) if total else 0
    failed_pct = round(100 * failed / total) if total else 0
    skipped_pct = round(100 * skipped / total) if total else 0
    return f"""<div class="summary-tiles">
  <div class="summary-tile">
    <div class="stat-head"><span class="stat-badge stat-badge-good">&check;</span><span class="stat-label stat-label-good">Total passed</span></div>
    <div class="stat-value-row"><span class="stat-value"><span class="tile-count tile-count-good">{passed}</span><span class="tile-label">PASSED</span></span><span class="tile-pct">({passed_pct}%)</span></div>
  </div>
  <div class="summary-tile">
    <div class="stat-head"><span class="stat-badge stat-badge-danger">&#10005;</span><span class="stat-label stat-label-danger">Total failed</span></div>
    <div class="stat-value-row"><span class="stat-value"><span class="tile-count tile-count-danger">{failed}</span><span class="tile-label">FAILED</span></span><span class="tile-pct">({failed_pct}%)</span></div>
  </div>
  <div class="summary-tile">
    <div class="stat-head"><span class="stat-badge stat-badge-skipped">&#10074;&#10074;</span><span class="stat-label stat-label-skipped">Total skipped</span></div>
    <div class="stat-value-row"><span class="stat-value"><span class="tile-count tile-count-skipped">{skipped}</span><span class="tile-label">SKIPPED</span></span><span class="tile-pct">({skipped_pct}%)</span></div>
  </div>
  <div class="summary-tile summary-tile-score">
    <div class="stat-head"><span class="stat-badge stat-badge-rate">◎</span><span class="stat-label">Overall Success Rate</span></div>
    <div class="stat-value-row"><span class="stat-value"><span class="tile-count">{score}%</span><span class="tile-label">STABILITY SCORE</span></span></div>
  </div>
  <div class="summary-tile stability-score-card">
    <span class="stability-score-icon" aria-hidden="true">
      <svg viewBox="0 0 24 24" width="32" height="32" fill="none" stroke="currentColor" stroke-width="1.8">
        <path d="M12 3l8 3v6c0 5-3.5 8.5-8 9.5C7.5 20.5 4 17 4 12V6l8-3z"/>
      </svg>
    </span>
    <div>
      <div class="stability-score-value">{score}%</div>
      <div class="stability-score-label">STABILITY SCORE <span class="stability-score-info" title="Share of scenarios that passed in this run">&#9432;</span></div>
    </div>
  </div>
</div>"""


_NETWORK_LINE_RE = re.compile(
    r"^(?P<method>\S+)\s+(?P<url>.+)\s+->\s+(?P<status>\d+)(?:\s+\((?P<duration>\d+)ms\))?$"
)

# Confirmed 2026-09-23 against a real captured trace.zip (not just Playwright's
# docs) -- every item here has a matching event/resource type in that file:
# before/after pairs (timeline + duration + locator params), frame-snapshot
# (DOM), resources/*.png + screencast-frame (visual state), trace.network
# (requests/responses/failures), log/event (console). Only saved for a
# FAILING scenario (see run_scenario_set's tracing.stop_chunk call) -- a
# passing scenario's chunk is discarded, so there's nothing to open.
_TRACE_INFO_POPOVER = (
    '<span class="info-icon" tabindex="0">&#9432;'
    '<span class="info-popover">'
    "<strong>What's inside a trace</strong>"
    "<ul>"
    "<li>Action timeline &amp; per-step duration</li>"
    "<li>DOM snapshot before/after each action</li>"
    "<li>Screenshot per action, plus a scrubbable screencast</li>"
    "<li>Network requests, responses &amp; failures</li>"
    "<li>Console messages</li>"
    "<li>Locator/action details (selector, params)</li>"
    "</ul>"
    '<span class="info-popover-hint">Open with: npx playwright show-trace '
    "&lt;file&gt;, or drag it onto trace.playwright.dev</span>"
    "</span></span>"
)


def _assertion_failure_html(result: ScenarioResult) -> str:
    if not result.error or (result.passed and not result.skipped):
        return ""
    split = ""
    if result.expected is not None or result.received is not None:
        expected = html_module.escape(result.expected) if result.expected is not None else "—"
        received = html_module.escape(result.received) if result.received is not None else "—"
        split = (
            '<dl class="assertion-split">'
            f"<dt>Expected</dt><dd>{expected}</dd>"
            f"<dt>Received</dt><dd>{received}</dd>"
            "</dl>"
        )
    return (
        '<div class="assertion-block"><h4>ASSERTION FAILURE</h4>'
        f"{split}<pre>{html_module.escape(result.error)}</pre></div>"
    )


def _developer_details_text(result: ScenarioResult) -> str:
    """Plain text a dev can paste into a ticket: ids to search logs with, and how to reproduce."""
    when = "not recorded"
    if result.timestamp:
        try:
            when = datetime.fromisoformat(result.timestamp).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            when = result.timestamp
    agent = f"agent {result.agent_id}" if result.agent_id is not None else result.set_label
    error = next((line.strip() for line in (result.error or "").splitlines() if line.strip()), "not recorded")
    labels = _step_labels(result)
    steps = [f"Log in as {agent}", *labels[1:]]
    steps[-1] += "  <- failed here"
    lines = [
        f"Check: {result.scenario_name}",
        f"Failed at (UTC): {when}",
        f"Message UUID: {result.execution_id or 'none (this check sent no message)'}",
        f"Line id: {result.line_id if result.line_id is not None else 'not recorded'}",
        f"Agent id: {result.agent_id if result.agent_id is not None else 'not recorded'} ({result.set_label})",
        f"Error: {error}",
        "Steps to reproduce:",
        *(f"  {n}. {step}" for n, step in enumerate(steps, start=1)),
    ]
    datadog_url = _datadog_log_url(result)
    if datadog_url:
        lines.append(f"Datadog logs: {datadog_url}")
    return "\n".join(lines)


def _developer_details_html(result: ScenarioResult, index: int) -> str:
    if result.passed or result.skipped:
        return ""
    return (
        '<div class="dev-details-block"><h4>DEVELOPER DETAILS</h4>'
        f'<button type="button" class="artifact-link dev-details-copy" '
        f"onclick=\"event.stopPropagation();copyDevDetails('dev-details-{index}', this)\">Copy</button>"
        f'<pre id="dev-details-{index}">{html_module.escape(_developer_details_text(result))}</pre></div>'
    )


def _network_errors_html(lines: list[str]) -> str:
    if not lines:
        return '<span class="diagnostics-empty">No network failures captured.</span>'
    rows = []
    for line in lines:
        parsed = _NETWORK_LINE_RE.match(line)
        if parsed:
            duration = f"{parsed.group('duration')}ms" if parsed.group("duration") else "—"
            rows.append(
                "<tr>"
                f"<td>{html_module.escape(parsed.group('method'))}</td>"
                f"<td>{html_module.escape(parsed.group('url'))}</td>"
                f"<td>{html_module.escape(parsed.group('status'))}</td>"
                f"<td>{duration}</td>"
                "</tr>"
            )
        else:
            rows.append(f'<tr><td colspan="4">{html_module.escape(line)}</td></tr>')
    return (
        '<table class="network-table"><thead><tr>'
        "<th>Method</th><th>URL</th><th>Status</th><th>Duration</th>"
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


def _step_labels(result: ScenarioResult) -> list[str]:
    name = result.scenario_name
    is_send = any(
        token in name
        for token in ("send_", "whatsapp", "sms", "mms", "group_message", "template")
    ) and not any(token in name for token in ("channel_icon", "filters", "layout", "visibility", "username_only"))
    if is_send:
        return ["Login", "Open Storefront", "Open conversation", "Enter message", "Send message"]
    return ["Login", "Open Storefront", "Navigate", "Assert UI"]


def _execution_steps_html(result: ScenarioResult) -> str:
    """Honest step list for the expanded row -- no invented timings.
    Last step reflects the scenario outcome; earlier steps are the
    shared login/storefront path every set already paid."""
    labels = _step_labels(result)

    items = []
    for i, label in enumerate(labels):
        is_last = i == len(labels) - 1
        if result.skipped and is_last:
            icon, cls = "&#9197;", "step-skip"
        elif (not result.passed) and (not result.skipped) and is_last:
            icon, cls = "&#10005;", "step-fail"
        else:
            icon, cls = "&check;", "step-ok"
        items.append(f'<li class="{cls}"><span>{icon}</span><span>{html_module.escape(label)}</span></li>')
    return f'<div class="steps-block"><h4>EXECUTION STEPS</h4><ul class="steps-list">{"".join(items)}</ul></div>'


def generate_html_report(
    results: list[ScenarioResult],
    generated_at: str | None = None,
    overview_link: str | None = None,
    run_number: int | None = None,
    run_duration_seconds: int | None = None,
    download_link: str | None = None,
) -> str:
    generated_at = generated_at or datetime.now(timezone.utc).isoformat()
    total = len(results)
    passed = sum(1 for r in results if r.passed and not r.skipped)
    failed = sum(1 for r in results if not r.passed and not r.skipped)
    skipped = sum(1 for r in results if r.skipped)
    score = round(100 * passed / total) if total else 100

    grouped = group_results_by_category(results)

    # Each unique video gets ONE relative filename, referenced by every
    # scenario that shares it -- see module docstring and
    # video_display_name for why this is a filename, not an embed.
    video_display_name_by_path = {
        path: video_display_name(set_label, path) for path, set_label in _unique_videos(results)
    }

    summary_tiles_html = _summary_tiles_html(passed, failed, skipped, score, duration_seconds=run_duration_seconds)

    # Flat index across every result, in category order.
    category_by_result_index: dict[int, str] = {}
    flat_index = 0
    category_chips = [
        '<button class="filter-chip category-chip active" data-filter="all" onclick="filterByCategory(\'all\')">'
        f"All ({total})</button>"
    ]
    for cat, cat_results in grouped.items():
        slug = _slugify(cat) or f"cat-{flat_index}"
        color = _category_color(cat_results)
        cat_total = len(cat_results)
        cat_passed = sum(1 for r in cat_results if r.passed and not r.skipped)
        cat_failed = sum(1 for r in cat_results if not r.passed and not r.skipped)
        cat_skipped = sum(1 for r in cat_results if r.skipped)
        counts = html_module.escape(f"{cat_passed}/{cat_total}")
        if cat_failed:
            counts += f' · <span class="count-pill count-failed">{cat_failed} failed</span>'
        if cat_skipped:
            counts += f' · <span class="count-pill count-skipped">{cat_skipped} skipped</span>'

        category_chips.append(
            f'<button class="filter-chip category-chip" data-filter="{slug}" '
            f'style="{status_style(color)}" '
            f"onclick=\"filterByCategory('{slug}')\">"
            f"{html_module.escape(cat.replace('Frontend_Test - ', '').replace('Frontend_Test', 'sms/mms'))}"
            f'<span class="filter-chip-count">{counts}</span></button>'
        )
        for r in cat_results:
            category_by_result_index[flat_index] = slug
            flat_index += 1

    status_chips = [
        f'<button class="filter-chip status-chip active" data-status-filter="all" onclick="filterByStatus(\'all\')">All {total}</button>',
        f'<button class="filter-chip status-chip" data-status-filter="failed" style="{status_style("danger")}" onclick="filterByStatus(\'failed\')">&#10005; Failed {failed}</button>',
        f'<button class="filter-chip status-chip" data-status-filter="passed" style="{status_style("good")}" onclick="filterByStatus(\'passed\')">&check; Passed {passed}</button>',
        f'<button class="filter-chip status-chip" data-status-filter="skipped" style="{status_style("skipped")}" onclick="filterByStatus(\'skipped\')">&#9197; Skipped {skipped}</button>',
    ]

    # Opens on the first real failure, if any -- a dev opening the report
    # shouldn't have to hunt for what broke. Computed from the SAME
    # category-grouped, flattened order the rows below actually render in
    # (not `results`'s original order) -- confirmed real (2026-09-23,
    # matches a Qodo review finding): when categories interleave, the first
    # failure's position in `results` and its position among the rendered
    # rows are different indices, so comparing one against the other could
    # expand an unrelated passing row instead of the real first failure.
    flat_results = [r for cat_results in grouped.values() for r in cat_results]
    default_index = next(
        (i for i, r in enumerate(flat_results) if (not r.passed) and (not r.skipped)),
        0 if flat_results else None,
    )

    rows = []
    flat_index = 0
    for cat, cat_results in grouped.items():
        cat_description = html_module.escape(_category_description(cat))
        for r in cat_results:
            i = flat_index
            flat_index += 1
            slug = category_by_result_index[i]
            color = _result_color(r)
            expanded = " expanded" if i == default_index else ""
            status_key = "skipped" if r.skipped else ("passed" if r.passed else "failed")
            duration_text = _format_scenario_duration(r.duration_ms)
            name_escaped = html_module.escape(r.scenario_name)
            name_lower = html_module.escape(r.scenario_name.lower())

            # Assertion/Console/Network used to render as three always-visible
            # columns above EXECUTION STEPS -- per user feedback (2026-09-23),
            # a large console/network dump ate a huge amount of vertical
            # space on every failure. Same card pattern as Screenshot/Video
            # now: a compact card with a count, "View" opens the full content
            # in the lightbox (scrollable) with a Download button, instead of
            # always rendering inline. The actual content lives in a hidden
            # <template> so the lightbox can clone it in on click.
            assertion_body = _assertion_failure_html(r)
            if assertion_body:
                assertion_card_body = (
                    '<span class="artifact-card-count">1 failure</span>'
                    f'<button type="button" class="artifact-link" '
                    f"onclick=\"openLightboxPanel('assertion-tpl-{i}','ASSERTION FAILURE','assertion-{i}.txt')\">"
                    "View</button>"
                )
                assertion_template = f'<template id="assertion-tpl-{i}">{assertion_body}</template>'
            else:
                assertion_card_body = '<span class="diagnostics-empty">No assertion failure.</span>'
                assertion_template = ""

            console_count = len(r.console_errors)
            if console_count:
                console_inner = (
                    "<ul>" + "".join(f"<li>{html_module.escape(line)}</li>" for line in r.console_errors) + "</ul>"
                )
                console_card_body = (
                    f'<span class="artifact-card-count">{console_count} error{"s" if console_count != 1 else ""}</span>'
                    f'<button type="button" class="artifact-link" '
                    f"onclick=\"openLightboxPanel('console-tpl-{i}','BROWSER CONSOLE','console-{i}.txt')\">"
                    "View</button>"
                )
                console_template = f'<template id="console-tpl-{i}">{console_inner}</template>'
            else:
                console_card_body = '<span class="diagnostics-empty">No console errors captured.</span>'
                console_template = ""

            network_count = len(r.network_errors)
            if network_count:
                network_inner = _network_errors_html(r.network_errors)
                network_card_body = (
                    f'<span class="artifact-card-count">{network_count} failure{"s" if network_count != 1 else ""}</span>'
                    f'<button type="button" class="artifact-link" '
                    f"onclick=\"openLightboxPanel('network-tpl-{i}','NETWORK','network-{i}.txt')\">"
                    "View</button>"
                )
                network_template = f'<template id="network-tpl-{i}">{network_inner}</template>'
            else:
                network_card_body = '<span class="diagnostics-empty">No network failures captured.</span>'
                network_template = ""

            diagnostics_templates = assertion_template + console_template + network_template

            screenshot_uri = _embed_data_uri(r.screenshot_path, "image/png")
            screenshot_card_body = ""
            if screenshot_uri:
                screenshot_card_body = (
                    f'<img class="thumb" src="{screenshot_uri}" alt="screenshot" '
                    f'onclick="openLightboxImage(this.src)">'
                    f'<a class="artifact-link" href="#" onclick="openLightboxImage(document.querySelector(\'#content-{i} img.thumb\').src);return false;">View</a>'
                )
            video_card_body = ""
            if r.video_path and r.video_path in video_display_name_by_path:
                video_name = video_display_name_by_path[r.video_path]
                video_card_body = (
                    f'<div class="thumb video-thumb" onclick="openLightboxVideo(\'{video_name}\')" '
                    f'title="{html_module.escape(video_name)}"><span>&#9654;</span></div>'
                    '<a class="artifact-link" href="#" onclick="this.previousElementSibling.click();return false;">View</a>'
                )

            is_real_failure = (not r.passed) and (not r.skipped)
            if is_real_failure and not screenshot_card_body and not video_card_body:
                missing = (
                    '<div class="no-evidence">No screenshot or recording captured for this failure '
                    "(the onboarding-never-cleared case has no page to capture)</div>"
                )
            else:
                missing = ""
                if not screenshot_card_body:
                    screenshot_card_body = '<span class="diagnostics-empty">No screenshot captured.</span>'
                if not video_card_body:
                    video_card_body = '<span class="diagnostics-empty">No recording captured.</span>'

            trace_html = ""
            if r.trace_path and os.path.isfile(r.trace_path):
                trace_html = (
                    f'<a class="artifact-link" href="{html_module.escape(os.path.basename(r.trace_path))}" '
                    'title="Playwright trace archive -- a zip, not directly viewable. '
                    'Open it with: npx playwright show-trace &lt;file&gt;, or drag it onto trace.playwright.dev">'
                    "&#128269; Trace</a>"
                )
            else:
                trace_html = '<span class="diagnostics-empty">No trace captured.</span>'

            # Always shown in the Logs card, per user feedback (2026-09-23):
            # a consistent control beats sometimes showing it and sometimes
            # not. Enabled only for a real failure with a timestamp to
            # scope the Datadog query around -- disabled (greyed out, not
            # a real link) for passed/skipped rows, or a failure that
            # predates the timestamp field.
            datadog_url = _datadog_log_url(r) if r.timestamp else None
            if is_real_failure and datadog_url:
                datadog_html = (
                    f'<a class="datadog-link" href="{datadog_url}" target="_blank" rel="noopener">'
                    "View Datadog logs</a>"
                )
            else:
                disabled_reason = (
                    "No timestamp captured for this result"
                    if not r.timestamp
                    else "Only available for a real failure"
                )
                datadog_html = (
                    f'<span class="datadog-link disabled" title="{html_module.escape(disabled_reason)}">'
                    "View Datadog logs</span>"
                )

            logs_card_body = datadog_html

            artifacts_html = (
                f'<div class="artifacts-block"><h4 class="artifacts-heading">ARTIFACTS</h4>'
                f'<div class="artifact-cards">'
                f'<div class="artifact-row artifact-row-media">'
                f'<div class="artifact-card"><span class="artifact-card-label">Screenshot</span>{screenshot_card_body}</div>'
                f'<div class="artifact-card"><span class="artifact-card-label">Video</span>{video_card_body}</div>'
                f'<div class="artifact-card"><span class="artifact-card-label">Trace{_TRACE_INFO_POPOVER}</span>{trace_html}</div>'
                f'<div class="artifact-card"><span class="artifact-card-label">Logs</span>{logs_card_body}</div>'
                f"</div>"
                f'<div class="artifact-row artifact-row-diagnostics">'
                f'<div class="artifact-card"><span class="artifact-card-label">Assertion</span>{assertion_card_body}</div>'
                f'<div class="artifact-card"><span class="artifact-card-label">Console</span>{console_card_body}</div>'
                f'<div class="artifact-card"><span class="artifact-card-label">Network</span>{network_card_body}</div>'
                f"</div>"
                f"</div>{missing}{diagnostics_templates}</div>"
            )

            rows.append(
                f'<div class="accordion-row{expanded}" data-index="{i}" data-category="{slug}" '
                f'data-status="{status_key}" data-name="{name_lower}" onclick="toggleAccordion({i})">'
                f'<span class="row-status-icon">{_status_icon(r)}</span>'
                f'<div class="row-title-block"><span class="row-name">{name_escaped}</span>'
                f'<span class="row-meta">Agent: {html_module.escape(r.set_label)}</span></div>'
                f'<span class="row-duration">{duration_text}</span>'
                f'<span class="status-badge" style="{status_style(color)}">{_result_status_text(r)}</span>'
                f'<span class="row-caret">{"&#9660;" if expanded else "&#9654;"}</span>'
                f"</div>"
                f'<div class="accordion-content{expanded}" id="content-{i}">'
                f'<p class="category-description">{cat_description}</p>'
                f"{_developer_details_html(r, i)}"
                f'<div class="detail-bottom">{_execution_steps_html(r)}{artifacts_html}</div>'
                f"</div>"
            )

    formatted_generated_at = _format_generated_at(generated_at)
    run_number_html = f'<span class="run-number">Run #{run_number:03d}</span>' if run_number is not None else ""
    run_duration_html = (
        f" &middot; Duration: {_format_run_duration(run_duration_seconds)}"
        if run_duration_seconds is not None
        else ""
    )
    overview_href = overview_link or "overview.html"
    download_btn = (
        f'<a class="view-btn" href="{html_module.escape(download_link)}" download>Download report</a>'
        if download_link
        else ""
    )

    body_main = f"""
<div class="report-topbar">
  <div class="report-brand">
    <div class="report-brand-mark">&#128172;</div>
    <div>
      <div class="report-brand-row">
        <h1 class="report-brand-name">Messaging Canary Frontend test report</h1>
        {run_number_html}
      </div>
      <p class="report-meta">{html_module.escape(formatted_generated_at)}{run_duration_html}</p>
    </div>
  </div>
  <div class="report-topbar-right">
    <span><span class="live-dot"></span>Report Generated</span>
    {download_btn}
    {theme_toggle_html()}
  </div>
</div>
{summary_tiles_html}
<div class="filter-row">{''.join(status_chips)}</div>
<div class="filter-row">{''.join(category_chips)}</div>
<div class="search-row"><input type="text" id="scenario-search" placeholder="Search tests..." oninput="filterScenarios()"></div>
<div class="accordion-list">{''.join(rows)}</div>
<div id="lightbox" onclick="closeLightboxIfBackground(event)">
  <span id="lightbox-close" onclick="closeLightbox()">&times;</span>
  <div id="lightbox-content"></div>
</div>"""

    extra_js = """
function toggleAccordion(i) {
  const row = document.querySelector('.accordion-row[data-index="' + i + '"]');
  const content = document.getElementById('content-' + i);
  const nowExpanded = !content.classList.contains('expanded');
  content.classList.toggle('expanded', nowExpanded);
  row.classList.toggle('expanded', nowExpanded);
  row.querySelector('.row-caret').innerHTML = nowExpanded ? '&#9660;' : '&#9654;';
}
function filterByCategory(slug) {
  document.querySelectorAll('.category-chip').forEach(c => c.classList.remove('active'));
  document.querySelector('.category-chip[data-filter="' + slug + '"]').classList.add('active');
  filterScenarios();
}
function filterByStatus(status) {
  document.querySelectorAll('.status-chip').forEach(c => c.classList.remove('active'));
  document.querySelector('.status-chip[data-status-filter="' + status + '"]').classList.add('active');
  filterScenarios();
}
function filterScenarios() {
  const activeCategory = document.querySelector('.category-chip.active').dataset.filter;
  const activeStatus = document.querySelector('.status-chip.active').dataset.statusFilter;
  const search = document.getElementById('scenario-search').value.toLowerCase();
  document.querySelectorAll('.accordion-row').forEach(row => {
    const matchesCategory = activeCategory === 'all' || row.dataset.category === activeCategory;
    const matchesStatus = activeStatus === 'all' || row.dataset.status === activeStatus;
    const matchesSearch = row.dataset.name.includes(search);
    const show = matchesCategory && matchesStatus && matchesSearch;
    row.style.display = show ? 'flex' : 'none';
    const content = document.getElementById('content-' + row.dataset.index);
    if (content && !show) content.style.display = 'none';
    else if (content && show && content.classList.contains('expanded')) content.style.display = 'block';
  });
}
function openLightboxImage(src) {
  document.getElementById('lightbox-content').innerHTML = '<img src="' + src + '">';
  document.getElementById('lightbox').classList.add('open');
}
function openLightboxVideo(filename) {
  document.getElementById('lightbox-content').innerHTML =
    '<video controls autoplay src="' + filename + '"></video>' +
    '<div style="color:#ccc;font-size:12px;margin-top:8px;text-align:center">' + filename +
    ' -- if this is blank, download it from this run\\'s Slack thread into the same folder as this report</div>';
  document.getElementById('lightbox').classList.add('open');
}
function copyDevDetails(id, button) {
  const text = document.getElementById(id).textContent;
  const done = function (ok) {
    button.textContent = ok ? 'Copied' : 'Select and copy';
    setTimeout(function () { button.textContent = 'Copy'; }, 1500);
  };
  const fallback = function () {
    // Clipboard API is missing on plain http and some opened-from-disk reports.
    const area = document.createElement('textarea');
    area.value = text;
    document.body.appendChild(area);
    area.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
    area.remove();
    done(ok);
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(function () { done(true); }, fallback);
  } else {
    fallback();
  }
}
function openLightboxPanel(templateId, title, downloadName) {
  const tpl = document.getElementById(templateId);
  const body = tpl ? tpl.innerHTML : '<span class="diagnostics-empty">Nothing captured.</span>';
  document.getElementById('lightbox-content').innerHTML =
    '<div class="lightbox-panel">' +
    '<div class="lightbox-panel-header"><h4>' + title + '</h4>' +
    '<button type="button" class="artifact-link" onclick="downloadLightboxPanel(\\'' + downloadName + '\\')">Download</button></div>' +
    '<div class="lightbox-panel-body" id="lightbox-panel-body">' + body + '</div></div>';
  document.getElementById('lightbox').classList.add('open');
}
function downloadLightboxPanel(filename) {
  const body = document.getElementById('lightbox-panel-body');
  const blob = new Blob([body.innerText], {type: 'text/plain'});
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}
function closeLightbox() {
  document.getElementById('lightbox').classList.remove('open');
  document.getElementById('lightbox-content').innerHTML = '';
}
function closeLightboxIfBackground(event) {
  if (event.target.id === 'lightbox') closeLightbox();
}
"""

    return app_document(
        title="Frontend-Messaging-Canary &mdash; Run Report",
        body_main=body_main,
        sidebar=sidebar_html("test-runs", overview_href),
        extra_js=extra_js,
    )


def write_html_report(
    results: list[ScenarioResult],
    output_path: str,
    generated_at: str | None = None,
    overview_link: str | None = None,
    run_number: int | None = None,
    run_duration_seconds: int | None = None,
    download_link: str | None = None,
) -> str:
    content = generate_html_report(
        results,
        generated_at=generated_at,
        overview_link=overview_link,
        run_number=run_number,
        run_duration_seconds=run_duration_seconds,
        download_link=download_link,
    )
    directory = os.path.dirname(output_path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(output_path, "w") as f:
        f.write(content)
    return output_path
