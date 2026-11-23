"""Slack notification for scenario results -- posts to the same
Slack channel (SLACK_CHANNEL) already used by aiqa-messaging-test (per team
decision, 2026-09-19). Credential (SLACK_BOT_TOKEN, SLACK_CHANNEL) is
provided directly in .env, not copied from that repo's code, consistent
with this project's "copy logic, never depend on another repo at
runtime" rule.

Uses a bot token (not an incoming webhook), which is what actually lets us
attach real files -- webhooks are text-only. Shape, per user feedback
(2026-09-19): post ONE colored-border message (green for pass, red for
fail, via chat.postMessage's classic `attachments` color field -- the
emoji alone wasn't enough to scan at a glance), then attach the
screenshot AND the video as threaded replies under that message, since a
set's video and a scenario's screenshot are both useful and one file
alone (the original version) wasn't enough evidence for a 6-scenario-per-
set suite.

File attachment uses Slack's current external-upload flow
(files.getUploadURLExternal -> raw upload -> files.completeUploadExternal
with thread_ts), since the older files.upload endpoint is deprecated.

Message formatting (format_scenario_result_message, _color_for_result) has
no HTTP dependency and is fully unit-testable in isolation from the real
network calls below.
"""

import os

import requests

from .categorization import category_label as _category_label
from .categorization import group_results_by_category as _group_results_by_category
from .runner import ScenarioResult

MAX_ERROR_CHARS = 1500

SLACK_API_BASE = "https://slack.com/api"


def _color_for_result(passed: bool, skipped: bool = False) -> str:
    if skipped:
        return "warning"
    return "good" if passed else "danger"


def _color_for_suite(results: list[ScenarioResult]) -> str:
    if any((not r.skipped) and (not r.passed) for r in results):
        return "danger"
    if any(r.skipped for r in results):
        return "warning"
    return "good"


def format_suite_summary_message(results: list[ScenarioResult]) -> str:
    category = _category_label(results[0].scenario_name) if results else ""
    passed_count = sum(1 for r in results if r.passed and not r.skipped)
    skipped_count = sum(1 for r in results if r.skipped)
    total = len(results)
    summary = f"*{category}*\n{passed_count}/{total} scenarios passed"
    if skipped_count:
        summary += f", {skipped_count} skipped"
    return summary


def format_scenario_result_message(result: ScenarioResult) -> str:
    category = _category_label(result.scenario_name)
    is_error_case = category == "Frontend_Test - error msg"

    if result.skipped:
        # Per user feedback (2026-09-20): skips need to be visible in
        # Slack too, not just silent in the local pytest run -- so a
        # deleted/changed staging fixture (e.g. a Legos target that used
        # to exist) shows up as a change in the channel, not a silent gap
        # nobody notices until someone asks "why isn't this covered?".
        reason = result.error or "(no reason given)"
        return f"*{category}*\n⏭️ *{result.scenario_name}* skipped: {reason} (set: {result.set_label})"

    if result.passed:
        if is_error_case:
            # "Passed" is ambiguous for a scenario whose whole job is
            # verifying correct REJECTION -- confirmed live (2026-09-19)
            # this read as "the invalid send succeeded" to a reader
            # skimming the channel. Spell out what passing actually means.
            return (
                f"*{category}*\n✅ *{result.scenario_name}*: invalid case correctly rejected, "
                f"nothing was sent (set: {result.set_label})"
            )
        return f"*{category}*\n✅ *{result.scenario_name}* passed (set: {result.set_label})"

    error = result.error or "(no error message captured)"
    if len(error) > MAX_ERROR_CHARS:
        error = error[:MAX_ERROR_CHARS] + "... (truncated)"

    if is_error_case:
        return (
            f"*{category}*\n❌ *{result.scenario_name}*: expected rejection did NOT happen -- "
            f"validation may have been bypassed (set: {result.set_label})\n```{error}```"
        )
    return f"*{category}*\n❌ *{result.scenario_name}* failed (set: {result.set_label})\n```{error}```"


def _post_colored_message(token: str, channel: str, text: str, color: str, thread_ts: str | None = None) -> str:
    """Returns the posted message's ts. Pass thread_ts to post as a reply
    in an existing thread instead of a new top-level message."""
    payload = {"channel": channel, "attachments": [{"color": color, "text": text}]}
    if thread_ts:
        payload["thread_ts"] = thread_ts

    response = requests.post(
        f"{SLACK_API_BASE}/chat.postMessage",
        headers={"Authorization": f"Bearer {token}"},
        json=payload,
        timeout=10,
    )
    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(f"chat.postMessage failed: {data.get('error')}")
    return data["ts"]


def _upload_file(token: str, channel: str, file_path: str, thread_ts: str, display_name: str | None = None) -> None:
    """display_name overrides the uploaded file's shown name -- Playwright
    names videos with an opaque content hash (e.g.
    "page@0852a62d....webm"), which made it impossible to tell which test
    a video in Slack belonged to (confirmed live, 2026-09-20). Screenshots
    already have descriptive names (e.g. "<scenario>-success.png") since
    runner.py names them itself, so this mainly matters for videos."""
    filename = display_name or os.path.basename(file_path)
    filesize = os.path.getsize(file_path)

    get_url_response = requests.post(
        f"{SLACK_API_BASE}/files.getUploadURLExternal",
        headers={"Authorization": f"Bearer {token}"},
        data={"filename": filename, "length": filesize},
        timeout=10,
    )
    get_url_response.raise_for_status()
    get_url_data = get_url_response.json()
    if not get_url_data.get("ok"):
        raise RuntimeError(f"files.getUploadURLExternal failed: {get_url_data.get('error')}")

    upload_url = get_url_data["upload_url"]
    file_id = get_url_data["file_id"]

    with open(file_path, "rb") as f:
        upload_response = requests.post(upload_url, files={"file": f}, timeout=60)
    upload_response.raise_for_status()

    complete_response = requests.post(
        f"{SLACK_API_BASE}/files.completeUploadExternal",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "files": [{"id": file_id, "title": filename}],
            "channel_id": channel,
            "thread_ts": thread_ts,
        },
        timeout=10,
    )
    complete_response.raise_for_status()
    complete_data = complete_response.json()
    if not complete_data.get("ok"):
        raise RuntimeError(f"files.completeUploadExternal failed: {complete_data.get('error')}")


def _resolve_credentials(token: str | None, channel: str | None) -> tuple[str, str]:
    token = token or os.environ.get("SLACK_BOT_TOKEN")
    channel = channel or os.environ.get("SLACK_CHANNEL")
    if not token:
        raise RuntimeError("SLACK_BOT_TOKEN not set in .env")
    if not channel:
        raise RuntimeError("SLACK_CHANNEL not set in .env")
    return token, channel


def _display_name_for(result: ScenarioResult, file_path: str) -> str:
    ext = os.path.splitext(file_path)[1]
    kind = "recording" if ext == ".webm" else "screenshot"
    status = "pass" if result.passed else "fail"
    return f"{result.scenario_name}-{status}-{kind}{ext}"


def _send_one_category_thread(token: str, channel: str, results: list[ScenarioResult]) -> list[str]:
    """Posts one category's thread, isolating each scenario's reply post
    and each file upload so one failure can't prevent the rest of the
    thread -- or later categories, via send_suite_results -- from being
    attempted. Returns a list of human-readable descriptions of anything
    that failed, so the caller can surface them after everything
    deliverable has actually been delivered (see send_suite_results)."""
    failures: list[str] = []
    summary_text = format_suite_summary_message(results)
    summary_color = _color_for_suite(results)
    try:
        thread_ts = _post_colored_message(token, channel, summary_text, summary_color)
    except Exception as e:  # noqa: BLE001 -- no thread_ts to reply under; record and stop this one thread only
        return [f"category summary post failed: {e}"]

    for result in results:
        try:
            reply_text = format_scenario_result_message(result)
            reply_color = _color_for_result(result.passed, skipped=result.skipped)
            _post_colored_message(token, channel, reply_text, reply_color, thread_ts=thread_ts)
        except Exception as e:  # noqa: BLE001 -- one scenario's post failing must not skip the rest
            failures.append(f"{result.scenario_name}: reply post failed: {e}")
            continue

        for file_path in (result.screenshot_path, result.video_path):
            if file_path and os.path.isfile(file_path):
                try:
                    _upload_file(
                        token, channel, file_path, thread_ts, display_name=_display_name_for(result, file_path)
                    )
                except Exception as e:  # noqa: BLE001 -- one upload failing must not skip the rest
                    failures.append(f"{result.scenario_name}: upload of {os.path.basename(file_path)} failed: {e}")

    return failures


def send_suite_results(
    results: list[ScenarioResult], token: str | None = None, channel: str | None = None
) -> None:
    """Primary entry point for a real test run: one parent message per
    category summarizing that category's results (e.g. "4/4 scenarios
    passed"), with every individual scenario's result -- plus its own
    screenshot and video -- threaded underneath. One thread per category,
    not one message per scenario, per user feedback (2026-09-19): a single
    suite run covers several scenarios (e.g. SMS x2 carriers, MMS x2
    carriers, group message), and a separate top-level message per scenario
    made it hard to see the whole run's evidence together.

    Results are grouped by category internally (see
    _group_results_by_category) rather than assumed to already be
    homogeneous, so passing a mixed batch (e.g. SMS/MMS/group message
    alongside WhatsApp in one call) still produces one correctly-labeled
    thread per category instead of a single mislabeled one."""
    if not results:
        return
    token, channel = _resolve_credentials(token, channel)

    failures: list[str] = []
    for category_results in _group_results_by_category(results).values():
        failures.extend(_send_one_category_thread(token, channel, category_results))

    if failures:
        # Confirmed real (2026-09-23, matches a Qodo review finding): every
        # category thread and every scenario's post/upload has already been
        # attempted independently by this point (see
        # _send_one_category_thread) -- raising only now, after everything
        # deliverable was delivered, is what conftest.py's caller actually
        # needs to log; it must never mean earlier categories or scenarios
        # were silently skipped.
        raise RuntimeError(
            f"{len(failures)} Slack notification(s) failed after posting everything else that could be posted: "
            + "; ".join(failures)
        )


def send_scenario_result(result: ScenarioResult, token: str | None = None, channel: str | None = None) -> None:
    """Posts a single scenario result as its own top-level message. Prefer
    send_suite_results for a real multi-scenario run; this is for the
    single-scenario case (e.g. a standalone scheduled check)."""
    token, channel = _resolve_credentials(token, channel)

    text = format_scenario_result_message(result)
    color = _color_for_result(result.passed, skipped=result.skipped)
    thread_ts = _post_colored_message(token, channel, text, color)

    for file_path in (result.screenshot_path, result.video_path):
        if file_path and os.path.isfile(file_path):
            _upload_file(token, channel, file_path, thread_ts, display_name=_display_name_for(result, file_path))


def format_run_started_message(live_test_count: int) -> str:
    """live_test_count is a count of pytest *_live.py items, not scenarios --
    a single item can run a ScenarioSet containing more than one scenario
    (see conftest.py's pytest_collection_modifyitems), so the wording says
    "test" to match what's actually being counted."""
    plural = "s" if live_test_count != 1 else ""
    return f"🚀 *Frontend_Test* — run started ({live_test_count} live test{plural})"


def format_single_run_summary(results: list[ScenarioResult]) -> str:
    """The ONE top-level message body for send_single_run_summary -- overall
    counts plus a one-line-per-category breakdown, no per-scenario detail
    (that lives in the attached HTML report instead)."""
    total = len(results)
    passed = sum(1 for r in results if r.passed and not r.skipped)
    failed = sum(1 for r in results if not r.passed and not r.skipped)
    skipped = sum(1 for r in results if r.skipped)

    grouped = _group_results_by_category(results)
    breakdown_lines = []
    for cat, cat_results in grouped.items():
        cat_total = len(cat_results)
        cat_passed = sum(1 for r in cat_results if r.passed and not r.skipped)
        cat_failed = sum(1 for r in cat_results if not r.passed and not r.skipped)
        cat_skipped = sum(1 for r in cat_results if r.skipped)
        if cat_failed:
            icon = "❌"
        elif cat_skipped:
            icon = "⚠️"
        else:
            icon = "✅"
        line = f"{icon} {cat}: {cat_passed}/{cat_total} passed"
        if cat_failed:
            line += f", {cat_failed} failed"
        if cat_skipped:
            line += f", {cat_skipped} skipped"
        breakdown_lines.append(line)

    score = round(100 * passed / total) if total else 100

    header = f"*Frontend_Test — full run*\n{passed}/{total} passed"
    if failed:
        header += f", {failed} failed"
    if skipped:
        header += f", {skipped} skipped"
    # Score visible in the message itself -- per user feedback
    # (2026-09-22): "as a dev I will know if he need to look in report or
    # not" without having to open the attachment first.
    header += f" — *{score}% score*"

    return header + "\n\n" + "\n".join(breakdown_lines)


def format_report_links_message(report_url: str | None, overview_url: str | None) -> str:
    """The FIRST threaded reply under the summary message -- per user
    feedback (2026-09-24), View report/View overview used to sit at the
    bottom of the summary body, easy to miss behind Slack's "Show more"
    collapse on a long category breakdown. Its own reply, posted right
    after the summary and before any screenshot/video/report-file
    uploads, is the first thing anyone opening the thread sees.

    Links once GitLab Pages actually publishes history/ (see
    .gitlab-ci.yml's `pages` job and CANARY_OVERVIEW_BASE_URL) -- falls
    back to "attached below" wording when no base URL is configured,
    matching send_single_run_summary's own file-attachment fallback for
    local/no-Pages runs."""
    if report_url or overview_url:
        links = []
        if report_url:
            links.append(f"<{report_url}|View report>")
        if overview_url:
            links.append(f"<{overview_url}|View overview>")
        return " · ".join(links)
    return "📄 Full report + 📊 overview attached below"


def send_run_started_notice(live_test_count: int, token: str | None = None, channel: str | None = None) -> None:
    """Posts the ONE "run started" message -- see conftest.py's
    pytest_collection_modifyitems, which calls this right after collection
    and before any scenario actually executes, so a run's evidence isn't
    just a single after-the-fact summary with no sign it was in progress."""
    token, channel = _resolve_credentials(token, channel)
    _post_colored_message(token, channel, format_run_started_message(live_test_count), "good")


def send_single_run_summary(
    results: list[ScenarioResult],
    report_path: str | None = None,
    overview_path: str | None = None,
    report_url: str | None = None,
    overview_url: str | None = None,
    token: str | None = None,
    channel: str | None = None,
) -> None:
    """Posts ONE Slack message for a full scheduled run -- overall
    pass/fail/skip counts plus a one-line-per-category breakdown -- with
    the report/overview reachable via report_url/overview_url (once
    GitLab Pages is live) or attached as files (report_path/overview_path,
    the local/no-Pages fallback), instead of send_suite_results' one Slack
    thread per category (20+ messages for a real run).

    Per user decision (2026-09-23): this IS the conftest.py-triggered path
    now -- paired with send_run_started_notice for the "run started"
    message, replacing send_suite_results' per-category flow entirely for
    the real pytest_sessionfinish trigger. send_suite_results/
    send_scenario_result remain available for other callers (e.g. a
    standalone single-scenario check) but conftest.py no longer calls them.

    Screenshots are embedded IN the report; recordings are NOT (even
    deduplicated once per set, a real full run's total video embed size
    came out to 100-300MB+ -- see html_report.py's module docstring).
    Per user decision (2026-09-22, option 2), each unique recording is
    uploaded here as its own threaded file instead, under the SAME
    filename (video_display_name) the report's thumbnail links to --
    downloading the report and its recordings from this thread into one
    folder makes the report's click-to-play thumbnails actually work.

    A Slack file upload can't attach to the SAME message as the summary
    text (chat.postMessage and file upload are separate Slack API calls);
    the closest to "one message" achievable is this summary message plus
    one threaded file per report/recording directly under it -- still a
    large reduction from one thread per category.

    Each post/upload after the initial summary is isolated with its own
    try/except (same pattern as _send_one_category_thread/
    send_suite_results, itself a prior Qodo review finding), so one
    failure -- e.g. the links reply -- can't prevent the rest from being
    attempted. Confirmed real (2026-09-25, Qodo review finding on this
    function specifically): before this, a links-reply failure propagated
    straight out and the report/overview fallback files plus every video
    were never even attempted. Any failures are raised together as ONE
    RuntimeError only after everything deliverable has actually been
    delivered, matching send_suite_results' own convention."""
    if not results:
        return
    token, channel = _resolve_credentials(token, channel)

    text = format_single_run_summary(results)
    color = _color_for_suite(results)
    thread_ts = _post_colored_message(token, channel, text, color)

    failures: list[str] = []

    # First threaded reply, before any file uploads -- see
    # format_report_links_message's docstring for why this moved out of
    # the summary body above.
    try:
        links_text = format_report_links_message(report_url, overview_url)
        _post_colored_message(token, channel, links_text, color, thread_ts=thread_ts)
    except Exception as e:  # noqa: BLE001 -- report/overview/video uploads below must still be attempted
        failures.append(f"report/overview links reply failed: {e}")

    # Only attach the raw files when a clickable link isn't available --
    # once report_url/overview_url are set (GitLab Pages live), the link
    # in the message text above is the primary way to reach them. Each
    # upload is isolated in its own try/except -- previously one failed
    # upload (e.g. a transient network error) raised past this function and
    # skipped every attachment after it, since they all shared one
    # exception path up to conftest.py's single session-level catch.
    if not report_url and report_path and os.path.isfile(report_path):
        try:
            _upload_file(token, channel, report_path, thread_ts, display_name=os.path.basename(report_path))
        except Exception as e:  # noqa: BLE001 -- overview/video uploads below must still be attempted
            failures.append(f"report file upload failed: {e}")

    if not overview_url and overview_path and os.path.isfile(overview_path):
        try:
            _upload_file(token, channel, overview_path, thread_ts, display_name=os.path.basename(overview_path))
        except Exception as e:  # noqa: BLE001 -- video uploads below must still be attempted
            failures.append(f"overview file upload failed: {e}")

    # Same "only when there's no link" rule as the report/overview files
    # above: once report_url is set, record_run has already copied this
    # exact video into the run's own history/ folder, which the `pages`
    # job publishes alongside report.html and the report's own thumbnail
    # already links to -- posting it to Slack too would just be the same
    # video twice.
    if not report_url:
        from .html_report import _unique_videos, video_display_name

        for video_path, set_label in _unique_videos(results):
            if os.path.isfile(video_path):
                try:
                    _upload_file(
                        token, channel, video_path, thread_ts, display_name=video_display_name(set_label, video_path)
                    )
                except Exception as e:  # noqa: BLE001 -- one video failing must not skip the rest
                    failures.append(f"video upload of {os.path.basename(video_path)} failed: {e}")

    if failures:
        raise RuntimeError(
            f"{len(failures)} Slack notification step(s) failed after posting/uploading everything else "
            "that could be posted/uploaded: " + "; ".join(failures)
        )
