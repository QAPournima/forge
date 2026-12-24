"""Same FORGE workflow as Slack, started from an IDE command line."""

from __future__ import annotations

import hmac
import os
import re

from ondemand.catalog import canary_suite
from ondemand.chat_router import ChatRouter
from ondemand.develop import TRIGGER as DEVELOP
from ondemand.ide_chat import IDE_CHANNEL, IdeChat
from ondemand.service import _TRIGGER
from ondemand.specify import TRIGGER as SPECIFY
from ondemand.support import TRIGGER as SUPPORT
from ondemand.support import merge_details
from ondemand.validate import TRIGGER as VALIDATE

HELP = """FORGE from the IDE command line. Start the server first.

  qualityhub
  qualityhub validate <ticket or merge request>
  qualityhub develop <ticket>
  qualityhub specify <specification>
  qualityhub support <what the customer hit>

Reviews, the same as Slack thread replies:
  qualityhub start
  qualityhub start --auto
  qualityhub approve
  qualityhub yes
  qualityhub no
  qualityhub change: <what should change>
  qualityhub skip
  qualityhub details <account, test data, or more steps>
  qualityhub status
  qualityhub aidlc
  qualityhub aidlc SPEC-12

Slash commands in the FORGE session:
  /help  /exit  /quit  /q  /model  /status  /aidlc  /session  /clear

Windows: bin\\qualityhub.cmd
Mac: bin/qualityhub
"""

_AUTO = re.compile(r"(?:^|\s)--auto(?:\s|$)", re.IGNORECASE)
_CHANGE = re.compile(r"^(?:change:?\s+)(.+)$", re.IGNORECASE | re.DOTALL)
_DETAILS = re.compile(r"^details\b(.*)$", re.IGNORECASE | re.DOTALL)
_LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}


def ide_allowed(host: str, given_token: str = "") -> bool:
    """Local IDE calls stay on this machine. A token is required when one is set."""
    expected = os.environ.get("FORGE_IDE_TOKEN", "").strip()
    if expected:
        return bool(given_token) and hmac.compare_digest(expected, given_token)
    return (host or "") in _LOCAL_HOSTS


def ide_chat(service) -> IdeChat:
    slack = service.slack
    if isinstance(slack, ChatRouter):
        return slack.ide
    return IdeChat(service.store)


def run_ide_command(service, text: str, user: str, auto: bool = False,
                    email: str = "", password: str = "") -> dict:
    user = (user or os.environ.get("FORGE_IDE_USER") or "ide-user").strip() or "ide-user"
    raw = (text or "").strip()
    auto = auto or bool(_AUTO.search(raw))
    raw = _AUTO.sub(" ", raw).strip()
    if not raw or raw.lower() in {"help", "/help", "qualityhub help", "/qualityhub help"}:
        return _result(True, HELP)

    sentence = raw if re.match(r"^\s*/?qualityhub\b", raw, re.IGNORECASE) else f"qualityhub {raw}"
    body = re.sub(r"^\s*/?qualityhub\b", "", sentence, flags=re.IGNORECASE).strip()
    chat = ide_chat(service)

    if not body:
        return _open_form(service, chat, user)
    if body.lower() == "aidlc" or body.lower().startswith("aidlc "):
        from ondemand.aidlc import setup_aidlc
        return setup_aidlc(service, user, email, password, body[5:].strip(), auto)
    if body.lower() == "status":
        return _status(service, chat, user)
    if body.lower() == "start":
        return _start(service, chat, user, auto)
    if body.lower() in {"approve", "yes", "ok"}:
        return _review(service, chat, user, "approve" if body.lower() != "yes" else "yes")
    if body.lower() in {"skip", "no", "cancel"}:
        return _review(service, chat, user, "skip" if body.lower() != "no" else "no")
    change = _CHANGE.match(body)
    if change:
        return _review(service, chat, user, "change", change.group(1).strip())
    details = _DETAILS.match(body)
    if details:
        return _support_details(service, chat, user, details.group(1).strip())

    message = _user_message(chat, user, sentence)
    supported = SUPPORT.match(sentence)
    if supported:
        service.begin_support(IDE_CHANNEL, message, supported.group(1))
        return _thread(chat, user, message["ts"], "Support replay finished in this IDE thread.")
    specified = SPECIFY.match(sentence)
    if specified:
        service.begin_specify(IDE_CHANNEL, message, specified.group(1))
        row = _latest_spec(service, user)
        if auto and row and row["status"] == "choose":
            error = service.start_specify(user, str(row["id"]), True)
            if error:
                return _thread(chat, user, message["ts"], error, ok=False)
            return _thread(chat, user, message["ts"], "Specification started with auto mode.")
        return _thread(
            chat, user, message["ts"],
            "Specification is ready. Run qualityhub start, or qualityhub start --auto.",
        )
    developed = DEVELOP.match(sentence)
    if developed:
        service.begin_develop(IDE_CHANNEL, message, developed.group(1))
        return _thread(chat, user, message["ts"], "Development plan is ready. Run qualityhub approve, change, or skip.")
    found = VALIDATE.match(sentence)
    if found:
        service.validator.start(IDE_CHANNEL, message, found.group(1))
        return _thread(chat, user, message["ts"], "Validate form is ready. Run qualityhub start.")
    if _TRIGGER.match(sentence):
        return _open_form(service, chat, user)
    return _result(False, "Say qualityhub, qualityhub validate, qualityhub develop, qualityhub specify, qualityhub support, or qualityhub aidlc.")


def _open_form(service, chat: IdeChat, user: str) -> dict:
    ts = service.post_form(requester=user, channel=IDE_CHANNEL)
    return _thread(chat, user, ts, "Test form is ready. Run qualityhub start.")


def _start(service, chat: IdeChat, user: str, auto: bool) -> dict:
    spec = _latest_spec(service, user)
    if spec and spec["status"] == "choose":
        error = service.start_specify(user, str(spec["id"]), auto)
        if error:
            return _thread(chat, user, spec["thread_ts"], error, ok=False)
        return _thread(chat, user, spec["thread_ts"], "Specification started.")
    form = _latest_validate_form(service, user)
    if form:
        error = service.start_validate_from_form(user, IDE_CHANNEL, form["message_ts"], {
            "refs": form["source_text"],
            "team": service.suite.team_id,
            "application": "auto",
            "platforms": ["web"],
            "auto": auto,
        })
        if error:
            return _thread(chat, user, form["source_ts"], error, ok=False)
        return _thread(chat, user, form["source_ts"], "Validate run started.")
    opened = _latest_form(service, user)
    if opened:
        suite = canary_suite()
        result = service.run_from_form(user, IDE_CHANNEL, opened["message_ts"], {
            "team": suite.team_id,
            "application": suite.application_id,
            "platforms": [suite.platform],
            "environment": suite.environment,
            "test_type": suite.test_type,
            "auto": auto,
        })
        if result.error:
            return _thread(chat, user, opened["message_ts"], result.error, ok=False)
        return _thread(chat, user, opened["message_ts"], f"{result.public_id} {result.status}.")
    return _result(False, "Nothing is waiting to start. Run a qualityhub command first.")


def _review(service, chat: IdeChat, user: str, decision: str, note: str = "") -> dict:
    spec = _latest_spec(service, user)
    if spec and spec["status"] in {
        "prd", "WAITING_PRD_APPROVAL", "tickets", "code", "note_prd", "note_tickets", "note_code", "offer_qa",
    }:
        mapped = decision
        if spec["status"] == "offer_qa":
            mapped = "yes" if decision in {"approve", "yes"} else "no" if decision in {"skip", "no"} else decision
        error = service.specify_review(user, str(spec["id"]), mapped, note)
        _mark_seen(service, spec, chat)
        if error:
            return _thread(chat, user, spec["thread_ts"], error, ok=False)
        return _thread(chat, user, spec["thread_ts"], "Specification review saved.")
    development = _latest_development(service, user)
    if development and development["status"] in {"plan", "change", "note_plan", "note_change", "offer_test"}:
        mapped = decision
        if development["status"] == "offer_test":
            mapped = "yes" if decision in {"approve", "yes"} else "no" if decision in {"skip", "no"} else decision
        error = service.develop_review(user, str(development["id"]), mapped, note)
        _mark_seen(service, development, chat, kind="development")
        if error:
            return _thread(chat, user, development["thread_ts"], error, ok=False)
        return _thread(chat, user, development["thread_ts"], "Development review saved.")
    bug = _latest_bug(service, user)
    if bug:
        request = service.store.get(bug["request_id"])
        if bug["status"] == "offer_validate":
            if decision in {"approve", "yes"}:
                error = service.start_fix_validation(user, request.public_id)
            else:
                error = service.decline_fix_validation(user, request.public_id)
        else:
            mapped = "approve" if decision in {"approve", "yes"} else "skip" if decision in {"skip", "no"} else decision
            error = service.review_bug(user, request.public_id, mapped, note)
        _mark_seen(service, bug, chat, kind="bug", thread_ts=request.reply_ts or request.thread_ts)
        if error:
            return _thread(chat, user, request.reply_ts or request.thread_ts or "", error, ok=False)
        return _thread(chat, user, request.reply_ts or request.thread_ts or "", "Bug review saved.")
    return _result(False, "Nothing is waiting for a review.")


def _support_details(service, chat: IdeChat, user: str, note: str) -> dict:
    row = _latest_support(service, user)
    if row is None:
        return _result(False, "No support case is open.")
    if not note:
        error = service.support_more(user, str(row["id"]))
        if error:
            return _thread(chat, user, row["thread_ts"], error, ok=False)
        return _thread(chat, user, row["thread_ts"], "Add the missing details with qualityhub details <text>.")
    if row["status"] != "needs_details":
        return _thread(chat, user, row["thread_ts"], "This support case is not waiting for more details.", ok=False)
    case = merge_details(row, note)
    service._run_support(IDE_CHANNEL, row["thread_ts"], user, case, row["id"])
    return _thread(chat, user, row["thread_ts"], "Support replay ran again.")


def _status(service, chat: IdeChat, user: str) -> dict:
    spec = _latest_spec(service, user)
    if spec:
        return _thread(chat, user, spec["thread_ts"], f"Specification {spec['id']} is {spec['status']}.")
    development = _latest_development(service, user)
    if development:
        return _thread(chat, user, development["thread_ts"], f"Development {development['ticket']} is {development['status']}.")
    support = _latest_support(service, user)
    if support:
        return _thread(chat, user, support["thread_ts"], f"Support case {support['id']} is {support['status']}.")
    bug = _latest_bug(service, user)
    if bug:
        request = service.store.get(bug["request_id"])
        return _thread(chat, user, request.reply_ts or "", f"{request.public_id} bug is {bug['status']}.")
    messages = chat.messages(IDE_CHANNEL)
    if messages:
        return _result(True, "Latest IDE messages.", messages[-8:])
    return _result(True, "No IDE work yet. Run qualityhub specify SPEC-12.")


def _user_message(chat: IdeChat, user: str, text: str) -> dict:
    ts = chat._save(IDE_CHANNEL, text, None, user)
    return {"user": user, "ts": ts, "text": text}


def _thread(chat: IdeChat, user: str, thread_ts: str, text: str, ok: bool = True) -> dict:
    messages = chat.messages(IDE_CHANNEL, thread_ts) if thread_ts else chat.messages(IDE_CHANNEL)
    return _result(ok, text, messages)


def _result(ok: bool, text: str, messages: list[dict] | None = None) -> dict:
    return {"ok": ok, "text": text, "messages": messages or []}


def _latest_spec(service, user: str) -> dict | None:
    return _latest(service, "SELECT * FROM specifications WHERE requester = ? AND slack_channel = ? ORDER BY id DESC LIMIT 1", user)


def _latest_development(service, user: str) -> dict | None:
    return _latest(service, "SELECT * FROM developments WHERE requester = ? AND slack_channel = ? ORDER BY id DESC LIMIT 1", user)


def _latest_support(service, user: str) -> dict | None:
    row = _latest(service, "SELECT * FROM support_cases WHERE requester = ? AND slack_channel = ? ORDER BY id DESC LIMIT 1", user)
    return service.store.support_case(row["id"]) if row else None


def _latest_bug(service, user: str) -> dict | None:
    with service.store._lock:
        row = service.store.conn.execute(
            """SELECT bugs.* FROM bugs
               JOIN requests ON requests.id = bugs.request_id
               WHERE bugs.requester = ? AND requests.slack_channel = ?
               ORDER BY bugs.id DESC LIMIT 1""",
            (user, IDE_CHANNEL),
        ).fetchone()
    return dict(row) if row else None


def _latest_validate_form(service, user: str) -> dict | None:
    return _latest(
        service,
        "SELECT * FROM validate_forms WHERE requester = ? AND slack_channel = ? ORDER BY created_at DESC LIMIT 1",
        user,
    )


def _latest_form(service, user: str) -> dict | None:
    return _latest(
        service,
        "SELECT * FROM forms WHERE requester = ? AND slack_channel = ? AND closed_at IS NULL ORDER BY created_at DESC LIMIT 1",
        user,
    )


def _latest(service, sql: str, user: str) -> dict | None:
    with service.store._lock:
        row = service.store.conn.execute(sql, (user, IDE_CHANNEL)).fetchone()
    return dict(row) if row else None


def _mark_seen(service, row: dict, chat: IdeChat, kind: str = "specification", thread_ts: str = "") -> None:
    thread_ts = thread_ts or row.get("thread_ts") or ""
    messages = chat.messages(IDE_CHANNEL, thread_ts)
    if not messages:
        return
    latest = messages[-1]["ts"]
    if kind == "development":
        service.store.update_development(row["id"], seen_ts=latest)
    elif kind == "bug":
        service.store.update_bug(row["id"], seen_ts=latest)
    else:
        service.store.update_specification(row["id"], seen_ts=latest)
