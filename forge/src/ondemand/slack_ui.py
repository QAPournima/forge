"""Block Kit for the one-suite request message."""

import json
from datetime import datetime

from ondemand.bugfix import project_for
from ondemand.catalog import (
    APPLICATIONS,
    ENVIRONMENTS,
    NOT_CONFIGURED_YET,
    PLATFORM_NAMES,
    application_label,
    applications,
    areas,
    canary_suite,
    load_catalog,
    teams,
)


def _option(text: str, value: str) -> dict:
    return {"text": {"type": "plain_text", "text": text}, "value": value}


def _input(block_id: str, label: str, element: dict, hint: str | None = None) -> dict:
    # Input blocks stack the label above a full-width field, as in the form mockup.
    block = {
        "type": "input",
        "block_id": block_id,
        "label": {"type": "plain_text", "text": label},
        "element": {**element, "action_id": block_id},
    }
    if hint:
        block["hint"] = {"type": "plain_text", "text": hint}
    return block


def _checks(block_id: str, label: str, choices: list[tuple[str, str, str | None]], checked: set[str],
            hint: str | None = None) -> dict:
    options = []
    for value, text, description in choices:
        option = _option(text, value)
        if description:
            option["description"] = {"type": "plain_text", "text": description}
        options.append(option)
    element = {"type": "checkboxes", "options": options}
    initial = [o for o in options if o["value"] in checked]
    if initial:
        element["initial_options"] = initial
    return _input(block_id, label, element, hint)


def _dropdown(block_id: str, label: str, choices: list[tuple[str, str]], selected: str,
              redraw: bool = False) -> dict:
    options = [_option(text, value) for value, text in choices]
    element = {
        "type": "static_select",
        "initial_option": next(o for o in options if o["value"] == selected),
        "options": options,
    }
    block = _input(block_id, label, element)
    if redraw:
        # Changing team or application re-draws the fields below it.
        block["dispatch_action"] = True
    return block


def _test_types(test_types: dict, selected: str) -> dict:
    groups = {}
    for type_id, spec in test_types.items():
        option = _option(_not_yet(spec["name"], bool(spec.get("runner"))), type_id)
        groups.setdefault(spec.get("group", "Fixed coverage"), []).append(option)
    element = {
        "type": "static_select",
        "initial_option": next(o for opts in groups.values() for o in opts if o["value"] == selected),
        "option_groups": [{"label": {"type": "plain_text", "text": label}, "options": opts}
                          for label, opts in groups.items()],
    }
    return _input("test_type", "Test type", element)


def _not_yet(name: str, runnable: bool) -> str:
    return name if runnable else f"{name} ({NOT_CONFIGURED_YET.lower()})"


def _environments(selected: str) -> dict:
    options = [_option(name, env_id) for env_id, name in ENVIRONMENTS.items()]
    element = {
        "type": "static_select",
        "initial_option": next(o for o in options if o["value"] == selected),
        "options": options,
    }
    return _input("environment", "Environment", element, "Production runs are not enabled yet.")


def auto_mode_field(checked: bool = False) -> dict:
    block = _checks(
        "auto_mode",
        "Auto mode",
        [("on", "Enable auto mode", "No approval stop between steps.")],
        {"on"} if checked else set(),
        "Agents run the merge request, QA, bug, fix, and retest, and remember a failed check.",
    )
    block["optional"] = True
    return block


def build_form(run_url: str | None = None, application: str | None = None,
               team: str | None = None, requester: str | None = None, auto: bool = False) -> list[dict]:
    suite = canary_suite()
    catalog = load_catalog()
    team = team if team in catalog["teams"] else suite.team_id
    team_apps = applications(catalog, team)
    application = application if application in team_apps else team_apps[0]
    team_areas = areas(catalog, team, application)
    button = {
        "type": "button",
        "style": "primary",
        "action_id": "run_tests",
        "text": {"type": "plain_text", "text": "Run Tests"},
        "value": "run",
    }
    platform_ids = APPLICATIONS[application][1]
    runnable_platforms = {p for p in platform_ids if any(a.runnable_on(p) for a in team_areas)}
    platforms = [(p, PLATFORM_NAMES[p], None if p in runnable_platforms or p == "desktop" else NOT_CONFIGURED_YET)
                 for p in platform_ids]
    checked = {p for p in runnable_platforms if p == "web"}
    app_choices = [(app, _not_yet(APPLICATIONS[app][0], any(a.runnable for a in areas(catalog, team, app))))
                   for app in team_apps]
    return [
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": ":test_tube: *Test request*"
                          + (f" for <@{requester}>" if requester else "")}],
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "Please configure your test execution."},
        },
        {"type": "divider"},
        _dropdown("application", "Application", app_choices, application, redraw=True),
        _checks("platforms", "Select platforms", platforms, checked),
        {"type": "divider"},
        _environments(suite.environment),
        _test_types(catalog["test_types"], suite.test_type),
        auto_mode_field(auto),
        {"type": "actions", "elements": [button, _cancel_button()]},
    ]


def build_validate_form(prefill: str = "", team: str | None = None, application: str | None = None,
                        platforms: list[str] | None = None, test_data: str = "", auto: bool = False) -> list[dict]:
    """The form posted for `qualityhub validate <ticket or MR>`. The test type stays AI-driven."""
    catalog = load_catalog()
    team_choices = [(team_id, name) for team_id, name, _ok in teams(catalog)]
    team = team if team in catalog["teams"] else team_choices[0][0]
    app_choices = [("auto", "Let the AI decide")]
    app_choices += [(app, APPLICATIONS[app][0]) for app in applications(catalog, team)]
    application = application if application in {value for value, _name in app_choices} else "auto"
    checked = set(platforms or ["web"])
    platform_choices = [
        ("web", "Web", None),
        ("android", "Mobile (Android app)", None),
        ("desktop", "Desktop (not configured yet)", None),
    ]
    prefix = project_for(team) or "QH"
    return [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": (
                "*Run tests*\nThe team is saved with the run, so we can see which teams ask for on-demand tests."
            )},
        },
        _dropdown("team", "Team", team_choices, team, redraw=True),
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Test type*\nTicket or MR – AI-driven\nJira project for this team: `{prefix}`"},
        },
        _text_input("refs", "MR links or ticket keys", prefill, multiline=False),
        _text_input("test_data", "Test data (optional)", test_data, multiline=True),
        _dropdown("application", "Application", app_choices, application, redraw=True),
        _checks("platforms", "Platforms", platform_choices, checked),
        _environments("staging"),
        auto_mode_field(auto),
        {"type": "actions", "elements": [{
            "type": "button",
            "style": "primary",
            "action_id": "start_validate",
            "text": {"type": "plain_text", "text": "Start the run"},
            "value": "start",
        }, _cancel_button()]},
    ]


def build_specify_form(brief: str, spec_id: int) -> list[dict]:
    """Posted in the thread for `qualityhub specify`. Start reads the auto mode checkbox."""
    shown = brief if len(brief) <= 500 else brief[:497] + "..."
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*Specification*\n{shown}"}},
        auto_mode_field(False),
        {"type": "actions", "elements": [{
            "type": "button",
            "style": "primary",
            "action_id": "specify_start",
            "text": {"type": "plain_text", "text": "Start"},
            "value": str(spec_id),
        }, _cancel_button()]},
    ]


def _text_input(block_id: str, label: str, value: str, multiline: bool) -> dict:
    element = {"type": "plain_text_input", "multiline": multiline}
    if value:
        element["initial_value"] = value[:3000]
    return _input(block_id, label, element)


def _cancel_button() -> dict:
    """Closes the form in Slack. The confirm step replaces the browser page."""
    return {
        "type": "button",
        "action_id": "close_form",
        "text": {"type": "plain_text", "text": "Cancel"},
        "confirm": {
            "title": {"type": "plain_text", "text": "Close this form?"},
            "text": {"type": "mrkdwn", "text": "No test will run from it."},
            "confirm": {"type": "plain_text", "text": "Close form"},
            "deny": {"type": "plain_text", "text": "Back"},
        },
    }


def build_cancel_offer(request, cancel_url: str) -> list[dict]:
    """Sent only to the requester, so nobody else gets a working cancel link."""
    return [
        {"type": "section", "text": {"type": "mrkdwn",
                                     "text": f"Only you can see this. To stop {request.public_id}:"}},
        {"type": "actions", "elements": [{
            "type": "button",
            "style": "danger",
            "action_id": "cancel_request_link",
            "text": {"type": "plain_text", "text": f"Cancel {request.public_id}"},
            "url": cancel_url,
        }]},
    ]


def build_closed(requester: str | None) -> list[dict]:
    """Replaces a form that was cancelled before any run started."""
    return [
        {"type": "context", "elements": [{"type": "mrkdwn", "text": ":test_tube: Test request"
                                          + (f" for <@{requester}>" if requester else "")}]},
        {"type": "section", "text": {"type": "mrkdwn", "text": ":heavy_multiplication_x: Form closed. No test was run."}},
    ]


def status_label(status: str) -> str:
    return {
        "queued": "Queued",
        "running": "Running",
        "passed": "Passed",
        "failed": "Failed",
        "partially_passed": "Partially Passed",
        "cancelled": "Cancelled",
        "cancelling": "Cancelling…",
        "skipped": "Skipped",
        "not_configured": "Not Configured",
    }.get(status, status)


_EMOJI = {
    "queued": ":hourglass_flowing_sand:",
    "running": ":large_blue_circle:",
    "passed": ":large_green_circle:",
    "failed": ":red_circle:",
    "partially_passed": ":large_orange_circle:",
    "cancelled": ":white_circle:",
    "cancelling": ":white_circle:",
    "skipped": ":white_circle:",
    "not_configured": ":white_circle:",
}
_ACTIVE = {"queued", "running"}


def status_badge(status: str) -> str:
    return f"{_EMOJI.get(status, '')} {status_label(status)}".strip()


def build_plan_card(text: str) -> list[dict]:
    return [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]


def build_summary(request, jobs, queue_position: int | None = None, progress: dict | None = None) -> list[dict]:
    """Parent-message blocks. Uses only this request's actual status; progress maps a job id to its live counts."""
    suite = canary_suite()
    app_name = application_label(getattr(request, "application", None))
    platforms = ", ".join(job.platform.title() for job in jobs)
    # GitLab can take a minute to stop a run; show it as cancelling meanwhile.
    stopping = request.status == "running" and any(_stopping(job) for job in jobs)
    plan_line = f"{request.plan_note}\n" if getattr(request, "plan_note", None) else ""
    test_type = suite.test_type_name
    if getattr(request, "plan_ticket", None):
        test_type = f"{request.plan_ticket.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')} validation"
    shown = "cancelling" if stopping else request.status
    blocks = [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"{plan_line}*{request.public_id}* · {status_badge(shown)}\n"
                    f"*{app_name} – {test_type}*\n"
                    f"Requested by <@{request.requester}>"
                ),
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"• Application: {app_name}\n"
                    f"• Platforms: {platforms}\n"
                    f"• Coverage: {suite.area_name}\n"
                    f"• Environment: {suite.environment_name}"
                ),
            },
        },
    ]
    lines = []
    if request.status == "queued" and queue_position:
        lines.append(f":clock3: *Queue position: {queue_position}*\nWaiting for a free web runner.")
    for job in jobs:
        counts = progress.get(job.id) if progress and job.status == "running" and not _stopping(job) else None
        line = f"*{job.platform.title()}* — {status_badge('cancelling' if _stopping(job) else job.status)}"
        if not counts and job.status == "cancelled":
            counts = _cancelled_counts(job)
        if counts:
            line += " · " + progress_line(counts)
        links = []
        finished = request.status not in _ACTIVE
        report_is_page = bool(job.report_url) and not _live_page(job.report_url)
        if job.report_url:
            links.append(f"<{job.report_url}|{_summary_report_label(job.report_url, finished)}>")
        if job.pipeline_url:
            if not (finished and report_is_page and "/status/" in job.pipeline_url):
                links.append(f"<{job.pipeline_url}|{_run_label(job.pipeline_url, finished)}>")
            if "/status/" in job.pipeline_url:
                links.append(f"<{_log_url(job.pipeline_url)}|Logs>")
        if links:
            line += " · " + " · ".join(links)
        if counts and progress_detail(counts):
            line += "\n" + progress_detail(counts)
        lines.append(line)
        if job.failure_reason and job.status == "failed":
            lines.append(job.failure_reason)
    blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(lines)}})
    if request.status in _ACTIVE and not stopping:
        blocks.append({
            "type": "actions",
            "elements": [{
                "type": "button",
                "style": "danger",
                "action_id": "cancel_request",
                "text": {"type": "plain_text", "text": "Cancel request"},
                "value": request.public_id,
            }],
        })
    return blocks


def _live_page(url: str) -> bool:
    """QualityHub's own /r/ page stands in for a report a hard-cancelled run never got."""
    return "/r/QH-" in url


def _summary_report_label(url: str, finished: bool) -> str:
    return "Report"


def _cancelled_counts(job) -> dict | None:
    """What a cancelled run finished, from its stored result."""
    try:
        result = json.loads(job.result_json or "{}")
    except ValueError:
        return None
    if not result.get("total"):
        return None
    done = result.get("passed", 0) + result.get("failed", 0) + result.get("skipped", 0)
    return {"done": done, "total": result["total"], "passed": result.get("passed", 0),
            "failed": result.get("failed", 0), "skipped": result.get("skipped", 0)}


def progress_line(counts: dict) -> str:
    return (f"{counts['done']}/{counts['total']} done · {counts['passed']} passed · "
            f"{counts['failed']} failed · {counts['skipped']} skipped")


_LAST_ICON = {"passed": "✅", "failed": "❌", "skipped": "⏭️"}


def progress_detail(counts: dict) -> str:
    """'Last: ✅ Send SMS · updated 1:42 pm', so people see the card moving test by test."""
    parts = []
    if counts.get("last"):
        parts.append(f"Last: {_LAST_ICON.get(counts['last']['status'], '')} {counts['last']['name']}")
    if counts.get("updated"):
        parts.append(f"updated {counts['updated']}")
    return " · ".join(parts)


def _stopping(job) -> bool:
    return job.status == "running" and bool(getattr(job, "cancel_requested_at", None))


def _log_url(status_url: str) -> str:
    return status_url.replace("/status/", "/runs/") + "/pytest.log"


def _run_label(url: str, finished: bool = False) -> str:
    # Local runs link to their status page, older ones to pytest.log.
    if "/status/" in url:
        return "Report" if finished else "Live progress"
    return "Log" if url.endswith("/pytest.log") else "Pipeline"


def _report_label(request, report_url: str) -> str:
    if getattr(request, "plan_job_id", None):
        return "View test plan & results"
    if _live_page(report_url):
        return "View results"
    path = report_url.rstrip("/")
    parts = path.split("/")
    if "/runs/" in path and path.endswith("/report/index.html"):
        return "Report"
    if len(parts) >= 2 and parts[-2] == "report" and parts[-1].isdigit():
        return "Report"
    return "View detailed report"


def _result_platform(job, request) -> str:
    """The one job this reply is about. A caller with no job keeps the web line."""
    platform = getattr(job, "platform", None) if job is not None else None
    if not platform:
        platforms = getattr(request, "platforms", None) or ()
        platform = platforms[0] if len(platforms) == 1 else "web"
    name = PLATFORM_NAMES.get(platform, "")
    return name.split(" ", 1)[-1] if name else str(platform).title()


def format_result(request, result, pipeline_url: str | None = None, job=None) -> str:
    """Final thread reply. Counts come from the canary's own index.json.

    A terminal parent is badged from the request, so a passed job that closes a failed sibling
    says Partially Passed. The platform line names the job that just finished.
    """
    parent = getattr(request, "status", None)
    shown = parent if parent not in (None, "queued", "running") else result.status
    lines = [
        f"<@{request.requester}> Your on-demand test execution {request.public_id} has finished: "
        f"{status_badge(shown)}",
    ]
    validate = getattr(request, "plan_job_id", None)
    not_run = f" · {len(request.not_run)} not run" if validate and request.not_run else ""
    scenarios = getattr(result, "scenarios", None)
    if validate and scenarios:
        lines.append(f"*{scenarios['passed']} passed · {scenarios['failed']} failed · {scenarios['skipped']} skipped* "
                     f"(of {scenarios['total']} scenarios)")
    elif result.total:
        if validate:
            unit = "automated tests" if getattr(result, "by_test", False) else "results"
            of = f"(of {result.total} {unit}){not_run}"
        else:
            of = f"(of {result.total})"
        lines.append(f"*{result.passed} passed · {result.failed} failed · {result.skipped} skipped* {of}")
    elif not_run:
        lines.append(f"No automated test finished{not_run}")
    if result.categories:
        rows = [f"{'Area':<14}{'Passed':>7}{'Failed':>7}{'Skipped':>8}"]
        for name, counts in sorted(result.categories.items()):
            label = name.title() if name.islower() else name  # index.json areas are lowercase, log areas are not
            rows.append(f"{label:<14}{counts.get('passed', 0):>7}"
                        f"{counts.get('failed', 0):>7}{counts.get('skipped', 0):>8}")
        lines.append("```" + "\n".join(rows) + "```")
    if result.reason:
        lines.append(result.reason)
    lines += [f"❌ {f['name']}: {f['reason']}" if f.get("reason") else f"❌ {f['name']}"
              for f in (getattr(result, "failures", None) or [])[:10]]
    details = [f"*Platform:* {_result_platform(job, request)}", f"*Environment:* {canary_suite().environment_name}"]
    if result.duration_seconds:
        details.append(f"*Duration:* {round(result.duration_seconds / 60)} min")
    lines.append(" · ".join(details))
    links = []
    if result.report_url:
        links.append(f"<{result.report_url}|{_report_label(request, result.report_url)}>")
    if result.job_url:
        links.append(f"<{result.job_url}|View logs>")
    if pipeline_url and pipeline_url != result.job_url and not (
            result.report_url and "/status/" in pipeline_url and not _live_page(result.report_url)):
        links.append(f"<{pipeline_url}|{_run_label(pipeline_url, finished=True)}>")
    if links:
        lines.append(" · ".join(links))
    return "\n".join(lines)


def with_run_links(text: str, public_id: str, public_url: str | None) -> str:
    """Add the stored test run page and the Quality Center tab to a finished run reply."""
    value = str(text or "")
    if f"{public_id} has finished" not in value:
        return value
    base = (public_url or "").rstrip("/")
    run = f"{base}/r/{public_id}" if base else f"/r/{public_id}"
    quality = f"{base}/workspace/qa" if base else "/workspace/qa"
    extra = []
    if f"/r/{public_id}" not in value:
        extra.append(f"<{run}|Test run>")
    if "/workspace/qa" not in value:
        extra.append(f"<{quality}|Quality Center>")
    if not extra:
        return value
    return value.rstrip() + "\n" + " · ".join(extra)


def build_following(followed, follower: str, progress_url: str | None) -> list[dict]:
    """Replaces a duplicate form once its person chose to be notified about the existing run."""
    suite = canary_suite()
    thread = f"<{followed.permalink}|its thread>" if followed.permalink else "its thread"
    blocks = [
        {"type": "context", "elements": [{"type": "mrkdwn", "text": f":test_tube: Test request for <@{follower}>"}]},
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f":bell: *Following {followed.public_id}* · {status_badge(followed.status)}\n"
                    f"*{application_label(getattr(followed, 'application', None))} – {suite.test_type_name}* was already requested by "
                    f"<@{followed.requester}>, so no new run was started.\n"
                    f"<@{follower}> will be mentioned in {thread} when it ends."
                ),
            },
        },
    ]
    if progress_url:
        blocks.append({"type": "actions", "elements": [{
            "type": "button",
            "text": {"type": "plain_text", "text": "Live progress"},
            "url": progress_url,
        }]})
    return blocks


def clock(iso: str | None) -> str:
    if not iso:
        return "earlier"
    return datetime.fromisoformat(iso).astimezone().strftime("%-I:%M %p").lower()


def duplicate_text(same, user_id: str) -> str:
    suite = canary_suite()
    name = f"{application_label(getattr(same, 'application', None))} – {suite.test_type_name}"
    if same.status in _ACTIVE:
        when = f"started {clock(same.started_at)}" if same.started_at else "waiting in the queue"
        return (f"<@{user_id}> {name} is already {same.status} as *{same.public_id}* "
                f"(requested by <@{same.requester}>, {when}).")
    return f"<@{user_id}> {name} finished {clock(same.finished_at)} as *{same.public_id}*: {status_badge(same.status)}."


def duplicate_choices(same, links: dict) -> list[tuple[str, str]]:
    active = same.status in _ACTIVE
    choices = [("Live progress" if active else "Report", links["progress"])]
    if active:
        choices.append(("Notify me when it ends", links["notify"]))
    return choices + [("Run anyway", links["run_anyway"])]


def build_duplicate(same, user_id: str, links: dict | None, selection: dict | None = None) -> list[dict]:
    """Replaces the form when the same request is already running, queued or recently finished."""
    blocks = [
        {"type": "context", "elements": [{"type": "mrkdwn", "text": f":test_tube: Test request for <@{user_id}>"}]},
        {"type": "section", "text": {"type": "mrkdwn", "text": duplicate_text(same, user_id)}},
    ]
    if links:
        elements = []
        for label, url in duplicate_choices(same, links):
            if label == "Run anyway":
                elements.append({
                    "type": "button",
                    "action_id": "run_anyway",
                    "text": {"type": "plain_text", "text": "Run anyway"},
                    "value": json.dumps(selection or _repeat_selection()),
                })
            else:
                elements.append({"type": "button", "text": {"type": "plain_text", "text": label}, "url": url})
        blocks.append({"type": "actions", "elements": elements})
    return blocks


def _repeat_selection() -> dict:
    suite = canary_suite()
    return {
        "team": suite.team_id,
        "application": suite.application_id,
        "platforms": [suite.platform],
        "environment": suite.environment,
        "test_type": suite.test_type,
    }


def summary_text(request) -> str:
    return f"{request.public_id} — {status_label(request.status)}"
