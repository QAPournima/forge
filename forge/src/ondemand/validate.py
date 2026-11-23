"""'qualityhub validate ...' in the channel: the qualityhub-plan CI job makes an AI test plan.

The thread keeps one card: matched tests run right after, otherwise it links the plan page.
"""

import json
import logging
import re
from datetime import datetime, timedelta, timezone

from ondemand import ai_rules
from ondemand.gitlab import GitLabError
from ondemand.mobile_gate import gate_validate, parse_validate
from ondemand.phone import FakePhone
from ondemand.results import _artifacts_url
from ondemand.bugfix import project_for
from ondemand.slack_ui import build_plan_card, build_validate_form
from ondemand.validate_plan import sketch

log = logging.getLogger("ondemand")

PLAN_JOB = "qualityhub-plan"
PLAN_PATH = "qualityhub-plan/plan.json"
TRIGGER = re.compile(r"^\s*/?qualityhub\s+validate\b(.*)$", re.IGNORECASE | re.DOTALL)
_SLACK_LINK = re.compile(r"<(https?://[^|>]+)(?:\|[^>]*)?>")
_DONE = {"success", "failed", "canceled", "skipped"}
PLANS_PER_HOUR = 5  # per person: each plan is one capped AI call
USAGE = "Usage: `qualityhub validate <MR links and/or ticket keys> [data: test data]`"


def _plan_line(result: dict, prefix: str) -> str:
    """The same sentence a live Jira and GitHub read would produce. Links come from the demo records."""
    sources = result.get("sources") or {}
    ticket = sources.get("ticket") or {}
    pull = sources.get("pull_request") or {}
    bits = []
    if ticket.get("key"):
        bits.append(f"<{ticket['url']}|{ticket['key']}> from {ticket.get('tool') or 'Jira'}: "
                    f"{ticket.get('summary') or ticket['key']}")
    if pull.get("url"):
        label = f"{pull.get('repo') or 'change'}#{pull.get('number')}"
        bits.append(f"<{pull['url']}|{label}> on {pull.get('tool') or 'GitHub'}: {pull.get('title') or label}")
    if bits:
        return ". ".join(bits) + ". Matched tests go to Playwright. New gaps are AI-written scenarios."
    return (f"Planning the tests on this machine. Jira project {prefix}. "
            "Saved tests for this application are read first, then the old catalog. "
            "Matched tests go to Playwright. New gaps are AI-written scenarios.")


class Validator:
    def __init__(self, store, gitlab, slack, suite, phone=None):
        self.store = store
        self.gitlab = gitlab
        self.slack = slack
        self.suite = suite
        self.phone = phone if phone is not None else FakePhone(None)
        self.start_run = None  # start_run(plan, result, job, card_ts): set by the service
        self.plan_locally = None  # plan_locally(text) -> result dict, set for the local runner

    def start(self, channel: str, message: dict, request_text: str) -> None:
        text = _SLACK_LINK.sub(r"\1", request_text).strip()
        user = message["user"]
        if not text:
            self.slack.reply(channel, message["ts"], f"<@{user}> {USAGE}")
            return
        if self.plan_locally:
            self._show_form(channel, message, user, text)
            return
        gate = gate_validate(text, self.phone.connected())
        if gate.kind == "ask":
            self.slack.reply(channel, message["ts"], f"<@{user}> {gate.message}")
            return
        if gate.kind == "refuse":
            self.slack.reply(channel, message["ts"], f"<@{user}> {gate.message}")
            return
        if gate.kind == "skip":
            reason = gate.jobs[0].reason if gate.jobs and gate.jobs[0].reason else gate.message
            self.slack.reply(channel, message["ts"], f"<@{user}> {reason}")
            return
        if any(job.platform != "web" for job in gate.jobs):
            self.slack.reply(channel, message["ts"], f"<@{user}> This phone validate waits for the plan job.")
            return
        since = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        if self.store.plans_since(user, since) >= PLANS_PER_HOUR:
            self.slack.reply(channel, message["ts"],
                             f"<@{user}> You asked for {PLANS_PER_HOUR} plans in the last hour. Try again later.")
            return
        _, _, plan_text = parse_validate(text)
        if self.plan_locally:
            self._start_local(channel, message, user, text, plan_text)
            return
        try:
            pipeline = self.gitlab.create_pipeline(self.suite.gitlab_project, self.suite.gitlab_ref, {"QH_VALIDATE": plan_text})
        except GitLabError as exc:
            log.warning("validate %s: pipeline refused %s", message["ts"], exc.status)
            self.slack.reply(channel, message["ts"], f"<@{message['user']}> The plan could not start: GitLab answered {exc.status}.")
            return
        plan_id = self.store.add_plan(channel, message["ts"], message["user"], plan_text, pipeline["id"])
        try:  # the plan is saved: a lost reply must not make the watcher start a second pipeline
            ts = self.slack.reply(channel, message["ts"],
                                  f"<@{user}> Planning the tests: AI reads the MRs and tickets. "
                                  "This usually takes 2–5 min; big MRs or several tickets can take up to 15 min. "
                                  f"Matched automated tests run right after. <{pipeline['web_url']}|Pipeline>")
            self.store.set_plan_card(plan_id, ts)
        except Exception:
            log.exception("validate %s: planning reply not sent", message["ts"])

    def _show_form(self, channel: str, message: dict, user: str, text: str) -> None:
        since = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        if self.store.plans_since(user, since) >= PLANS_PER_HOUR:
            self.slack.reply(channel, message["ts"],
                             f"<@{user}> You asked for {PLANS_PER_HOUR} plans in the last hour. Try again later.")
            return
        blocks = build_validate_form(text, team=self.suite.team_id, application="auto")
        form_ts = self.slack.post_message(channel, "Run tests", blocks, thread_ts=message["ts"])
        self.store.add_validate_form(channel, form_ts, user, message["ts"], text)

    def start_from_form(self, channel: str, user: str, form_ts: str, source_ts: str, text: str,
                        team: str, application: str, jobs, auto: bool | str = False) -> str | None:
        """Start clicked on the validate form. The catalog match and AI rows are planned here."""
        since = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        if self.store.plans_since(user, since) >= PLANS_PER_HOUR:
            return f"You asked for {PLANS_PER_HOUR} plans in the last hour. Try again later."
        result = sketch(text, team, application, getattr(self, "saved_dir", None))
        prefix = project_for(team) or "QH"
        plan_id = self.store.add_plan(channel, source_ts, user, text, 0)
        try:
            self.slack.reply(channel, source_ts, f"<@{user}> {_plan_line(result, prefix)}")
            self.store.set_plan_card(plan_id, form_ts)
        except Exception:
            log.exception("validate %s: local planning reply not sent", source_ts)
            return "The plan could not be posted."
        plan = {"id": plan_id, "requester": user, "slack_channel": channel, "message_ts": source_ts,
                "card_ts": form_ts, "auto": auto}
        if (result.get("tests") or ai_rules.ai_rows(_scenarios(result))) and self.start_run:
            self.start_run(plan, result, {"id": plan_id, "web_url": ""}, form_ts, jobs=jobs, team=team)
        self.store.finish_plan(plan_id, "done")
        return None

    def _start_local(self, channel: str, message: dict, user: str, text: str, plan_text: str) -> None:
        result = self.plan_locally(text)
        plan_id = self.store.add_plan(channel, message["ts"], user, plan_text, 0)
        try:
            ts = self.slack.reply(
                channel, message["ts"],
                f"<@{user}> Planning the tests on this machine. Saved AI tests for this application are read first. "
                "Matched tests run right after.",
            )
            self.store.set_plan_card(plan_id, ts)
        except Exception:
            log.exception("validate %s: local planning reply not sent", message["ts"])
            return
        plan = {"id": plan_id, "requester": user, "slack_channel": channel, "message_ts": message["ts"], "card_ts": ts}
        if (result.get("tests") or ai_rules.ai_rows(_scenarios(result))) and self.start_run:
            self.start_run(plan, result, {"id": plan_id, "web_url": ""}, ts)
        self.store.finish_plan(plan_id, "done")

    def poll(self) -> None:
        for plan in self.store.planning():
            try:
                self._check(plan)
            except Exception:
                log.exception("plan %s check failed", plan["id"])

    def _check(self, plan: dict) -> None:
        project = self.suite.gitlab_project
        if self.gitlab.get_pipeline(project, plan["pipeline_id"])["status"] not in _DONE:
            return
        job = next((j for j in self.gitlab.get_pipeline_jobs(project, plan["pipeline_id"])
                    if j.get("name") == PLAN_JOB), None)
        try:
            result = json.loads(self.gitlab.get_job_artifact(project, job["id"], PLAN_PATH)) if job else None
        except GitLabError as exc:
            if exc.status != 404:
                return  # GitLab hiccup: the artifact is read again on the next poll
            result = None
        except ValueError:
            result = None
        user = f"<@{plan['requester']}>"
        if result is None:
            link = f" <{job['web_url']}|Job log>" if job else ""
            self._card(plan, f"{user} The request could not be planned.{link}")
        elif result.get("error"):
            self._card(plan, f"{user} {_esc(result['error'])}")
        elif (result.get("tests") or ai_rules.ai_rows(_scenarios(result))) and self.start_run:
            self.start_run(plan, result, job, self._card_ts(plan))
        else:
            self.say_not_run(plan, result, job, "0 automated, nothing ran.")
        self.store.finish_plan(plan["id"], "done" if result and not result.get("error") else "failed")
        log.info("plan %s finished", plan["id"])

    def say_not_run(self, plan: dict, result: dict, job: dict, why: str) -> None:
        count = len((result.get("plan") or {}).get("scenarios") or [])
        page = _artifacts_url(job["web_url"], "qualityhub-plan/index.html")
        lines = "".join(f"\n{_esc(line)}" for line in ai_rules.limit_lines(_scenarios(result)))
        self._card(plan, f"<@{plan['requester']}> Planned {count} scenarios for {_esc(result.get('ticket'))} · "
                         f"{why} <{page}|View test plan>{lines}")

    def _card_ts(self, plan: dict) -> str:
        if plan.get("card_ts"):
            return plan["card_ts"]
        ts = self.slack.reply(plan["slack_channel"], plan["message_ts"], f"<@{plan['requester']}> Plan ready.")
        self.store.set_plan_card(plan["id"], ts)
        plan["card_ts"] = ts
        return ts

    def _card(self, plan: dict, text: str) -> None:
        self.slack.update_message(plan["slack_channel"], self._card_ts(plan), text, build_plan_card(text))


def _scenarios(result: dict) -> list:
    return [s for s in (result.get("plan") or {}).get("scenarios") or [] if isinstance(s, dict)]


def _esc(value) -> str:
    """Plan text comes from tickets, MRs and the model: shown as text, never as Slack mentions or links."""
    return str(value or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
