"""Request lifecycle for the Frontend Test proof of concept."""

import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ondemand.catalog import agent_limit, stage_workers
from ondemand.pipeline import Pipeline
from ondemand.catalog import (
    APPLICATIONS,
    application_label,
    load_catalog,
    MAX_TRANSIENT_FAILURES,
    QA_POOL_LIMIT,
    REVIEW_CHANNEL_ID,
    WEB_POOL_LIMIT,
    canary_suite,
)
from ondemand import ai_rules
from ondemand.gitlab import GitLabError
from ondemand.mobile_gate import PHONE_POOL, gate_form
from ondemand.phone import FakePhone
from ondemand.plan_report import _file
from ondemand.progress import plan_info
from ondemand.runners import GitLabRunner, RunnerError, _run_title
from ondemand import bugfix, develop, specify, support
from ondemand.saved_tests import record as record_saved
from ondemand.develop import TRIGGER as DEVELOP
from ondemand.specify import TRIGGER as SPECIFY
from ondemand.support import TRIGGER as SUPPORT
from ondemand.validate import TRIGGER as VALIDATE, Validator, _esc
from ondemand.slack_ui import (build_cancel_offer, build_closed, build_duplicate, build_following, build_form, build_specify_form, build_summary, build_validate_form, clock as _clock,
                               duplicate_choices, duplicate_text, format_result, status_label, summary_text,
                               with_run_links)

def _repo_name(url: str) -> str:
    parts = [part for part in url.split("/") if part]
    if "github.com" in parts:
        index = parts.index("github.com")
        if len(parts) > index + 2:
            return f"{parts[index + 1]}/{parts[index + 2]}"
    return ""


def _auto_flag(auto) -> str | None:
    if auto == "retest":
        return "retest"
    return "1" if auto else None


log = logging.getLogger("ondemand")
PROGRESS_SECONDS = 20
STOP_SECONDS = 600  # how long a run asked to stop may take to finish its current test
_CLOSED = "This form was closed. Post `qualityhub` again for a new one."
_DOT = {"passed": "🟢", "failed": "🔴", "running": "🔵", "queued": "🟡", "cancelled": "⚫"}

_IN_PROGRESS = {"created", "waiting_for_resource", "preparing", "pending", "running", "manual", "scheduled"}
# A leading "/" only reaches us with a space before it; Slack treats "/x" as a command.
_TRIGGER = re.compile(r"^\s*/?qualityhub\s*$", re.IGNORECASE)
_STOP_FIX = re.compile(r"^\s*stop\s+(?:dev\s+workflow|developer\s+task|AI_CDO)\s*$", re.IGNORECASE)
_TRANSIENT = {429, 500, 502, 503, 504}


def _develop_summary(ticket: str) -> str:
    try:
        from ondemand.demo_sources import read as read_demo
        found = read_demo(ticket) or {}
    except Exception:
        return ticket
    item = found.get("ticket") or {}
    return str(item.get("summary") or ticket)


def _dummy_slack_token(token: str) -> bool:
    value = (token or "").strip().lower()
    return (not value) or value.startswith("dummy") or value in {"changeme", "xoxb-test", "xoxb-dummy"}


def _looks_like_slack_id(value: str) -> bool:
    text = (value or "").strip()
    return len(text) > 1 and text[0] in {"U", "W"} and text[1:].isalnum()


def _person_name(service, requester: str = "", channel: str = "") -> str:
    """Return a stored name or email. Do not invent a name or return a Slack user id."""
    requester = str(requester or "").strip()
    if "@" in requester:
        with service.store._lock:
            row = service.store.conn.execute(
                "SELECT name, email FROM users WHERE email = ?",
                (requester.lower(),),
            ).fetchone()
        if row:
            return (row["name"] or "").strip() or row["email"]
        return requester
    if requester:
        with service.store._lock:
            row = service.store.conn.execute(
                "SELECT name, email FROM users WHERE email = ? OR name = ?",
                (requester, requester),
            ).fetchone()
        if row:
            return (row["name"] or "").strip() or row["email"]
    slack = getattr(service, "slack", None)
    primary = getattr(slack, "primary", slack)
    token = str(getattr(primary, "token", "") or "")
    if _looks_like_slack_id(requester) and slack is not None and token and not _dummy_slack_token(token):
        lookup = getattr(slack, "user_label", None) or getattr(primary, "user_label", None)
        if lookup is None:
            return ""
        try:
            found = str(lookup(requester) or "").strip()
        except Exception:
            return ""
        if found and found != requester and not _looks_like_slack_id(found):
            return found
    return ""


def _review_step(status: str) -> str:
    return {"review_findings": "findings", "review_fix": "fix"}.get(status, "mr")


def _review_status(status: str) -> str:
    """A note wait belongs to the review step that asked for it."""
    return {note: review for review, note in bugfix.NOTE_STATUSES.items()}.get(status, status)


def _seen_after(ts: str | None, previous: str | None) -> str:
    try:
        float(ts or "")
        candidate = ts or "0"
    except (TypeError, ValueError):
        candidate = f"{time.time():.6f}"
    return max(candidate, previous or "0", key=float)

NOT_CONFIGURED = (
    "That selection is not configured. This proof of concept runs the Frontend Test on Web only."
)


@dataclass
class RunResult:
    public_id: str | None = None
    status: str | None = None
    error: str | None = None
    duplicate: bool = False


class Service:
    def __init__(self, store, gitlab, slack, channel: str = REVIEW_CHANNEL_ID, runner=None,
                 public_url: str = "", reports_dir: str | None = None):
        self.store = store
        self.gitlab = gitlab
        self.slack = slack
        self.phone = FakePhone(None)
        self.channel = channel
        self.suite = canary_suite()
        self._last_seen = None
        self.runner = runner or GitLabRunner(gitlab, self.suite, names=getattr(slack, "user_name", None))
        self.phone_runner = None
        self.validator = Validator(store, gitlab, slack, self.suite, self.phone)
        self.validator.start_run = self.start_validate_run
        if getattr(self.runner, "supports_validate", False) and getattr(self.runner, "local_plan", None):
            self.validator.plan_locally = self.runner.local_plan
            self.validator.saved_dir = getattr(self.runner, "saved_dir", None)
        self.public_url = public_url.rstrip("/")
        self.reports_dir = reports_dir
        self.cancel_link = None  # cancel_link(request) -> signed cancel url, sent only to the requester
        self._progress = {}  # job id -> latest test counts shown on the card
        self._progress_at = {}  # job id -> when the counts were last read
        self._launching: set[int] = set()
        self.pipeline = Pipeline(self, drain_on_dispatch=True)

    @property
    def phone(self):
        return self._phone

    @phone.setter
    def phone(self, detector):
        self._phone = detector
        validator = getattr(self, "validator", None)
        if validator is not None:
            validator.phone = detector

    def page_url(self, request) -> str | None:
        """QualityHub's own page for a request: live progress, then the report."""
        return f"{self.public_url}/r/{request.public_id}" if self.public_url else None

    def progress_url(self, request) -> str | None:
        """QualityHub's live page while a run goes, then the GitLab report."""
        job = self.store.jobs(request.id)[0]
        if request.status not in ("queued", "running") and job.report_url:
            return job.report_url
        return self.page_url(request) or job.pipeline_url

    def current_source(self, channel: str = "") -> str:
        stored = str(getattr(self, "run_source", "") or "").strip().lower()
        if stored in {"slack", "ide", "terminal", "workspace"}:
            return stored
        text = str(channel or "")
        if text.startswith("WORKSPACE"):
            return "workspace"
        if text and text != "IDE":
            return "slack"
        return ""

    def current_requester_name(self, requester: str = "", channel: str = "") -> str:
        stored = str(getattr(self, "run_requester_name", "") or "").strip()
        if stored:
            return stored
        return _person_name(self, requester, channel)

    def remember_requester(self, table: str, row_id: int, requester: str = "", channel: str = "") -> None:
        name = self.current_requester_name(requester, channel)
        if name:
            self.store.set_requester_name(table, row_id, name)

    def post_form(self, link_for=None, requester: str | None = None, channel: str | None = None) -> str:
        """link_for(ts) builds a start link; the link needs the form's own ts, so it is added after posting."""
        channel = channel or self.channel
        ts = self.slack.post_message(channel, "Please configure your test execution.",
                                     build_form(requester=requester))
        if requester:
            self.store.add_form(channel, ts, requester, self.current_source(channel))
        if link_for:
            self.slack.update_message(
                channel, ts, "Please configure your test execution.",
                build_form(link_for(ts), requester=requester),
            )
        return ts

    def watch_channel(self, link_for=None) -> None:
        """Posts a form for each new 'qualityhub' message. Slack slash commands need app admin, so a keyword stands in."""
        self._refresh_company_slack()
        for channel in self._watch_channels():
            if not self._watch_one(channel, link_for):
                return
        self.read_reviews()

    def _refresh_company_slack(self) -> None:
        """Use a connected company Slack bot when one is stored. Dummy tokens stay unused."""
        if os.environ.get("FORGE_OVERLAY_INTEGRATIONS") != "1":
            return
        try:
            from ondemand.integrations import overlay_runtime_env
            token = overlay_runtime_env(store=self.store).get("SLACK_BOT_TOKEN", "")
        except Exception:
            return
        client = getattr(self.slack, "primary", self.slack)
        if token and hasattr(client, "token"):
            client.token = token

    def _watch_channels(self) -> list[str]:
        channels = []
        lookup = getattr(self.slack, "member_channels", None)
        if lookup:
            try:
                channels = [channel for channel in lookup() or [] if channel]
                self._channel_list_error = False
            except Exception as exc:
                if not getattr(self, "_channel_list_error", False):
                    log.warning("could not list Slack channels for this bot: %s", exc)
                    self._channel_list_error = True
        if self.channel and self.channel not in channels:
            channels.append(self.channel)
        return channels or [self.channel]

    def _watch_one(self, channel: str, link_for=None) -> bool:
        last_seen = self.store.watch_cursor(channel)
        if channel == self.channel and self._last_seen:
            last_seen = self._last_seen
        if last_seen is None:
            self._advance(channel, f"{time.time():.6f}")
            return True
        for message in self.slack.history(channel, last_seen):
            if not (message.get("bot_id") or message.get("subtype")) and _STOP_FIX.match(message.get("text", "")):
                self.stop_cdo_fix(message.get("user") or "", message["ts"], channel)
                self._advance(channel, message["ts"])
                continue
            specified = SPECIFY.match(message.get("text", ""))
            developed = DEVELOP.match(message.get("text", ""))
            supported = SUPPORT.match(message.get("text", ""))
            validate = VALIDATE.match(message.get("text", ""))
            if not (message.get("bot_id") or message.get("subtype")) and supported:
                try:
                    self.begin_support(channel, message, supported.group(1))
                except Exception:
                    log.exception("could not start a support replay for %s", message["ts"])
            elif not (message.get("bot_id") or message.get("subtype")) and specified:
                try:
                    self.begin_specify(channel, message, specified.group(1))
                except Exception:
                    log.exception("could not start a specification for %s", message["ts"])
            elif not (message.get("bot_id") or message.get("subtype")) and developed:
                try:
                    self.begin_develop(channel, message, developed.group(1))
                except Exception:
                    log.exception("could not start development for %s", message["ts"])
            elif not (message.get("bot_id") or message.get("subtype")) and validate:
                try:
                    self.validator.start(channel, message, validate.group(1))
                except Exception:
                    # Not retried: the pipeline may already exist, and a second one is a second AI call.
                    log.exception("could not start a plan for %s", message["ts"])
            elif not (message.get("bot_id") or message.get("subtype")) and _TRIGGER.match(message.get("text", "")):
                try:
                    self.slack.add_reaction(channel, message["ts"], "eyes")
                except Exception:
                    log.exception("could not react to %s", message["ts"])
                try:
                    self.post_form(link_for, requester=message["user"], channel=channel)
                except Exception:
                    # Not marked as seen, so the next round tries this message again.
                    log.exception("could not post a form for %s", message["ts"])
                    return False
            self._advance(channel, message["ts"])
        return True

    def _advance(self, channel: str, ts: str) -> None:
        if channel == self.channel:
            self._last_seen = max(self._last_seen or ts, ts, key=float)
            ts = self._last_seen
        self.store.set_watch_cursor(channel, ts)

    def redraw_form(self, channel: str, message_ts: str, team: str | None, application: str | None,
                    run_url: str | None, auto: list[str] | None = None) -> None:
        if self.store.form_closed(channel, message_ts):
            return
        self.slack.update_message(channel, message_ts, "Please configure your test execution.",
                                  build_form(run_url, application, team, auto="on" in (auto or [])))
        # Closed while the redraw was on its way: put the closed card back.
        if self.store.form_closed(channel, message_ts):
            self.slack.update_message(channel, message_ts, "Test request closed",
                                      build_closed(self.store.form_requester(channel, message_ts)))

    def redraw_validate_form(self, channel: str, message_ts: str, team: str | None, application: str | None,
                             refs: str, test_data: str, platforms: list[str], auto: list[str] | None = None) -> None:
        self.slack.update_message(
            channel, message_ts, "Run tests",
            build_validate_form(refs, team, application, platforms, test_data, auto="on" in (auto or [])),
        )

    def close_form(self, channel: str, message_ts: str) -> str | None:
        """Cancel on a form nobody ran. Returns an error when a run already started from it."""
        draft = self.store.validate_form(channel, message_ts)
        pending = self.store.specification_by_review(message_ts)
        if pending and pending["status"] == "choose":
            self.store.update_specification(pending["id"], status="skipped")
            try:
                self.slack.update_message(channel, message_ts, "Specification closed",
                                          build_closed(pending["requester"]))
            except Exception:
                log.exception("closed specification %s not updated in Slack", message_ts)
                return "The form is closed, but Slack was not updated. Click Cancel again."
            return None
        started = self.store.close_form(channel, message_ts)
        if started:
            return f"{started.public_id} already started; use Cancel request on its card instead."
        if draft:
            self.store.drop_validate_form(channel, message_ts)
        requester = (draft or {}).get("requester") or self.store.form_requester(channel, message_ts)
        try:
            self.slack.update_message(channel, message_ts, "Test request closed", build_closed(requester))
        except Exception:
            log.exception("closed form %s not updated in Slack", message_ts)
            return "The form is closed, but Slack was not updated. Click Cancel again."
        return None

    def run_from_form(self, user_id: str, channel: str, message_ts: str, selection: dict,
                      force: bool = False, links=None) -> RunResult:
        """links(message_ts, request) gives the signed Live progress / Notify me / Run anyway urls."""
        if not channel:
            return RunResult(error="This form has no Slack channel.")
        existing = self.store.by_form(channel, message_ts)
        if existing:
            return RunResult(existing.public_id, existing.status)
        if self.store.form_closed(channel, message_ts):
            return RunResult(error=_CLOSED)
        error = self._validate(selection)
        if error:
            return RunResult(error=error)
        gate = gate_form(selection["application"], selection["platforms"], self.phone.connected())
        if gate.kind == "refuse":
            return RunResult(error=gate.message)
        if not any(job.status == "queued" for job in gate.jobs):
            return RunResult(error=NOT_CONFIGURED)
        if not force:
            same = self._recent_same_request([job.platform for job in gate.jobs], selection["application"])
            if same:
                self._show_duplicate(user_id, channel, message_ts, same,
                                     links(message_ts, same) if links else None, selection)
                return RunResult(same.public_id, same.status, duplicate=True)

        permalink = self.slack.permalink(channel, message_ts)
        request = self.store.create(user_id, channel, message_ts, permalink, self.suite, jobs=gate.jobs,
                                     application=selection["application"],
                                     auto_mode="1" if selection.get("auto") else None,
                                     source=self.store.form_source(channel, message_ts) or self.current_source(channel))
        if request is None:
            return RunResult(error=_CLOSED)
        self.remember_requester("requests", request.id, user_id, channel)
        job = self.store.jobs(request.id)[0]
        position = self.store.queue_position(job.id, job.pool)
        status_url = getattr(self.runner, "status_url", None)
        page = status_url(job.id) if status_url else None
        progress = f" <{page}|Live progress>" if page else ""
        auto_line = " Auto mode is on." if request.auto_mode else ""
        self.slack.reply(
            channel,
            message_ts,
            f"{request.public_id} accepted and queued. Position {position}. "
            f"Up to {QA_POOL_LIMIT} QA sessions run at once.{auto_line}{progress}",
        )
        self._offer_cancel(request)
        self._queue_request_stage(request)
        self.dispatch()
        request = self.store.get(request.id)
        self._refresh(request)
        return RunResult(request.public_id, request.status)

    def start_validate_from_form(self, user_id: str, channel: str, message_ts: str, selection: dict) -> str | None:
        draft = self.store.validate_form(channel, message_ts)
        if draft is None:
            return "This form has expired."
        if draft["requester"] != user_id:
            return f"Only <@{draft['requester']}> can start this run."
        refs = (selection.get("refs") or "").strip()
        if not refs:
            return "Add a ticket key or a merge request link."
        data = (selection.get("test_data") or "").strip()
        text = f"{refs}\ndata: {data}" if data else refs
        team = selection.get("team") or self.suite.team_id
        application = selection.get("application") or "auto"
        platforms = selection.get("platforms") or ["web"]
        runnable = [platform for platform in platforms if platform != "desktop"]
        if not runnable:
            return "Desktop is not configured yet. Choose Web or Mobile to start."
        from ondemand.validate_plan import sketch
        preview = sketch(text, team, application, getattr(self.validator, "saved_dir", None))
        app = ((preview.get("plan") or {}).get("triage") or {}).get("app") or "storefront"
        from ondemand.mobile_gate import gate_form
        gate = gate_form(app, runnable, self.validator.phone.connected())
        if gate.kind == "refuse":
            return gate.message
        if gate.kind == "skip":
            return gate.message
        jobs = tuple(job for job in gate.jobs if job.status == "queued")
        if not jobs:
            return "Desktop is not configured yet. Choose Web or Mobile to start."
        return self.validator.start_from_form(
            channel, user_id, message_ts, draft["source_ts"], text, team, application, jobs,
            auto=bool(selection.get("auto")),
        )

    def start_validate_run(self, plan: dict, result: dict, job: dict, card_ts: str, jobs=None, team: str | None = None) -> None:
        """Matched catalog tests run at once as a normal queued request; the planning reply becomes its card."""
        if not getattr(self.runner, "supports_validate", False):
            self.validator.say_not_run(plan, result, job, "validate runs need the GitLab runner, nothing ran.")
            return
        scenarios = [s for s in (result.get("plan") or {}).get("scenarios") or [] if isinstance(s, dict)]
        ai = ai_rules.ai_rows(scenarios)
        parts = (ai_rules.split_ai_rows(ai) if len(ai) > 1 and ai_rules.needs_split(len(result["tests"]), len(ai))
                 else None)  # two runs only when each part has AI rows
        note = (f"Planned {len(scenarios)} scenarios for {_esc(result.get('ticket'))} · "
                f"{len(result['tests'])} automated tests")
        if ai:
            note += f" · {len(ai)} AI-written" + (" (two runs)" if parts else "")
        note = "\n".join([note, *(_esc(line) for line in ai_rules.limit_lines(scenarios))])
        permalink = self.slack.permalink(plan["slack_channel"], plan["message_ts"])
        ran = {_file(t) for t in result["tests"]}
        not_run = tuple(
            ai_rules.limit_lines([s])[0] if isinstance(s.get("limit"), dict) else str(s.get("title") or "Untitled scenario")
            for s in scenarios
            if isinstance(s.get("limit"), dict) or not (ai_rules.is_ai_row(s) or (s.get("test") and _file(s["test"]) in ran)))

        def shown(rows):
            return tuple({"id": str(r.get("id") or ""), "title": str(r.get("title") or "Untitled scenario"),
                          "priority": str(r.get("priority") or "P3")} for r in rows)

        app = ((result.get("plan") or {}).get("triage") or {}).get("app")
        request = self.store.create(plan["requester"], plan["slack_channel"], card_ts, permalink, self.suite,
                                    thread_ts=plan["message_ts"], tests=tuple(result["tests"]),
                                    application=app if app in APPLICATIONS else None,
                                    team=team or ((result.get("plan") or {}).get("team")),
                                    jobs=jobs,
                                    plan_job_id=job["id"], plan_note=note, plan_ticket=str(result.get("ticket") or ""),
                                    plan_scenarios=len(scenarios), not_run=not_run,
                                    ai_rows=shown(parts[0] if parts else ai), ai_part=1 if parts else None,
                                    auto_mode=_auto_flag(plan.get("auto")),
                                    source=plan.get("source") or self.current_source(plan.get("slack_channel") or ""))
        if request is None or request.status != "queued":
            return  # a retry of a plan that already started
        self.remember_requester("requests", request.id, plan["requester"], plan.get("slack_channel") or "")
        log.info("plan %s queued %s with %d tests", plan["id"], request.public_id, len(result["tests"]))
        self._queue_request_stage(request)
        self._offer_cancel(request)
        if request.auto_mode == "1" and request.ai_part != 2:
            self.slack.reply(
                plan["slack_channel"], plan["message_ts"],
                f"{request.public_id} is in auto mode. A failed check continues to the fix and one retest.",
            )
        if parts:  # the second run has no card of its own: it speaks in the same thread
            second = self.store.create(plan["requester"], plan["slack_channel"], f"{card_ts}#part2", permalink, self.suite,
                                       thread_ts=plan["message_ts"], plan_job_id=job["id"], plan_note=note,
                                       plan_ticket=str(result.get("ticket") or ""), plan_scenarios=len(scenarios),
                                       ai_rows=shown(parts[1]), ai_part=2,
                                       auto_mode=_auto_flag(plan.get("auto")),
                                       source=plan.get("source") or self.current_source(plan.get("slack_channel") or ""))
            if second is not None:
                self.remember_requester("requests", second.id, plan["requester"], plan.get("slack_channel") or "")
                self._queue_request_stage(second)
                self._offer_cancel(second)
        self.dispatch()
        self._refresh_quietly(self.store.get(request.id))

    def _count_by_test(self, job, result, tests: tuple = ()) -> None:
        """A validate run counts automated tests (files), not the results a file records."""
        file_counts = getattr(self.runner, "file_counts", None)
        if not file_counts or result.status == "cancelled" or not result.total:
            return
        try:
            counts = file_counts(job.pipeline_id, tests)
        except Exception:
            log.warning("job %s per-test counts not read", job.id, exc_info=True)
            return
        if counts:
            result.total, result.passed, result.failed, result.skipped = (
                counts["total"], counts["passed"], counts["failed"], counts["skipped"])
            result.by_test = True

    def _combined_reply(self, request, result) -> None:
        """Part 2 of a split validate adds one line over both runs' scenario counts."""
        first = self.store.part_one(request.thread_ts, request.plan_job_id) if request.thread_ts else None
        try:
            before = json.loads(self.store.jobs(first.id)[0].result_json or "{}").get("scenarios") if first else None
        except ValueError:
            before = None
        after = getattr(result, "scenarios", None)
        if not (before and after):
            return
        total = {k: before[k] + after[k] for k in ("total", "passed", "failed", "skipped")}
        self.slack.reply(request.slack_channel, request.reply_ts,
                         f"<@{request.requester}> *{total['passed']} passed · {total['failed']} failed · "
                         f"{total['skipped']} skipped* (of {total['total']} scenarios, both parts)")

    def _count_scenarios(self, job, result) -> None:
        """With AI-written rows the final count is over every planned scenario (the plan page wrote it)."""
        scenario_counts = getattr(self.runner, "scenario_counts", None)
        if not scenario_counts or result.status == "cancelled":
            return
        try:
            counts = scenario_counts(job.pipeline_id)
        except Exception:
            log.warning("job %s scenario counts not read", job.id, exc_info=True)
            return
        if not counts:
            return
        result.scenarios = counts
        if counts["failed"]:
            result.status = "failed"
        elif counts["passed"] and result.status == "skipped":
            result.status = "passed"

    def _saved_and_bug(self, request, result) -> None:
        """A validate run keeps passing AI tests and, on a failure, offers the bug hand-off."""
        if not request.plan_job_id:
            return
        saved_dir = getattr(self.runner, "saved_dir", None)
        if saved_dir and request.ai_rows:
            try:
                count = record_saved(saved_dir, request.application, request.ai_rows, result.status == "passed")
            except Exception:
                log.exception("request %s saved tests not written", request.public_id)
                count = 0
            if count and result.status == "passed":
                self.slack.reply(
                    request.slack_channel, request.reply_ts,
                    f"Saved {count} AI-found tests for review in {request.application}/.",
                )
        if result.status == "failed":
            details = bugfix.describe_bug(result)
            if request.auto_mode:
                self.continue_auto(request, details)
            else:
                self.offer_bug(request, details)
        elif result.status == "passed":
            self._sign_off_prd(request, passed=True)

    def offer_bug(self, request, details: str = "a check failed") -> None:
        bug = self.store.add_bug(request.id, request.requester)
        self.remember_requester("bugs", bug["id"], request.requester, request.slack_channel)
        self.store.update_bug(bug["id"], details=details)
        has_jira = bugfix.project_for(request.team) is not None
        try:
            self.slack.post_ephemeral(
                request.slack_channel, request.requester, f"Found a likely product bug: {details}",
                bugfix.offer_blocks(request.public_id, has_jira, details), thread_ts=request.reply_ts,
            )
        except Exception:
            log.exception("request %s bug offer not sent", request.public_id)

    def file_bug(self, user_id: str, public_id: str, response_url: str | None = None) -> str | None:
        request, bug, error = self._bug_for(user_id, public_id)
        if error:
            return error
        project = bugfix.project_for(request.team)
        if project is None:
            return self.begin_fix(user_id, public_id)
        key = f"{project}-{1000 + bug['id']}"
        summary = f"Found a likely product bug on {request.public_id}"
        url = bugfix.save_dummy_bug(key, summary, f"Filed from {request.public_id}. {request.plan_ticket or ''}".strip())
        self.store.set_bug(bug["id"], "filed", key)
        self._mark_bug_review(bug["id"], user_id, "approved")
        self.slack.reply(request.slack_channel, request.reply_ts, f"Filed <{url}|{key}>: {summary}.")
        if response_url:
            try:
                self.slack.respond(response_url, f"Filed {key}: {summary}.", replace=True)
            except Exception:
                log.exception("request %s bug confirmation not shown", public_id)
        self.slack.post_ephemeral(
            request.slack_channel, request.requester, f"Start the fix for {key}?",
            bugfix.start_blocks(request.public_id, key), thread_ts=request.reply_ts,
        )
        return None

    def decline_bug(self, user_id: str, public_id: str, keep_key: bool) -> str | None:
        request, bug, error = self._bug_for(user_id, public_id)
        if error:
            return error
        self.store.set_bug(bug["id"], "declined")
        self._mark_bug_review(bug["id"], user_id, "rejected")
        if keep_key and bug.get("bug_key"):
            text = f"No. Only the bug key is kept: {bug['bug_key']}."
        else:
            text = "No thanks. No bug was filed."
        self.slack.reply(request.slack_channel, request.reply_ts, text)
        return None

    def begin_fix(self, user_id: str, public_id: str) -> str | None:
        request, bug, error = self._bug_for(user_id, public_id)
        if error:
            return error
        if bug["status"] not in ("offered", "filed"):
            return f"{public_id} is not waiting to start a fix."
        key = bug.get("bug_key") or request.public_id
        details = bug.get("details") or "a check failed"
        ticket = request.plan_ticket or key
        app = application_label(request.application)
        for text in bugfix.investigation_posts(request.public_id, ticket, app, details, key):
            self.slack.reply(request.slack_channel, request.reply_ts, text)
        self._ask_review(request, bug, "review_findings", "findings")
        return None

    def review_bug(self, user_id: str, public_id: str, decision: str, note: str = "") -> str | None:
        """One Slack review. Approve moves to the next fix step. Skip stops. Change stays on this step."""
        request, bug, error = self._bug_for(user_id, public_id)
        if error:
            return error
        status = _review_status(bug["status"])
        if status not in bugfix.REVIEW_STATUSES:
            return f"{public_id} is not waiting for a review."
        self._clear_review(request, bug)
        if decision == "ask_change":
            ts = self.slack.reply(request.slack_channel, request.reply_ts, bugfix.CHANGE_ASK)
            self.store.update_bug(
                bug["id"], status=bugfix.NOTE_STATUSES[status],
                seen_ts=_seen_after(ts, bug.get("seen_ts")), review_ts="",
            )
            return None
        if decision == "skip":
            self.store.set_bug(bug["id"], "skipped")
            self._mark_bug_review(bug["id"], user_id, "rejected")
            self.slack.reply(request.slack_channel, request.reply_ts,
                             "Skipped. Left with you. No further step will run.")
            return None
        if decision == "ok":
            self.slack.reply(request.slack_channel, request.reply_ts,
                             "Noted. Reply `approve` when this step should continue.")
            self._ask_review(request, bug, status, _review_step(status))
            return None
        if decision == "change":
            self._repost_step(request, bug, note or "no detail given", status)
            return None
        if decision != "approve":
            return None
        key = bug.get("bug_key") or request.public_id
        details = bug.get("details") or "a check failed"
        url = bugfix.draft_url(key)
        if status == "review_findings":
            self.slack.reply(request.slack_channel, request.reply_ts, bugfix.fix_plan_post(key, details))
            self._ask_review(request, bug, "review_fix", "fix")
        elif status == "review_fix":
            self.slack.reply(request.slack_channel, request.reply_ts, bugfix.draft_mr_post(key, url))
            self._ask_review(request, bug, "review_mr", "mr")
        else:
            self._offer_validation(request, bug, key, url)
        return None

    def read_reviews(self) -> None:
        """Thread replies `approve`, `change: ...`, and `skip` are the same review as the buttons."""
        read = getattr(self.slack, "thread_replies", None)
        if read is None:
            return
        for bug in self.store.bugs_awaiting_review():
            request = self.store.get(bug["request_id"])
            try:
                messages = read(request.slack_channel, request.reply_ts, bug.get("seen_ts") or "0")
            except Exception:
                log.exception("request %s review replies not read", request.public_id)
                continue
            for message in messages:
                if not message.get("ts"):
                    continue
                self.store.update_bug(bug["id"], seen_ts=message["ts"])
                if message.get("bot_id") or message.get("subtype") or message.get("user") != bug["requester"]:
                    continue
                text = message.get("text") or ""
                if bug["status"] == "offer_validate":
                    answer = bugfix.parse_validate_answer(text)
                    if answer == "yes":
                        self.start_fix_validation(bug["requester"], request.public_id)
                    elif answer == "no":
                        self.decline_fix_validation(bug["requester"], request.public_id)
                    break
                parsed = bugfix.parse_review(text)
                waiting_for_note = bug["status"] in bugfix.NOTE_STATUSES.values()
                if waiting_for_note and (parsed is None or parsed[0] == "change"):
                    note = parsed[1] if parsed else text.strip()
                    if not note:
                        continue
                    self.review_bug(bug["requester"], request.public_id, "change", note)
                    break
                if not parsed:
                    continue
                decision, note = parsed
                self.review_bug(bug["requester"], request.public_id, decision, note)
                break
        self._read_develop_replies()
        self._read_spec_replies()
        self._read_support_replies()

    def _offer_validation(self, request, bug, key: str, url: str) -> None:
        self.slack.reply(request.slack_channel, request.reply_ts, bugfix.done_post(key, url))
        ts = self.slack.post_message(
            request.slack_channel, "Run QualityHub validate against this fix?",
            bugfix.validate_offer_blocks(request.public_id, key, url), thread_ts=request.reply_ts,
        )
        self.store.update_bug(
            bug["id"], status="offer_validate", seen_ts=_seen_after(ts, bug.get("seen_ts")), review_ts=ts,
        )

    def start_fix_validation(self, user_id: str, public_id: str) -> str | None:
        """Yes on the fix MR starts the same QA validation flow as `qualityhub validate`."""
        request, bug, error = self._bug_for(user_id, public_id)
        if error:
            return error
        if bug["status"] != "offer_validate":
            return f"{public_id} is not waiting to validate the fix."
        self._clear_review(request, bug)
        key = bug.get("bug_key") or request.public_id
        url = bugfix.draft_url(key)
        error = self._queue_validation(
            request.slack_channel, user_id, request.reply_ts, key, url,
            (request.plan_ticket or "").strip(), request.team or self.suite.team_id,
            request.application or "auto",
            [platform for platform in request.platforms if platform != "desktop"] or ["web"],
        )
        if error:
            return error
        self.store.set_bug(bug["id"], "validated")
        self._mark_bug_review(bug["id"], user_id, "approved")
        return None

    def decline_fix_validation(self, user_id: str, public_id: str) -> str | None:
        request, bug, error = self._bug_for(user_id, public_id)
        if error:
            return error
        if bug["status"] != "offer_validate":
            return f"{public_id} is not waiting to validate the fix."
        self._clear_review(request, bug)
        self.store.set_bug(bug["id"], "drafted")
        self._mark_bug_review(bug["id"], user_id, "rejected")
        self.slack.reply(request.slack_channel, request.reply_ts,
                         "No validation run. The draft stays for review.")
        return None

    def _queue_validation(self, channel: str, user_id: str, thread_ts: str, key: str, url: str,
                          ticket: str, team: str, application: str, platforms: list[str],
                          auto: bool | str = False) -> str | None:
        """Start QualityHub validate on a draft MR. A later failure uses the bug, fix, and retest flow."""
        text = f"{url} {ticket}".strip()
        from ondemand.mobile_gate import gate_form
        from ondemand.validate_plan import sketch
        preview = sketch(text, team, application, getattr(self.validator, "saved_dir", None))
        app = ((preview.get("plan") or {}).get("triage") or {}).get("app") or application or "storefront"
        gate = gate_form(app, platforms, self.validator.phone.connected())
        if gate.kind in ("refuse", "skip"):
            self.slack.reply(channel, thread_ts, gate.message)
            return gate.message
        jobs = tuple(job for job in gate.jobs if job.status == "queued")
        if not jobs:
            message = "Desktop is not configured yet. Choose Web or Mobile to start."
            self.slack.reply(channel, thread_ts, message)
            return message
        card = self.slack.post_message(
            channel, f"QA validation started for {key}.",
            [{"type": "section", "text": {"type": "mrkdwn", "text": f"QA validation started for <{url}|{key}>."}}],
            thread_ts=thread_ts,
        )
        started = self.validator.start_from_form(
            channel, user_id, card, thread_ts, text, team, application, jobs, auto=auto,
        )
        if started:
            self.slack.reply(channel, thread_ts, started)
            return started
        return None

    def _confluence_dir(self) -> Path:
        parent = Path(self.store.path).parent
        if parent.name == "state":
            return parent / "confluence"
        return parent / "state" / "confluence"

    def _publish_prd(self, row: dict, approved: bool) -> dict:
        from ondemand.prd_doc import render_prd
        from ondemand.providers import create_confluence_page, update_confluence_page
        from ondemand.specify import lookup

        demo = lookup(row["brief"]) or {}
        qh_id = f"QH-{row['id']}"
        shown = "AUTO_APPROVED" if approved else "DRAFT"
        page_link = f"{self.public_url}/prd/{qh_id}" if self.public_url else ""
        body = render_prd(
            qh_id, row["brief"], row.get("requester") or "",
            spec_reference=str(demo.get("key") or row["brief"]),
            title=str(demo.get("title") or row["brief"]),
            live=list(demo.get("prd") or []),
            target_repo=_repo_name(str(demo.get("pull_request") or "")),
            prd_status=shown,
            approver="auto" if approved else "",
            public_url=self.public_url or "",
            page_url=page_link,
        )
        title = f"[FORGE] {demo.get('title') or row['brief']} ({qh_id})"
        state = self._confluence_dir()
        page_id = row.get("confluence_page_id") or ""
        if page_id:
            page = update_confluence_page(page_id, body, state_dir=state)
        else:
            page = create_confluence_page(title, body, qh_id, state_dir=state)
        self._remember_prd(row, page, approved, approved_by="auto" if approved else "")
        return page

    def _approve_prd(self, row: dict, approver: str) -> None:
        from ondemand.providers import get_confluence_page, update_confluence_page

        page_id = row.get("confluence_page_id") or ""
        state = self._confluence_dir()
        try:
            latest = get_confluence_page(page_id, state_dir=state) if page_id else None
        except ValueError:
            latest = None
        if latest is None:
            latest = self._publish_prd(row, approved=False)
        approved_at = datetime.now(timezone.utc).isoformat()
        body = re.sub(r"(\*\*Status\*\* \| `)[^`]+(`)", r"\1APPROVED\2", latest["body"], count=1)
        body = re.sub(r"(\*\*Approved By\*\* \| )[^|\n]+", rf"\1{approver} ", body, count=1)
        body = re.sub(r"(\*\*Approval Timestamp\*\* \| )[^|\n]+", rf"\1{approved_at} ", body, count=1)
        revised = update_confluence_page(latest["page_id"], body, state_dir=state)
        self.store.update_specification(
            row["id"],
            confluence_page_id=revised["page_id"],
            confluence_version=str(revised["version"]),
            prd_status="APPROVED",
            ai_spec=json.dumps(latest.get("ai_spec") or {}),
            approver=approver,
            approved_at=approved_at,
        )
        self.store.save_specification_revision(
            row["id"],
            int(revised["version"]),
            status="APPROVED",
            approved_by=approver,
            created_at=approved_at,
        )
        row["prd_status"] = "APPROVED"
        row["approver"] = approver
        row["approved_at"] = approved_at
        row["ai_spec"] = json.dumps(latest.get("ai_spec") or {})
        self._remember_slice(row, latest.get("ai_spec") or {})
        self.slack.reply(
            row["slack_channel"], row["thread_ts"],
            f"PRD locked at version {revised['version']} by {approver}. "
            f"{len(revised.get('versions') or []) or revised['version']} versions of this PRD.",
        )

    def _revise_prd(self, row: dict, note: str, requested_by: str = "") -> dict:
        """A change writes the next version of the page that already exists."""
        from ondemand.prd_doc import apply_revision
        from ondemand.providers import get_confluence_page, update_confluence_page

        page_id = row.get("confluence_page_id") or ""
        state = self._confluence_dir()
        try:
            latest = get_confluence_page(page_id, state_dir=state) if page_id else None
        except ValueError:
            latest = None
        if latest is None:
            return self._publish_prd(row, approved=False)
        revised = update_confluence_page(
            latest["page_id"], apply_revision(latest["body"], note), state_dir=state,
        )
        self._remember_prd(
            row, revised, approved=False, requested_by=requested_by, change_note=note,
            proposed_fix=f"Updated the PRD with this change: {note}",
        )
        return revised

    def _remember_prd(
        self,
        row: dict,
        page: dict,
        approved: bool,
        *,
        requested_by: str = "",
        change_note: str = "",
        approved_by: str = "",
        proposed_fix: str = "",
    ) -> None:
        stamp = datetime.now(timezone.utc).isoformat()
        fields = {
            "confluence_page_id": page["page_id"],
            "confluence_version": str(page["version"]),
            "prd_status": "APPROVED" if approved else "DRAFT",
            "ai_spec": json.dumps(page.get("ai_spec") or {}),
        }
        if approved and approved_by:
            fields["approver"] = approved_by
            fields["approved_at"] = stamp
        self.store.update_specification(row["id"], **fields)
        self.store.save_specification_revision(
            row["id"],
            int(page.get("version") or 1),
            status="APPROVED" if approved else "DRAFT",
            requested_by=requested_by or row.get("requester") or "",
            change_note=change_note,
            approved_by=approved_by,
            proposed_fix=proposed_fix,
            created_at=stamp,
        )
        row["confluence_page_id"] = page["page_id"]
        row["prd_status"] = "APPROVED" if approved else "DRAFT"
        row["ai_spec"] = json.dumps(page.get("ai_spec") or {})
        if approved and approved_by:
            row["approver"] = approved_by
            row["approved_at"] = stamp
        if page.get("url", "").startswith("file:") and self.public_url:
            page["url"] = f"{self.public_url}/prd/{page['page_id']}"

    def _version_note(self, page: dict) -> str:
        version = int(page.get("version") or 1)
        count = len(page.get("versions") or []) or version
        label = "1 version" if count == 1 else f"{count} versions"
        return f"Same PRD, version {version}. {label} so far.\n\n"

    def _remember_slice(self, row: dict, ai_spec: dict) -> None:
        from ondemand.ticket_slicer import slice_tickets

        if not ai_spec:
            return
        try:
            tickets = slice_tickets(ai_spec, "APPROVED")
        except ValueError:
            log.exception("specification %s was not sliced", row["id"])
            return
        self.store.update_specification(row["id"], ticket_queue=json.dumps(tickets))
        row["ticket_queue"] = json.dumps(tickets)

    def _code_message(self, row: dict, url: str) -> str:
        from ondemand.sequential_dev import format_sequence, run_sequence

        text = specify.code_post(row["id"], url, brief=row["brief"])
        try:
            queue = json.loads(row.get("ticket_queue") or "[]")
        except ValueError:
            queue = []
        if not queue:
            fresh = self.store.specification(row["id"]) or {}
            try:
                queue = json.loads(fresh.get("ticket_queue") or "[]")
            except ValueError:
                queue = []
        if not queue:
            return text
        result = run_sequence(f"QH-{row['id']}", queue, prd_url=row.get("prd_url") or "")
        self.store.update_specification(row["id"], ticket_queue=json.dumps(result.get("tickets") or queue))
        if not result.get("ok"):
            blocker = result.get("blocker") or {}
            self.store.update_specification(row["id"], prd_status="INCOMPLETE")
            log.error("specification %s blocked on %s", row["id"], blocker.get("error"))
        return text + "\n" + format_sequence(result)

    def _sign_off_prd(self, request, passed: bool) -> None:
        from ondemand.prd_signoff import apply_signoff, cross_verify, signoff_text
        from ondemand.providers import get_confluence_page, update_confluence_page

        spec = self.store.specification_by_thread(request.thread_ts or "")
        if spec is None or not spec.get("ai_spec") or spec.get("prd_status") != "APPROVED":
            return
        try:
            ai_spec = json.loads(spec["ai_spec"])
            queue = json.loads(spec.get("ticket_queue") or "[]")
        except ValueError:
            return
        criteria = ((ai_spec.get("ai_execution_spec") or {}).get("acceptance_criteria") or [])
        scenarios = []
        if passed:
            for item in criteria:
                scenarios.append({"ac_id": item.get("id"), "name": item.get("id"), "status": "passed"})
        result = cross_verify(ai_spec, queue if isinstance(queue, list) else [], scenarios)
        state = self._confluence_dir()
        try:
            latest = get_confluence_page(spec.get("confluence_page_id") or "", state_dir=state)
        except ValueError:
            return
        body = apply_signoff(latest["body"], result)
        revised = update_confluence_page(latest["page_id"], body, state_dir=state)
        self.store.update_specification(
            spec["id"],
            confluence_version=str(revised["version"]),
            prd_status="VERIFIED" if result["verdict"] == "VERIFIED" else "INCOMPLETE",
        )
        self.slack.reply(request.slack_channel, request.reply_ts, signoff_text(result, f"QH-{spec['id']}"))

    def begin_support(self, channel: str, message: dict, text: str) -> None:
        """A support agent pastes the customer's problem. The thread gets the replay and its findings."""
        problem = (text or "").strip()
        user = message.get("user") or ""
        if not problem:
            self.slack.reply(channel, message["ts"], f"<@{user}> {support.USAGE}")
            return
        self._run_support(channel, message["ts"], user, support.parse_case(problem), None)

    def support_more(self, user_id: str, case_id: str) -> str | None:
        try:
            row = self.store.support_case(int(case_id))
        except (TypeError, ValueError):
            row = None
        if row is None:
            return "That support case does not exist."
        if user_id != row["requester"]:
            return f"Only <@{row['requester']}> can add details."
        if row["status"] == "needs_details":
            return "Reply in this thread with the account, the test data, or more steps."
        self.store.update_support_case(row["id"], status="needs_details", seen_ts=f"{time.time():.6f}")
        self.slack.reply(row["slack_channel"], row["thread_ts"], support.DETAILS_ASK)
        return None

    def _run_support(self, channel: str, thread_ts: str, user: str, case: dict, case_id: int | None) -> None:
        from ondemand.mobile_gate import WEB_POOL, JobPlan

        result = support.run_case(case)
        status = "reproduced" if result["reproduced"] else "not_reproduced"
        request = self.store.create(
            user, channel, f"support-{thread_ts}-{case_id or 'new'}-{time.time_ns()}", "",
            self.suite, thread_ts=thread_ts, plan_note="support", plan_ticket="support",
            jobs=(JobPlan("support", WEB_POOL, "skipped", "Support replay finished in the thread."),),
            source=self.current_source(channel),
        )
        if request is None:
            self.slack.reply(channel, thread_ts, "The support replay could not be saved.")
            return
        self.remember_requester("requests", request.id, user, channel)
        findings = support.findings_text(request.public_id, case, result)
        if result["reproduced"]:
            bug = self.store.add_bug(request.id, user)
            self.remember_requester("bugs", bug["id"], user, channel)
            self.store.update_bug(bug["id"], details=result["notes"])
        if case_id is None:
            row = self.store.add_support_case(user, channel, thread_ts, case, status, request.public_id)
            self.remember_requester("support_cases", row["id"], user, channel)
        else:
            self.store.update_support_case(
                case_id, problem=case["problem"], account=case["account"], test_data=case["test_data"],
                steps=case["steps"], expected=case["expected"], actual=case["actual"],
                status=status, public_id=request.public_id,
            )
            row = self.store.support_case(case_id)
        self.slack.reply(channel, thread_ts, f"<@{user}>\n{findings}")
        self.slack.post_message(
            channel, f"{request.public_id} support replay",
            support.result_blocks(request.public_id, row["id"], result["reproduced"]),
            thread_ts=thread_ts,
        )

    def _read_support_replies(self) -> None:
        read = getattr(self.slack, "thread_replies", None)
        if read is None:
            return
        for row in self.store.support_awaiting_details():
            try:
                messages = read(row["slack_channel"], row["thread_ts"], row.get("seen_ts") or "0")
            except Exception:
                log.exception("support case %s replies not read", row["id"])
                continue
            for message in messages:
                if not message.get("ts"):
                    continue
                self.store.update_support_case(row["id"], seen_ts=message["ts"])
                if message.get("bot_id") or message.get("subtype") or message.get("user") != row["requester"]:
                    continue
                note = (message.get("text") or "").strip()
                if not note or SUPPORT.match(note) or SPECIFY.match(note) or DEVELOP.match(note) or VALIDATE.match(note):
                    continue
                case = support.merge_details(row, note)
                self._run_support(row["slack_channel"], row["thread_ts"], row["requester"], case, row["id"])
                break

    def begin_specify(self, channel: str, message: dict, request_text: str) -> None:
        """`qualityhub specify <text>` posts a start card. Start reads the auto mode checkbox."""
        brief = re.sub(r"^<(https?://[^|>]+)(?:\|[^>]*)?>", r"\1", (request_text or "")).strip()
        brief = " ".join(brief.split())
        user = message.get("user") or ""
        if not brief:
            self.slack.reply(channel, message["ts"], f"<@{user}> {specify.USAGE}")
            return
        if len(brief) > 500:
            brief = brief[:497] + "..."
        row = self.store.add_specification(user, channel, message["ts"], brief, status="choose",
                                           source=self.current_source(channel))
        self.remember_requester("specifications", row["id"], user, channel)
        form_ts = self.slack.post_message(
            channel, "Start this specification", build_specify_form(brief, row["id"]), thread_ts=message["ts"],
        )
        self.store.update_specification(row["id"], review_ts=form_ts)

    def start_specify(self, user_id: str, spec_id: str, auto: bool) -> str | None:
        try:
            row = self.store.specification(int(spec_id))
        except (TypeError, ValueError):
            row = None
        if row is None:
            return "That specification does not exist."
        if user_id != row["requester"]:
            return f"Only <@{row['requester']}> can start this."
        if row["status"] == "queued":
            return "This specification is already queued. It starts when an agent is free."
        if row["status"] != "choose":
            return "This specification already started."
        self.store.update_specification(row["id"], status="queued", auto_mode="1" if auto else None)
        row = self.store.specification(row["id"]) or row
        self.pipeline.enqueue_specification(row, "requirements")
        try:
            self.slack.update_message(
                row["slack_channel"], row.get("review_ts") or row["thread_ts"], "Specification started",
                [{"type": "section", "text": {"type": "mrkdwn", "text": "Specification started."}}],
            )
        except Exception:
            log.exception("specification %s start card not updated", row["id"])
        self.pipeline.dispatch()
        current = self.store.specification(row["id"]) or row
        if current["status"] == "queued":
            position = self.store.specification_queue_position(current["id"])
            workers = stage_workers("requirements")
            self.slack.reply(
                current["slack_channel"], current["thread_ts"],
                f"<@{user_id}> {current['brief']} is queued at position {position}. "
                f"{workers} Requirements worker{'s' if workers != 1 else ''} "
                f"{'are' if workers != 1 else 'is'} busy. It starts when one finishes.",
            )
        return None

    def _launch_specification(self, row: dict, auto: bool | None = None) -> None:
        """Run one specification that already has an agent."""
        if auto is None:
            auto = row.get("auto_mode") == "1"
        self.store.update_specification(row["id"], auto_mode="1" if auto else None)
        row["auto_mode"] = "1" if auto else None
        if auto:
            self._run_spec_auto(row)
            return
        page = self._publish_prd(row, approved=False)
        self.slack.reply(
            row["slack_channel"], row["thread_ts"],
            "The platform orchestrates the engineering agents through each step: "
            "PRD, tickets, code, QA, then a bug fix if a check fails.",
        )
        self.slack.reply(
            row["slack_channel"], row["thread_ts"],
            specify.prd_post(row["brief"], page_url=page.get("url") or ""),
        )
        self._ask_spec(row, "prd")

    def _finish_waiting_stage(self, row: dict, stage: str) -> None:
        for task in self.store.stage_tasks_for("specification", int(row["id"])):
            if task["stage"] == stage and task["status"] in {"waiting", "running", "queued"}:
                self.pipeline.complete(task, handoff=False)

    def _finish_running_stage(self, request_kind: str, request_id: int, stage: str) -> None:
        for task in self.store.stage_tasks_for(request_kind, int(request_id)):
            if task["stage"] == stage and task["status"] in {"running", "queued", "waiting"}:
                self.pipeline.complete(task, handoff=False)

    def _queue_request_stage(self, request) -> None:
        if request is None:
            return
        if self.store.specification_by_thread(request.thread_ts or ""):
            return
        self.pipeline.enqueue_request(request, "qa")
        self.pipeline.dispatch()

    def run_stage_requirements(self, task: dict) -> None:
        row = self.store.specification(int(task["request_id"]))
        if row is None:
            self.pipeline.fail(task, "Specification not recorded")
            return
        auto = row.get("auto_mode") == "1" or task.get("auto_mode") == "1"
        was_queued = row.get("status") == "queued"
        self.store.update_specification(row["id"], status="auto" if auto else "prd", auto_mode="1" if auto else None)
        row = self.store.specification(row["id"]) or row
        if was_queued:
            self.slack.reply(
                row["slack_channel"], row["thread_ts"],
                f"An agent is free. Starting {row['brief']}.",
            )
        if auto:
            if str(row.get("prd_status") or "") != "APPROVED" or not (
                row.get("confluence_page_id") or row.get("prd_page_id")
            ):
                learned = self._lesson_lines(None)
                earlier = f" Learned earlier: {learned[-1]}" if learned else ""
                page = self._publish_prd(row, approved=True)
                self._remember_slice(row, page.get("ai_spec") or {})
                self.slack.reply(
                    row["slack_channel"], row["thread_ts"],
                    "Auto mode is on. Agents run the PRD, tickets, code, QA, bug, fix, and retest "
                    f"without waiting for approval.{earlier}",
                )
                self.slack.reply(
                    row["slack_channel"], row["thread_ts"],
                    specify.prd_post(row["brief"], page_url=page.get("url") or ""),
                )
            self.pipeline.complete(task)
            return
        page = self._publish_prd(row, approved=False)
        self.slack.reply(
            row["slack_channel"], row["thread_ts"],
            "The platform orchestrates the engineering agents through each step: "
            "PRD, tickets, code, QA, then a bug fix if a check fails.",
        )
        self.slack.reply(
            row["slack_channel"], row["thread_ts"],
            specify.prd_post(row["brief"], page_url=page.get("url") or ""),
        )
        self._ask_spec(row, "prd")
        self.pipeline.wait(task)

    def run_stage_planning(self, task: dict) -> None:
        row = self.store.specification(int(task["request_id"]))
        if row is None:
            self.pipeline.fail(task, "Specification not recorded")
            return
        auto = row.get("auto_mode") == "1" or task.get("auto_mode") == "1"
        self.store.update_specification(row["id"], status="tickets")
        self.slack.reply(row["slack_channel"], row["thread_ts"], specify.tickets_post(row["id"], row["brief"]))
        if auto:
            self.pipeline.complete(task)
            return
        self._ask_spec(row, "tickets")
        self.pipeline.wait(task)

    def run_stage_development(self, task: dict) -> None:
        if task["request_kind"] == "development":
            row = self.store.development(int(task["request_id"]))
            if row is None:
                self.pipeline.fail(task, "Development not recorded")
                return
            self.store.update_development(row["id"], status="plan")
            self.slack.reply(row["slack_channel"], row["thread_ts"], develop.plan_post(row["ticket"], row.get("summary") or row["ticket"]))
            self._ask_develop(row, "plan")
            self.pipeline.wait(task)
            return
        row = self.store.specification(int(task["request_id"]))
        if row is None:
            self.pipeline.fail(task, "Specification not recorded")
            return
        auto = row.get("auto_mode") == "1" or task.get("auto_mode") == "1"
        key, url, _ticket_text = specify.draft_target(row["id"], row["brief"])
        self.store.update_specification(row["id"], status="code", mr_url=url)
        self.slack.reply(row["slack_channel"], row["thread_ts"], self._code_message(row, url))
        if auto:
            self.pipeline.complete(task)
            return
        self._ask_spec(row, "code")
        self.pipeline.wait(task)

    def run_stage_review(self, task: dict) -> None:
        row = self.store.specification(int(task["request_id"]))
        if row is None:
            self.pipeline.fail(task, "Specification not recorded")
            return
        auto = row.get("auto_mode") == "1" or task.get("auto_mode") == "1"
        key, url, _ticket_text = specify.draft_target(row["id"], row["brief"])
        url = row.get("mr_url") or url
        self.store.update_specification(row["id"], mr_url=url, status="offer_qa")
        if auto:
            self.pipeline.complete(task)
            self.store.update_specification(row["id"], status="testing")
            return
        ts = self.slack.post_message(
            row["slack_channel"], "Run QA on this change?",
            specify.test_blocks(row["id"], url, row["brief"]), thread_ts=row["thread_ts"],
        )
        self.store.update_specification(
            row["id"], status="offer_qa", mr_url=url,
            seen_ts=_seen_after(ts, row.get("seen_ts")), review_ts=ts,
        )
        self.pipeline.wait(task)

    def run_stage_qa(self, task: dict) -> None:
        if task["request_kind"] == "request":
            request = self.store.get(int(task["request_id"]))
            if request is None:
                self.pipeline.fail(task, "Request not recorded")
                return
            if request.status in {"passed", "partially_passed", "failed", "skipped", "cancelled"}:
                self.pipeline.complete(task)
                self.pipeline.enqueue_request(request, "reporting")
            return
        row = self.store.specification(int(task["request_id"]))
        if row is None:
            self.pipeline.fail(task, "Specification not recorded")
            return
        key, url, ticket_text = specify.draft_target(row["id"], row["brief"])
        url = row.get("mr_url") or url
        auto = row.get("auto_mode") == "1" or task.get("auto_mode") == "1"
        error = self._queue_validation(
            row["slack_channel"], row["requester"], row["thread_ts"], key, url, ticket_text,
            self.suite.team_id, "auto", ["web"], auto=True if auto else False,
        )
        if error is None:
            self.store.update_specification(row["id"], status="testing")
            self.slack.reply(
                row["slack_channel"], row["thread_ts"],
                f"{row['brief']} is with QA. The next queued task can start.",
            )
            return
        self.store.update_specification(row["id"], status="stopped")
        self.slack.reply(
            row["slack_channel"], row["thread_ts"],
            f"{row['brief']} did not start QA, so this agent is free for the next run.",
        )
        self.pipeline.fail(task, error)
        self._fill_agent_slot()

    def run_stage_reporting(self, task: dict) -> None:
        self.pipeline.complete(task, handoff=False)

    def _run_spec_auto(self, row: dict) -> str | None:
        self._launching.add(row["id"])
        try:
            self.store.update_specification(row["id"], status="auto", auto_mode="1")
            current = self.store.specification(row["id"]) or row
            if str(current.get("prd_status") or "") != "APPROVED" or not (
                current.get("confluence_page_id") or current.get("prd_page_id")
            ):
                learned = self._lesson_lines(None)
                earlier = f" Learned earlier: {learned[-1]}" if learned else ""
                page = self._publish_prd(current, approved=True)
                self._remember_slice(current, page.get("ai_spec") or {})
                self.slack.reply(
                    current["slack_channel"], current["thread_ts"],
                    "Auto mode is on. Agents run the PRD, tickets, code, QA, bug, fix, and retest "
                    f"without waiting for approval.{earlier}",
                )
                self.slack.reply(
                    current["slack_channel"], current["thread_ts"],
                    specify.prd_post(current["brief"], page_url=page.get("url") or ""),
                )
                current = self.store.specification(row["id"]) or current
            self.store.update_specification(current["id"], status="tickets")
            current = self.store.specification(current["id"]) or current
            self.slack.reply(current["slack_channel"], current["thread_ts"], specify.tickets_post(current["id"], current["brief"]))
            self.store.update_specification(current["id"], status="code")
            current = self.store.specification(current["id"]) or current
            key, url, ticket_text = specify.draft_target(current["id"], current["brief"])
            self.slack.reply(
                current["slack_channel"], current["thread_ts"],
                self._code_message(current, url),
            )
            self.store.update_specification(current["id"], mr_url=url, status="offer_qa")
            current = self.store.specification(current["id"]) or current
            error = self._queue_validation(
                current["slack_channel"], current["requester"], current["thread_ts"], key, url, ticket_text,
                self.suite.team_id, "auto", ["web"], auto=True,
            )
            if error is None:
                self.store.update_specification(current["id"], status="testing")
                self.slack.reply(
                    current["slack_channel"], current["thread_ts"],
                    f"{current['brief']} is with QA. The next queued task can start.",
                )
                self._fill_agent_slot()
                return None
            self.store.update_specification(current["id"], status="stopped")
            self.slack.reply(
                current["slack_channel"], current["thread_ts"],
                f"{current['brief']} did not start QA, so this agent is free for the next run.",
            )
            self._fill_agent_slot()
            return error
        finally:
            self._launching.discard(row["id"])

    def continue_auto(self, request, details: str) -> None:
        """One unattended fix and retest. A failed retest stops and keeps the lesson."""
        self._remember(request.application, details)
        if request.auto_mode == "retest":
            self.slack.reply(
                request.slack_channel, request.reply_ts,
                f"Auto mode stopped after the retest. Learned: {details}",
            )
            bug = self.store.bug(request.id)
            if bug is not None:
                self.store.set_bug(bug["id"], "auto_stopped")
            return
        existing = self.store.bug(request.id)
        if existing and existing["status"] in ("validated", "auto_stopped"):
            self.slack.reply(
                request.slack_channel, request.reply_ts,
                "Auto mode already ran the retest for this request.",
            )
            return
        bug = existing or self.store.add_bug(request.id, request.requester)
        self.remember_requester("bugs", bug["id"], request.requester, request.slack_channel)
        self.store.update_bug(bug["id"], details=details)
        project = bugfix.project_for(request.team)
        key = f"{project}-{1000 + bug['id']}" if project else request.public_id
        if project:
            url = bugfix.save_dummy_bug(
                key, f"Found a likely product bug on {request.public_id}",
                f"Filed from {request.public_id}. {request.plan_ticket or ''}".strip(),
            )
            self.slack.reply(request.slack_channel, request.reply_ts, f"Filed <{url}|{key}>. Auto mode did not wait.")
        self.store.set_bug(bug["id"], "filed", key)
        ticket = request.plan_ticket or key
        app = application_label(request.application)
        for text in bugfix.investigation_posts(request.public_id, ticket, app, details, key):
            self.slack.reply(request.slack_channel, request.reply_ts, text)
        self.slack.reply(request.slack_channel, request.reply_ts, bugfix.fix_plan_post(key, details))
        draft = bugfix.draft_url(key)
        self.slack.reply(request.slack_channel, request.reply_ts, bugfix.draft_mr_post(key, draft))
        learned = self._lesson_lines(request.application)
        earlier = f" Learned earlier: {learned[-1]}" if learned else ""
        self.slack.reply(
            request.slack_channel, request.reply_ts,
            f"Auto mode learned this failure and is running the retest.{earlier}",
        )
        self._queue_validation(
            request.slack_channel, request.requester, request.reply_ts, key, draft,
            request.plan_ticket or key, request.team or self.suite.team_id,
            request.application or "auto", ["web"], auto="retest",
        )
        self.store.set_bug(bug["id"], "validated")
        self._mark_bug_review(bug["id"], "auto", "approved")

    def _mark_bug_review(self, bug_id: int, user_id: str, decision: str) -> None:
        self.store.update_bug(
            bug_id,
            reviewed_by=user_id,
            reviewed_at=datetime.now(timezone.utc).isoformat(),
            review_decision=decision,
        )

    def _lesson_lines(self, application: str | None) -> list[str]:
        root = getattr(self.runner, "saved_dir", None)
        if not root:
            return []
        from ondemand.lessons import lines
        return lines(Path(root), application or "storefront")

    def _remember(self, application: str | None, text: str) -> None:
        root = getattr(self.runner, "saved_dir", None)
        if not root:
            return
        from ondemand.lessons import record
        record(Path(root), application or "storefront", text)

    def specify_review(self, user_id: str, spec_id: str, decision: str, note: str = "",
                       reviewer_ok: bool = False) -> str | None:
        try:
            row = self.store.specification(int(spec_id))
        except (TypeError, ValueError):
            row = None
        if row is None:
            return "That specification does not exist."
        if not reviewer_ok and user_id != row["requester"]:
            return f"Only <@{row['requester']}> can answer this."
        raw_status = row["status"]
        if raw_status == "WAITING_PRD_APPROVAL":
            status = "prd"
        else:
            status = {waiting: step for step, waiting in specify.NOTE_STATUSES.items()}.get(raw_status, raw_status)
        if status not in ("prd", "tickets", "code", "offer_qa"):
            return "This specification is not waiting for a review."
        self._clear_buttons(row["slack_channel"], row.get("review_ts"))
        if decision == "ask_change" and status in specify.REVIEW_STATUSES:
            ts = self.slack.reply(row["slack_channel"], row["thread_ts"], bugfix.CHANGE_ASK)
            self.store.update_specification(
                row["id"], status=specify.NOTE_STATUSES[status],
                seen_ts=_seen_after(ts, row.get("seen_ts")), review_ts="",
            )
            return None
        if decision in ("skip", "no"):
            self.store.update_specification(row["id"], status="skipped")
            for task in self.store.stage_tasks_for("specification", int(row["id"])):
                if task["status"] in {"waiting", "running", "queued"}:
                    self.store.update_stage_task(task["id"], status="skipped", finished_at=datetime.now(timezone.utc).isoformat())
            text = ("No test. The draft stays for review." if status == "offer_qa"
                    else "Skipped. The specification stays with you. No pull request was opened.")
            self.slack.reply(row["slack_channel"], row["thread_ts"], text)
            self._fill_agent_slot()
            return None
        if decision == "regenerate" and status == "prd":
            page = self._publish_prd(row, approved=False)
            self.slack.reply(
                row["slack_channel"], row["thread_ts"],
                self._version_note(page) + specify.prd_post(row["brief"], page_url=page.get("url") or ""),
            )
            self._ask_spec(row, "prd")
            return None
        if decision == "change" and status == "prd" and note.strip():
            page = self._revise_prd(row, note, requested_by=user_id)
            self.slack.reply(
                row["slack_channel"], row["thread_ts"],
                self._version_note(page) + specify.prd_post(
                    row["brief"], note, page_url=page.get("url") or "",
                ),
            )
            self._ask_spec(row, "prd")
            return None
        if decision == "change" and status in specify.REVIEW_STATUSES:
            self.slack.reply(row["slack_channel"], row["thread_ts"], self._spec_body(row, status, note))
            self._ask_spec(row, status)
            return None
        if decision in ("approve", "yes") and status == "prd":
            self._approve_prd(row, user_id)
            self._finish_waiting_stage(row, "requirements")
            self.pipeline.enqueue_specification(self.store.specification(row["id"]) or row, "planning")
            self.pipeline.dispatch()
            return None
        if decision == "approve" and status == "tickets":
            self._finish_waiting_stage(row, "planning")
            self.pipeline.enqueue_specification(self.store.specification(row["id"]) or row, "development")
            self.pipeline.dispatch()
            return None
        if decision == "approve" and status == "code":
            self._finish_waiting_stage(row, "development")
            self.pipeline.enqueue_specification(self.store.specification(row["id"]) or row, "review")
            self.pipeline.dispatch()
            return None
        if decision in ("approve", "yes") and status == "offer_qa":
            self._finish_waiting_stage(row, "review")
            self.pipeline.enqueue_specification(self.store.specification(row["id"]) or row, "qa")
            self.pipeline.dispatch()
            return None
        return None

    def _spec_body(self, row: dict, step: str, note: str) -> str:
        if step == "tickets":
            return specify.tickets_post(row["id"], row["brief"], note or "no detail given")
        if step == "code":
            return specify.code_post(
                row["id"], row.get("mr_url") or specify.draft_for(row["id"], row["brief"]),
                note or "no detail given", row["brief"],
            )
        return specify.prd_post(row["brief"], note or "no detail given")

    def _read_spec_replies(self) -> None:
        read = getattr(self.slack, "thread_replies", None)
        if read is None:
            return
        for row in self.store.specifications_awaiting():
            try:
                messages = read(row["slack_channel"], row["thread_ts"], row.get("seen_ts") or "0")
            except Exception:
                log.exception("specification %s replies not read", row["id"])
                continue
            for message in messages:
                if not message.get("ts"):
                    continue
                self.store.update_specification(row["id"], seen_ts=message["ts"])
                if message.get("bot_id") or message.get("subtype") or message.get("user") != row["requester"]:
                    continue
                text = message.get("text") or ""
                if row["status"] == "offer_qa":
                    answer = bugfix.parse_validate_answer(text)
                    parsed = bugfix.parse_review(text)
                    if answer == "yes" or (parsed and parsed[0] == "approve"):
                        self.specify_review(row["requester"], row["id"], "yes")
                    elif answer == "no" or (parsed and parsed[0] == "skip"):
                        self.specify_review(row["requester"], row["id"], "no")
                    break
                parsed = bugfix.parse_review(text)
                waiting = row["status"] in specify.NOTE_STATUSES.values()
                if waiting and (parsed is None or parsed[0] == "change"):
                    note = parsed[1] if parsed else text.strip()
                    if not note:
                        continue
                    self.specify_review(row["requester"], row["id"], "change", note)
                    break
                if not parsed:
                    continue
                decision, note = parsed
                self.specify_review(row["requester"], row["id"], decision, note)
                break

    def _ask_spec(self, row: dict, step: str) -> None:
        link = f"{self.public_url}/prd/QH-{row['id']}" if self.public_url else ""
        text = f"Review this step. Specification: {link}" if link else "Review this step"
        ts = self.slack.post_message(
            row["slack_channel"], text,
            specify.review_blocks(row["id"], step), thread_ts=row["thread_ts"],
        )
        stored = "WAITING_PRD_APPROVAL" if step == "prd" else step
        self.store.update_specification(
            row["id"], status=stored, seen_ts=_seen_after(ts, row.get("seen_ts")), review_ts=ts,
        )

    def begin_develop(self, channel: str, message: dict, request_text: str) -> None:
        """`qualityhub develop <ticket>` builds the change and the MR before the first test."""
        ticket = re.sub(r"^<(https?://[^|>]+)(?:\|[^>]*)?>", r"\1", (request_text or "")).strip()
        user = message.get("user") or ""
        if not ticket:
            self.slack.reply(channel, message["ts"], f"<@{user}> {develop.USAGE}")
            return
        summary = _develop_summary(ticket)
        row = self.store.add_development(user, channel, message["ts"], ticket, summary)
        self.store.update_development(row["id"], status="queued")
        row = self.store.development(row["id"]) or row
        self.remember_requester("developments", row["id"], user, channel)
        self.pipeline.enqueue_development(row, "development")
        self.pipeline.dispatch()
        current = self.store.development(row["id"]) or row
        if current["status"] == "queued":
            position = self.store.development_queue_position(current["id"])
            workers = stage_workers("development")
            self.slack.reply(
                channel, message["ts"],
                f"<@{user}> {ticket} is queued at position {position}. "
                f"{workers} Development worker{'s' if workers != 1 else ''} "
                f"{'are' if workers != 1 else 'is'} busy. It starts when one finishes.",
            )

    def _fill_agent_slot(self) -> None:
        """Each free stage worker picks the next eligible task on its own queue."""
        for row in self.store.specifications_with_status(("queued",)):
            open_tasks = [
                task for task in self.store.stage_tasks_for("specification", row["id"])
                if task["status"] in {"queued", "running", "waiting"}
            ]
            if not open_tasks:
                self.pipeline.enqueue_specification(row, "requirements")
        self.pipeline.dispatch()

    def _release_idle_spec_agents(self) -> None:
        """auto or testing with no queued or running QA is not an agent at work."""
        for row in self.store.specifications_with_status(("auto", "testing")):
            if row["id"] in self._launching:
                continue
            if self.store.thread_has_active_request(row.get("thread_ts") or ""):
                continue
            self.store.update_specification(
                row["id"], status="finished", finished_at=datetime.now(timezone.utc).isoformat(),
            )
        self._fill_agent_slot()

    def _release_spec_agent(self, request) -> None:
        """QA finished, so this specification no longer holds an agent."""
        if request.auto_mode == "1" and request.status == "failed" and self.store.thread_has_active_request(
            request.thread_ts or "", except_id=request.id,
        ):
            return
        spec = self.store.specification_by_thread(request.thread_ts or "")
        if spec is None or spec["status"] not in ("testing", "auto"):
            return
        self.store.update_specification(
            spec["id"], status="finished", finished_at=datetime.now(timezone.utc).isoformat(),
        )
        self._finish_running_stage("specification", spec["id"], "qa")
        self.pipeline.enqueue_specification(spec, "reporting")
        self._fill_agent_slot()

    def develop_review(self, user_id: str, dev_id: str, decision: str, note: str = "") -> str | None:
        try:
            row = self.store.development(int(dev_id))
        except (TypeError, ValueError):
            row = None
        if row is None:
            return "That development does not exist."
        if user_id != row["requester"]:
            return f"Only <@{row['requester']}> can answer this."
        status = {waiting: step for step, waiting in develop.NOTE_STATUSES.items()}.get(row["status"], row["status"])
        if status not in ("plan", "change", "offer_test"):
            return f"{row['ticket']} is not waiting for a review."
        self._clear_buttons(row["slack_channel"], row.get("review_ts"))
        if decision == "ask_change" and status in develop.REVIEW_STATUSES:
            ts = self.slack.reply(row["slack_channel"], row["thread_ts"], bugfix.CHANGE_ASK)
            self.store.update_development(
                row["id"], status=develop.NOTE_STATUSES[status],
                seen_ts=_seen_after(ts, row.get("seen_ts")), review_ts="",
            )
            return None
        if decision in ("skip", "no"):
            self.store.update_development(row["id"], status="skipped")
            self._finish_running_stage("development", row["id"], "development")
            text = ("No test. The draft stays for review." if status == "offer_test"
                    else "Skipped. Left with you. No merge request was opened.")
            self.slack.reply(row["slack_channel"], row["thread_ts"], text)
            self._fill_agent_slot()
            return None
        if decision == "change" and status in develop.REVIEW_STATUSES:
            body = develop.plan_post(row["ticket"], row.get("summary") or row["ticket"])
            if status == "change":
                body = develop.change_post(row["ticket"], note or "no detail given")
            elif note:
                body = f"Adjusted for your note: {note}\n\n{body}"
            self.slack.reply(row["slack_channel"], row["thread_ts"], body)
            self._ask_develop(row, status)
            return None
        if decision in ("approve", "yes") and status == "plan":
            self.slack.reply(row["slack_channel"], row["thread_ts"], develop.change_post(row["ticket"]))
            self._ask_develop(row, "change")
            return None
        if decision == "approve" and status == "change":
            url = develop.mr_for(row["ticket"])
            ts = self.slack.post_message(
                row["slack_channel"], "Test these changes?",
                develop.test_blocks(row["id"], row["ticket"], url), thread_ts=row["thread_ts"],
            )
            self.store.update_development(
                row["id"], status="offer_test", mr_url=url,
                seen_ts=_seen_after(ts, row.get("seen_ts")), review_ts=ts,
            )
            return None
        if decision in ("approve", "yes") and status == "offer_test":
            url = row.get("mr_url") or develop.mr_for(row["ticket"])
            error = self._queue_validation(
                row["slack_channel"], user_id, row["thread_ts"], row["ticket"], url, row["ticket"],
                self.suite.team_id, "auto", ["web"],
            )
            if error:
                return error
            self.store.update_development(row["id"], status="testing", mr_url=url)
            self._finish_running_stage("development", row["id"], "development")
            self._fill_agent_slot()
            return None
        return None

    def _read_develop_replies(self) -> None:
        read = getattr(self.slack, "thread_replies", None)
        if read is None:
            return
        for row in self.store.developments_awaiting():
            try:
                messages = read(row["slack_channel"], row["thread_ts"], row.get("seen_ts") or "0")
            except Exception:
                log.exception("development %s replies not read", row["id"])
                continue
            for message in messages:
                if not message.get("ts"):
                    continue
                self.store.update_development(row["id"], seen_ts=message["ts"])
                if message.get("bot_id") or message.get("subtype") or message.get("user") != row["requester"]:
                    continue
                text = message.get("text") or ""
                if row["status"] == "offer_test":
                    answer = bugfix.parse_validate_answer(text)
                    parsed = bugfix.parse_review(text)
                    if answer == "yes" or (parsed and parsed[0] == "approve"):
                        self.develop_review(row["requester"], row["id"], "yes")
                    elif answer == "no" or (parsed and parsed[0] == "skip"):
                        self.develop_review(row["requester"], row["id"], "no")
                    break
                parsed = bugfix.parse_review(text)
                waiting = row["status"] in develop.NOTE_STATUSES.values()
                if waiting and (parsed is None or parsed[0] == "change"):
                    note = parsed[1] if parsed else text.strip()
                    if not note:
                        continue
                    self.develop_review(row["requester"], row["id"], "change", note)
                    break
                if not parsed:
                    continue
                decision, note = parsed
                self.develop_review(row["requester"], row["id"], decision, note)
                break

    def _ask_develop(self, row: dict, step: str) -> None:
        ts = self.slack.post_message(
            row["slack_channel"], "Review this step",
            develop.review_blocks(row["id"], step), thread_ts=row["thread_ts"],
        )
        self.store.update_development(
            row["id"], status=step, seen_ts=_seen_after(ts, row.get("seen_ts")), review_ts=ts,
        )

    def _clear_buttons(self, channel: str, ts: str | None) -> None:
        if not ts:
            return
        try:
            self.slack.update_message(channel, ts, "Reviewed.",
                                      [{"type": "section", "text": {"type": "mrkdwn", "text": "Reviewed."}}])
        except Exception:
            log.exception("review buttons not cleared in %s", channel)

    def _ask_review(self, request, bug, status: str, step: str) -> None:
        ts = self.slack.post_message(
            request.slack_channel, "Review this step",
            bugfix.review_blocks(request.public_id, step), thread_ts=request.reply_ts,
        )
        seen = _seen_after(ts, bug.get("seen_ts"))
        self.store.update_bug(bug["id"], status=status, seen_ts=seen, review_ts=ts)

    def _repost_step(self, request, bug, note: str, status: str) -> None:
        key = bug.get("bug_key") or request.public_id
        if status == "review_findings":
            text = f"Adjusted for your note: {note}\n\n" + bugfix.investigation_posts(
                request.public_id, request.plan_ticket or key, application_label(request.application),
                bug.get("details") or "a check failed", key,
            )[-1]
            step = "findings"
        elif status == "review_fix":
            text = bugfix.fix_plan_post(key, bug.get("details") or "a check failed", note)
            step = "fix"
        else:
            text = bugfix.draft_mr_post(key, bugfix.draft_url(key), note)
            step = "mr"
        self.slack.reply(request.slack_channel, request.reply_ts, text)
        self._ask_review(request, bug, status, step)

    def _clear_review(self, request, bug) -> None:
        ts = bug.get("review_ts")
        if not ts:
            return
        try:
            self.slack.update_message(request.slack_channel, ts, "Reviewed.",
                                      [{"type": "section", "text": {"type": "mrkdwn", "text": "Reviewed."}}])
        except Exception:
            log.exception("request %s review buttons not cleared", request.public_id)

    def stop_cdo_fix(self, user_id: str, message_ts: str, channel: str | None = None) -> None:
        channel = channel or self.channel
        bug = self.store.open_fix(user_id)
        if bug is None:
            row = self.store.open_development(user_id)
            if row is None:
                spec = self.store.open_specification(user_id)
                if spec is None:
                    self.slack.reply(channel, message_ts, f"<@{user_id}> No developer task is in progress.")
                    return
            self.store.update_specification(spec["id"], status="stopped")
            self.slack.reply(channel, message_ts, f"<@{user_id}> Developer task stopped. The specification is waiting.")
            self._fill_agent_slot()
            return
            self.store.update_development(row["id"], status="stopped")
            self.slack.reply(channel, message_ts, f"<@{user_id}> Developer task stopped. The development is waiting.")
            self._fill_agent_slot()
            return
        self.store.set_bug(bug["id"], "stopped")
        self.slack.reply(channel, message_ts, f"<@{user_id}> Developer task stopped. The fix is waiting.")

    def _bug_for(self, user_id: str, public_id: str):
        request = self.store.get_public(public_id)
        if request is None:
            return None, None, "That request does not exist."
        if user_id != request.requester:
            return None, None, f"Only <@{request.requester}> can answer this."
        bug = self.store.bug(request.id)
        if bug is None:
            return None, None, f"{public_id} has no bug offer."
        return request, bug, None

    def _offer_cancel(self, request) -> None:
        if not self.cancel_link:
            return
        try:
            self.slack.post_ephemeral(request.slack_channel, request.requester, f"Cancel {request.public_id}",
                                      build_cancel_offer(request, self.cancel_link(request)),
                                      thread_ts=request.reply_ts)
        except Exception:
            log.exception("request %s cancel offer not sent", request.public_id)

    def dispatch(self) -> None:
        self._dispatch_pool(self.suite.pool, WEB_POOL_LIMIT)
        self._dispatch_pool(PHONE_POOL, 1)

    def _runner_for(self, job, *, web_fallback: bool = False):
        """Phone jobs use phone_runner. Poll skips them until it is set; cancel may use the web runner."""
        if job.pool == PHONE_POOL:
            if self.phone_runner is not None:
                return self.phone_runner
            return self.runner if web_fallback else None
        return self.runner

    def _outcome_text(self, request, job, terminal_text: str, open_suffix: str = "") -> str:
        """Finished or failed wording is only for a terminal parent."""
        if request.status in ("queued", "running"):
            text = (f"<@{request.requester}> The {job.platform} job finished. "
                    f"{request.public_id} is still open.")
            if open_suffix:
                text = f"{text} {open_suffix}"
            return text
        return terminal_text

    def _dispatch_pool(self, pool: str, limit: int) -> None:
        if pool == PHONE_POOL and self.phone_runner is None:
            return
        runner = self.phone_runner if pool == PHONE_POOL else self.runner
        while True:
            job = self.store.claim_next(pool, limit)
            if job is None:
                return
            request = self.store.get(job.request_id)
            try:
                run_id, run_url = runner.start(job, request)
            except GitLabError as exc:
                self._gitlab_failed(job, exc)
                return
            except RunnerError as exc:
                self._gitlab_failed(job, GitLabError(0, str(exc)))
                return
            self.store.attach_pipeline(job.id, run_id, run_url)
            log.info("request %s job %s run %s", request.public_id, job.id, run_id)
            request = self.store.get(request.id)
            self._refresh(request)
            self.slack.reply(
                request.slack_channel,
                request.reply_ts,
                f"<@{request.requester}> Execution started for {request.public_id}. "
                f"<{self.page_url(request) or run_url}|Live progress>",
            )

    def poll(self) -> None:
        self.read_reviews()
        for job in self.store.running_with_pipeline():
            runner = self._runner_for(job)
            if runner is None:
                continue
            if not runner.finished(job.pipeline_id):
                self._show_progress(job)
                self._cancel_if_stuck(job)
                continue
            self._progress.pop(job.id, None)
            self._progress_at.pop(job.id, None)
            request = self.store.get(job.request_id)
            result = runner.result(job.pipeline_id, request.tests)
            if request.plan_job_id:
                self._count_by_test(job, result, request.tests)
                self._count_scenarios(job, result)
            if result.status == "cancelled" and not result.report_url:
                # No artifacts to copy: the live page shows what ran, from the log.
                result.report_url = self.page_url(request) if result.total else None
            else:
                self._save_report(job, request)  # before the page stops refreshing
            if not self.store.complete(job.id, result.status, result.to_json(), result.report_url, result.reason):
                continue
            request = self.store.get(job.request_id)
            log.info("request %s job %s finished %s", request.public_id, job.id, result.status)
            text = self._outcome_text(request, job, format_result(request, result, job.pipeline_url, job))
            if request.status not in ("queued", "running"):
                text = with_run_links(text, request.public_id, self.public_url)
            followers = [u for u in self.store.followers(request.id) if u != request.requester]
            if followers:
                text += "\n\nAlso for: " + " ".join(f"<@{u}>" for u in followers)
            self.slack.reply(request.slack_channel, request.reply_ts, text)
            self._saved_and_bug(request, result)
            if request.auto_mode and result.status == "failed" and not request.plan_job_id:
                self.continue_auto(request, bugfix.describe_bug(result))
            if request.ai_part == 2 and request.status not in ("queued", "running"):
                self._combined_reply(request, result)
            if request.status not in ("queued", "running"):
                self._finish_running_stage("request", request.id, "qa")
                self.pipeline.enqueue_request(request, "reporting")
            self._release_spec_agent(request)
            self._refresh_quietly(request)
        self._release_idle_spec_agents()
        self.dispatch()
        self._refresh_queue()
        try:
            self.validator.poll()
        except Exception:
            log.exception("plan poll failed")

    def _recent_same_request(self, platforms: list[str] | None = None, application: str | None = None):
        minutes = load_catalog().get("duplicate_window_minutes", 60)
        since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
        return self.store.latest_matching(self.suite, since, platforms, application)

    def _show_duplicate(self, user_id: str, channel: str, message_ts: str, same, links: dict | None,
                        selection: dict | None = None) -> None:
        """Closes the form with a card; if Slack refuses it, the answer goes in the thread instead."""
        try:
            self.slack.update_message(channel, message_ts, f"{same.public_id} was already requested",
                                      build_duplicate(same, user_id, links, selection))
        except Exception:
            log.exception("could not replace form %s", message_ts)
            text = duplicate_text(same, user_id)
            if links:
                shown = [(label, url) for label, url in duplicate_choices(same, links) if label != "Run anyway"]
                if shown:
                    text += "\n" + " · ".join(f"<{url}|{label}>" for label, url in shown)
            self.slack.reply(channel, message_ts, text)

    def _cancel_if_stuck(self, job) -> None:
        """A run asked to stop that is still going after STOP_SECONDS (a hung test) is cancelled outright."""
        runner = self._runner_for(job)
        hard_cancel = getattr(runner, "hard_cancel", None) if runner else None
        asked = job.cancel_requested_at and datetime.fromisoformat(job.cancel_requested_at)
        if not (hard_cancel and asked) or (datetime.now(timezone.utc) - asked).total_seconds() < STOP_SECONDS:
            return
        try:
            hard_cancel(job.pipeline_id)
        except GitLabError as exc:
            log.warning("job %s hard cancel refused %s", job.id, exc.status)

    def _save_report(self, job, request) -> None:
        """Best effort: the report is copied here so people without GitLab access can open it."""
        runner = self._runner_for(job)
        save = getattr(runner, "save_report", None) if runner else None
        if not (save and self.reports_dir):
            return
        try:
            save(job.pipeline_id, Path(self.reports_dir) / request.public_id)
        except Exception:
            log.exception("request %s report not saved", request.public_id)

    def follow(self, public_id: str, user_id: str, form_ts: str | None = None,
               progress_url: str | None = None) -> str | None:
        request = self.store.get_public(public_id)
        if request is None:
            return "That request does not exist."
        if request.status not in ("queued", "running"):
            return f"{public_id} has already finished. Its result is in the thread."
        self.store.add_follower(request.id, user_id)
        if form_ts and self.store.by_form(self.channel, form_ts) is None:
            try:
                self.slack.update_message(self.channel, form_ts, f"Following {public_id}",
                                          build_following(request, user_id, progress_url))
            except Exception:
                log.exception("could not replace form %s", form_ts)
        return None

    def report_details(self, run_id: int) -> list[str] | None:
        """Request lines for the top of the QualityHub report, as on the Slack summary."""
        request = self.store.by_run(run_id)
        if request is None:
            return None
        try:
            requester = self.slack.user_name(request.requester)
        except Exception:
            requester = request.requester
        suite = self.suite
        app_name = application_label(request.application)
        platforms = ", ".join(name.title() for name in request.platforms) or suite.platform.title()
        return [
            f"{_DOT.get(request.status, '⚪')} {status_label(request.status)} · {app_name} – {suite.test_type_name}"
            f" · Requested by {requester}",
            f"Application: {app_name} · Platforms: {platforms}"
            f" · Coverage: {suite.area_name} · Environment: {suite.environment_name}",
        ]

    def run_title(self, request) -> str:
        return _run_title(request)

    def queued_info(self, job_id: int) -> dict | None:
        job = self.store.job(job_id)
        if job is None or job.status != "queued":
            return None
        request = self.store.get(job.request_id)
        note = f"Queued · position {self.store.queue_position(job.id, job.pool)}"
        running = self.store.running_with_pipeline()
        if running:
            ahead = self.store.get(running[0].request_id)
            note += f" · waiting for {ahead.public_id} (started {_clock(ahead.started_at)})"
        return {"title": f"{request.public_id} · {_run_title(request)}", "note": note,
                "tests": request.tests, "plan": plan_info(request)}

    def cancel(self, user_id: str, channel: str, message_ts: str) -> str | None:
        """Returns a message for the user when nothing was cancelled."""
        request = self.store.by_form(channel, message_ts)
        if request is None:
            return "There is no request on this message."
        if user_id != request.requester:
            return f"Only <@{request.requester}> can cancel {request.public_id}."
        jobs = self.store.jobs(request.id)
        queued = [job for job in jobs if job.status == "queued"]
        to_stop = [job for job in jobs
                   if job.status == "running" and job.pipeline_id and not job.cancel_requested_at]
        if not queued and not to_stop:
            if any(job.status == "running" and job.cancel_requested_at for job in jobs):
                return f"{request.public_id} is already stopping."
            if request.status == "cancelled":
                return f"{request.public_id} is already cancelled."
            return f"{request.public_id} has already finished."
        cancelled_queued = False
        for job in queued:
            if self.store.cancel_queued(job.id):
                log.info("request %s job %s cancelled while queued", request.public_id, job.id)
                cancelled_queued = True
        stopped = []
        refused = []
        for job in to_stop:
            runner = self._runner_for(job, web_fallback=True)
            try:
                graceful = runner.cancel(job.pipeline_id)
            except GitLabError as exc:
                log.info("request %s job %s cancel refused %s", request.public_id, job.id, exc.status)
                refused.append((job, exc.status))
                continue
            log.info("request %s job %s pipeline %s cancel sent", request.public_id, job.id, job.pipeline_id)
            self.store.mark_cancelling(job.id)
            stopped.append(graceful)
        if refused and not stopped:
            if cancelled_queued:
                self._refresh_quietly(self.store.get(request.id))
                self._refresh_queue()
            return f"Could not cancel {request.public_id}: GitLab answered {refused[-1][1]}."
        if refused:
            self._refresh_quietly(self.store.get(request.id))
            if cancelled_queued:
                self._refresh_queue()
            named = " and ".join(f"{job.platform} job" for job, _ in refused)
            codes = ", ".join(dict.fromkeys(str(code) for _, code in refused))
            return f"Could not cancel the {named} on {request.public_id}: GitLab answered {codes}."
        if stopped:
            self._refresh_quietly(request)
            graceful = all(stopped)
            text = (f"Stopping {request.public_id} after the current test. The report follows." if graceful
                    else f"Cancelling {request.public_id}. The run is stopping.")
            self.slack.reply(channel, request.reply_ts, text)
            if cancelled_queued:
                self._refresh_queue()
            return None
        if cancelled_queued:
            request = self.store.get(request.id)
            self._refresh(request)
            if all(job.status == "queued" for job in jobs):
                text = f"{request.public_id} cancelled before it started."
            else:
                named = " and ".join(f"{job.platform} job" for job in queued)
                text = f"Dropped the queued {named} on {request.public_id}. {status_label(request.status)}."
            self.slack.reply(channel, request.reply_ts, text)
            self._refresh_queue()
            return None
        if any(job.status == "running" and job.cancel_requested_at for job in jobs):
            return f"{request.public_id} is already stopping."
        if request.status == "cancelled":
            return f"{request.public_id} is already cancelled."
        return f"{request.public_id} has already finished."

    def _gitlab_failed(self, job, exc: GitLabError) -> None:
        reason = str(exc)
        request = self.store.get(job.request_id)
        if exc.status in _TRANSIENT:
            outcome = self.store.record_transient_failure(job.id, reason, MAX_TRANSIENT_FAILURES)
            if outcome != "failed":
                log.info("request %s job %s transient gitlab %s", request.public_id, job.id, exc.status)
                return
        else:
            self.store.fail(job.id, reason)
        request = self.store.get(job.request_id)
        log.info("request %s job %s gitlab failure %s", request.public_id, job.id, exc.status)
        self._refresh(request)
        self.slack.reply(
            request.slack_channel,
            request.reply_ts,
            self._outcome_text(request, job, f"<@{request.requester}> {request.public_id} failed. {reason}", reason),
        )

    def _show_progress(self, job) -> None:
        """A running job refreshes the card's test counts at most every PROGRESS_SECONDS."""
        runner = self._runner_for(job)
        live_counts = getattr(runner, "live_counts", None) if runner else None
        now = time.monotonic()
        if not live_counts or now - self._progress_at.get(job.id, now - PROGRESS_SECONDS) < PROGRESS_SECONDS:
            return
        self._progress_at[job.id] = now
        try:
            counts = live_counts(job.pipeline_id, self.store.get(job.request_id).tests)
        except Exception:
            log.warning("job %s progress not read", job.id, exc_info=True)
            return
        shown = dict(self._progress.get(job.id) or {})
        shown.pop("updated", None)
        if not counts or counts == shown:
            return
        self._progress[job.id] = dict(counts, updated=_clock(datetime.now(timezone.utc).isoformat()))
        self._refresh_quietly(self.store.get(job.request_id))

    def _refresh(self, request) -> None:
        request = self.store.get(request.id)
        if request.ai_part == 2:
            return  # the second run of a split validate has no card
        jobs = self.store.jobs(request.id)
        position = None
        if request.status == "queued" and jobs:
            position = self.store.queue_position(jobs[0].id, jobs[0].pool)
        self.slack.update_message(
            request.slack_channel,
            request.form_message_ts,
            summary_text(request),
            build_summary(request, jobs, queue_position=position,
                          progress={j.id: self._progress[j.id] for j in jobs if j.id in self._progress}),
        )

    def _refresh_quietly(self, request) -> None:
        """The parent message is a summary; a failed update must not hide the result."""
        try:
            self._refresh(request)
        except Exception:
            log.exception("request %s parent update failed", request.public_id)

    def _refresh_queue(self) -> None:
        for job in self.store.queued_jobs(self.suite.pool):
            self._refresh(self.store.get(job.request_id))

    def _validate(self, selection: dict) -> str | None:
        """Platforms are decided by the form gate. Anything else still has to be the canary."""
        suite = self.suite
        expected = {
            "team": suite.team_id,
            "environment": suite.environment,
            "test_type": suite.test_type,
        }
        if {key: selection.get(key) for key in expected} != expected or selection.get("application") not in APPLICATIONS:
            return NOT_CONFIGURED
        return None
