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
  clear  cls

Windows: bin\\qualityhub.cmd
Mac: bin/qualityhub
"""

_AUTO = re.compile(r"(?:^|\s)--auto(?:\s|$)", re.IGNORECASE)
_GLUED_AUTO = re.compile(r"(?i)(?<=\w)--auto\b")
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
    slack = getattr(service, "slack", None)
    if isinstance(slack, ChatRouter):
        return slack.ide
    return IdeChat(service.store)


def _chat_channel(service) -> str:
    return str(getattr(service, "run_channel", "") or IDE_CHANNEL)


def _session_person(service, email: str) -> str:
    email = (email or "").strip().lower()
    if not email:
        return ""
    with service.store._lock:
        row = service.store.conn.execute(
            "SELECT name, email FROM users WHERE email = ?",
            (email,),
        ).fetchone()
    if row is None:
        return email if "@" in email else ""
    return (row["name"] or "").strip() or row["email"]


def run_ide_command(service, text: str, user: str, auto: bool = False,
                    email: str = "", password: str = "", source: str = "",
                    channel: str = "") -> dict:
    user = (user or os.environ.get("FORGE_IDE_USER") or "ide-user").strip() or "ide-user"
    previous = getattr(service, "run_source", "")
    previous_channel = getattr(service, "run_channel", "")
    previous_name = getattr(service, "run_requester_name", "")
    service.run_source = source if source in {"ide", "terminal", "workspace"} else ""
    service.run_channel = channel or IDE_CHANNEL
    service.run_requester_name = _session_person(service, email) or previous_name
    if getattr(service, "validator", None) is not None:
        service.validator.run_source = service.run_source
    try:
        return _run_ide_command(service, text, user, auto, email, password)
    finally:
        service.run_source = previous
        service.run_channel = previous_channel
        service.run_requester_name = previous_name
        if getattr(service, "validator", None) is not None:
            service.validator.run_source = previous


def _run_ide_command(service, text: str, user: str, auto: bool = False,
                     email: str = "", password: str = "") -> dict:
    raw = _GLUED_AUTO.sub(" --auto", (text or "").strip())
    auto = auto or bool(_AUTO.search(raw))
    raw = _AUTO.sub(" ", raw).strip()
    if not raw or raw.lower() in {"help", "/help", "qualityhub help", "/qualityhub help"}:
        result = _result(True, HELP)
        result["latest_id"] = ide_chat(service).latest_id()
        return result

    sentence = raw if re.match(r"^\s*/?qualityhub\b", raw, re.IGNORECASE) else f"qualityhub {raw}"
    body = re.sub(r"^\s*/?qualityhub\b", "", sentence, flags=re.IGNORECASE).strip()
    chat = ide_chat(service)
    before = chat.latest_id()
    result = _dispatch(service, chat, user, sentence, body, auto, email, password)
    result["messages"] = chat.new_replies(before, _chat_channel(service))
    result["latest_id"] = chat.latest_id()
    result["channel"] = _chat_channel(service)
    return result


def ide_progress(service, after_id: int = 0) -> dict:
    """New FORGE lines and the stored status of queued or running IDE requests."""
    chat = ide_chat(service)
    latest = chat.latest_id()
    messages = [] if after_id < 0 else chat.new_replies(max(0, after_id))
    active = _active_progress(service)
    return {
        "latest_id": latest,
        "messages": messages,
        "active": active,
        "line": _progress_line(active),
    }


def plain_chat(text: str) -> str:
    """Turn Slack markup into a simple terminal line."""
    value = str(text or "")
    value = re.sub(r"<([^|>]+)\|([^>]+)>", r"\2 (\1)", value)
    value = re.sub(r"<@([^>]+)>", r"\1", value)
    value = value.replace(":red_circle:", "Failed").replace(":large_green_circle:", "Passed")
    value = value.replace("Failed Failed", "Failed").replace("Passed Passed", "Passed")
    value = re.sub(r"\*([^*]+)\*", r"\1", value)
    value = re.sub(r"^ide-user\s+", "", value.strip())
    return _simple_terminal(value)


def _simple_terminal(text: str) -> str:
    """Keep terminal updates in plain English. Slack copy stays unchanged."""
    value = " ".join(str(text or "").split())
    started = re.search(
        r"Execution started for (QH-\d+)\.\s*(?:Live progress\s*)?\(?(https?://[^)\s]+)\)?",
        value,
        re.IGNORECASE,
    )
    if started:
        return f"Tests started for {started.group(1)}. Follow live progress: {started.group(2)}"
    finished = re.search(
        r"(?:Your on-demand test execution )?(QH-\d+) has finished:\s*(.+)$",
        value,
        re.IGNORECASE,
    )
    if finished:
        return _finished_line(finished.group(1), finished.group(2))
    counts = re.fullmatch(
        r"(\d+) passed · (\d+) failed · (\d+) skipped(?: \(of (\d+)(?: results| scenarios| automated tests)?\))?",
        value,
    )
    if counts:
        line = f"{counts.group(1)} passed, {counts.group(2)} failed, {counts.group(3)} skipped"
        if counts.group(4):
            line += f", of {counts.group(4)} checks"
        return line + "."
    return value


def _finished_line(public_id: str, status: str) -> str:
    lowered = status.lower()
    if "partial" in lowered:
        return f"{public_id} finished. Some checks passed and some failed."
    if "fail" in lowered:
        return f"{public_id} finished. The checks failed."
    if "pass" in lowered:
        return f"{public_id} finished. All checks passed."
    if "skip" in lowered:
        return f"{public_id} finished. The checks were skipped."
    if "cancel" in lowered:
        return f"{public_id} was cancelled."
    return f"{public_id} finished. Status: {status.strip()}."


def _dispatch(service, chat, user: str, sentence: str, body: str, auto: bool,
              email: str = "", password: str = "") -> dict:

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

    message = _user_message(service, chat, user, sentence)
    supported = SUPPORT.match(sentence)
    if supported:
        service.begin_support(_chat_channel(service), message, supported.group(1))
        return _thread(service, chat, user, message["ts"], "Support replay finished in this IDE thread.")
    specified = SPECIFY.match(sentence)
    if specified:
        service.begin_specify(_chat_channel(service), message, specified.group(1))
        row = _latest_spec(service, user)
        if auto and row and row["status"] == "choose":
            error = service.start_specify(user, str(row["id"]), True)
            if error:
                return _thread(service, chat, user, message["ts"], error, ok=False)
            return _thread(service, chat, user, message["ts"], "Specification started with auto mode.")
        return _thread(
            service, chat, user, message["ts"],
            "Specification is ready. Run qualityhub start, or qualityhub start --auto.",
        )
    developed = DEVELOP.match(sentence)
    if developed:
        service.begin_develop(_chat_channel(service), message, developed.group(1))
        return _thread(service, chat, user, message["ts"], "Development plan is ready. Run qualityhub approve, change, or skip.")
    found = VALIDATE.match(sentence)
    if found:
        service.validator.start(_chat_channel(service), message, found.group(1))
        return _thread(service, chat, user, message["ts"], "Validate form is ready. Run qualityhub start.")
    if _TRIGGER.match(sentence):
        return _open_form(service, chat, user)
    return _result(False, "Say qualityhub, qualityhub validate, qualityhub develop, qualityhub specify, qualityhub support, or qualityhub aidlc.")


def _open_form(service, chat: IdeChat, user: str) -> dict:
    ts = service.post_form(requester=user, channel=_chat_channel(service))
    return _thread(service, chat, user, ts, "Test form is ready. Run qualityhub start.")


def _start(service, chat: IdeChat, user: str, auto: bool) -> dict:
    spec = _latest_spec(service, user)
    if spec and spec["status"] == "choose":
        error = service.start_specify(user, str(spec["id"]), auto)
        if error:
            return _thread(service, chat, user, spec["thread_ts"], error, ok=False)
        return _thread(service, chat, user, spec["thread_ts"], "Specification started.")
    form = _latest_validate_form(service, user)
    if form:
        error = service.start_validate_from_form(user, _chat_channel(service), form["message_ts"], {
            "refs": form["source_text"],
            "team": service.suite.team_id,
            "application": "auto",
            "platforms": ["web"],
            "auto": auto,
        })
        if error:
            return _thread(service, chat, user, form["source_ts"], error, ok=False)
        return _thread(service, chat, user, form["source_ts"], "Validate run started.")
    opened = _latest_form(service, user)
    if opened:
        suite = canary_suite()
        result = service.run_from_form(user, _chat_channel(service), opened["message_ts"], {
            "team": suite.team_id,
            "application": suite.application_id,
            "platforms": [suite.platform],
            "environment": suite.environment,
            "test_type": suite.test_type,
            "auto": auto,
        })
        if result.error:
            return _thread(service, chat, user, opened["message_ts"], result.error, ok=False)
        return _thread(service, chat, user, opened["message_ts"], f"{result.public_id} {result.status}.")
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
            return _thread(service, chat, user, spec["thread_ts"], error, ok=False)
        return _thread(service, chat, user, spec["thread_ts"], "Specification review saved.")
    development = _latest_development(service, user)
    if development and development["status"] in {"plan", "change", "note_plan", "note_change", "offer_test"}:
        mapped = decision
        if development["status"] == "offer_test":
            mapped = "yes" if decision in {"approve", "yes"} else "no" if decision in {"skip", "no"} else decision
        error = service.develop_review(user, str(development["id"]), mapped, note)
        _mark_seen(service, development, chat, kind="development")
        if error:
            return _thread(service, chat, user, development["thread_ts"], error, ok=False)
        return _thread(service, chat, user, development["thread_ts"], "Development review saved.")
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
            return _thread(service, chat, user, request.reply_ts or request.thread_ts or "", error, ok=False)
        return _thread(service, chat, user, request.reply_ts or request.thread_ts or "", "Bug review saved.")
    return _result(False, "Nothing is waiting for a review.")


def _support_details(service, chat: IdeChat, user: str, note: str) -> dict:
    row = _latest_support(service, user)
    if row is None:
        return _result(False, "No support case is open.")
    if not note:
        error = service.support_more(user, str(row["id"]))
        if error:
            return _thread(service, chat, user, row["thread_ts"], error, ok=False)
        return _thread(service, chat, user, row["thread_ts"], "Add the missing details with qualityhub details <text>.")
    if row["status"] != "needs_details":
        return _thread(service, chat, user, row["thread_ts"], "This support case is not waiting for more details.", ok=False)
    case = merge_details(row, note)
    service._run_support(_chat_channel(service), row["thread_ts"], user, case, row["id"])
    return _thread(service, chat, user, row["thread_ts"], "Support replay ran again.")


def _status(service, chat: IdeChat, user: str) -> dict:
    spec = _latest_spec(service, user)
    if spec:
        return _thread(service, chat, user, spec["thread_ts"], f"Specification {spec['id']} is {spec['status']}.")
    development = _latest_development(service, user)
    if development:
        return _thread(service, chat, user, development["thread_ts"], f"Development {development['ticket']} is {development['status']}.")
    support = _latest_support(service, user)
    if support:
        return _thread(service, chat, user, support["thread_ts"], f"Support case {support['id']} is {support['status']}.")
    bug = _latest_bug(service, user)
    if bug:
        request = service.store.get(bug["request_id"])
        return _thread(service, chat, user, request.reply_ts or "", f"{request.public_id} bug is {bug['status']}.")
    messages = chat.messages(_chat_channel(service))
    if messages:
        return _result(True, "Latest IDE messages.", messages[-8:])
    return _result(True, "No IDE work yet. Run qualityhub specify SPEC-12.")


def _user_message(service, chat: IdeChat, user: str, text: str) -> dict:
    ts = chat._save(_chat_channel(service), text, None, user)
    return {"user": user, "ts": ts, "text": text}


def _thread(service, chat: IdeChat, user: str, thread_ts: str, text: str, ok: bool = True) -> dict:
    messages = chat.messages(_chat_channel(service), thread_ts) if thread_ts else chat.messages(_chat_channel(service))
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
            (user, _chat_channel(service)),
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


def _active_progress(service) -> list[dict]:
    rows = []
    with service.store._lock:
        found = service.store.conn.execute(
            """SELECT requests.id, requests.public_id, requests.status, jobs.id AS job_id, jobs.pipeline_id
               FROM requests LEFT JOIN jobs ON jobs.request_id = requests.id
               WHERE requests.slack_channel = ? AND requests.status IN ('queued', 'running')
               ORDER BY requests.id DESC LIMIT 5""",
            (_chat_channel(service),),
        ).fetchall()
    for row in found:
        item = {
            "public_id": row["public_id"],
            "status": row["status"],
            "counts": None,
        }
        counts = (getattr(service, "_progress", {}) or {}).get(row["job_id"])
        if not counts:
            counts = _live_job_counts(service, row["pipeline_id"] or row["job_id"])
        if counts:
            item["counts"] = {
                "passed": counts.get("passed"),
                "failed": counts.get("failed"),
                "skipped": counts.get("skipped"),
                "done": counts.get("done"),
                "total": counts.get("total"),
                "step": counts.get("step") or "",
            }
        rows.append(item)
    return rows


def _live_job_counts(service, run_id) -> dict | None:
    runner = getattr(service, "runner", None)
    live_counts = getattr(runner, "live_counts", None)
    if not live_counts or not run_id:
        return None
    try:
        return live_counts(run_id)
    except Exception:
        return None


def _progress_line(active: list[dict]) -> str:
    parts = []
    for row in active:
        bit = f"{row['public_id']} · {row['status']}"
        counts = row.get("counts") or {}
        if counts.get("step"):
            bit += f" · {counts['step']}"
        if counts.get("total") is not None and counts.get("passed") is not None:
            bit += (
                f" · {counts['passed']} passed · {counts['failed']} failed"
                f" · {counts['skipped']} skipped · {counts['done']} of {counts['total']}"
            )
        parts.append(bit)
    return " · ".join(parts)


def _latest(service, sql: str, user: str) -> dict | None:
    with service.store._lock:
        row = service.store.conn.execute(sql, (user, _chat_channel(service))).fetchone()
    return dict(row) if row else None


def _mark_seen(service, row: dict, chat: IdeChat, kind: str = "specification", thread_ts: str = "") -> None:
    thread_ts = thread_ts or row.get("thread_ts") or ""
    messages = chat.messages(_chat_channel(service), thread_ts)
    if not messages:
        return
    latest = messages[-1]["ts"]
    if kind == "development":
        service.store.update_development(row["id"], seen_ts=latest)
    elif kind == "bug":
        service.store.update_bug(row["id"], seen_ts=latest)
    else:
        service.store.update_specification(row["id"], seen_ts=latest)
