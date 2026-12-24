"""Workspace chat: the same FORGE flow, started from the signed-in workspace."""

from __future__ import annotations

import re

from ondemand.ide import _latest_bug, _latest_development, _latest_spec, _latest_support, ide_chat, run_ide_command
from ondemand.ide_chat import WORKSPACE_PREFIX
from ondemand.specify import NOTE_STATUSES as SPEC_NOTES
from ondemand.develop import NOTE_STATUSES as DEV_NOTES
from ondemand.slack_ui import with_run_links
from ondemand import bugfix

_COMMANDS = {
    "help", "/help", "qualityhub", "start", "approve", "yes", "ok", "skip", "no", "cancel",
    "status", "aidlc",
}


def _user_id(user: dict) -> str:
    return str(user.get("user_id") or user.get("id") or "")


def workspace_channel(user: dict) -> str:
    return f"{WORKSPACE_PREFIX}{_user_id(user)}"


def workspace_requester(user: dict) -> str:
    return str(user.get("email") or "").strip().lower() or f"workspace-{_user_id(user)}"


def workspace_person(user: dict) -> str:
    name = str(user.get("name") or "").strip()
    email = str(user.get("email") or "").strip()
    return name or email


def chat_history(service, user: dict) -> dict:
    chat = ide_chat(service)
    channel = workspace_channel(user)
    public_url = getattr(service, "public_url", "") or ""
    messages = [_with_finished_links(message, public_url) for message in chat.messages(channel)]
    return {
        "ok": True,
        "channel": channel,
        "requester": workspace_person(user),
        "messages": messages,
        "waiting": _waiting_prompt(service, user, messages),
    }


def send_chat(service, user: dict, text: str) -> dict:
    raw = (text or "").strip()
    if not raw:
        return {"ok": False, "text": "Write a message or choose a button.", "messages": chat_history(service, user)["messages"]}
    note = _apply_waiting_note(service, user, raw)
    if note is not None:
        return note
    chat = ide_chat(service)
    channel = workspace_channel(user)
    before = chat.latest_id()
    result = run_ide_command(
        service,
        raw,
        workspace_requester(user),
        email=str(user.get("email") or ""),
        source="workspace",
        channel=channel,
    )
    replies = chat.new_replies(before, channel)
    if result.get("text") and not replies:
        chat._save(channel, result.get("text") or "", None, "forge")
    history = chat_history(service, user)
    history["ok"] = bool(result.get("ok"))
    history["text"] = result.get("text") or ""
    return history


def chat_action(service, user: dict, body: dict) -> dict:
    from ondemand.app import handle_interaction

    action = str(body.get("action_id") or "").strip()
    if not action:
        return {"ok": False, "text": "Choose a button.", "messages": chat_history(service, user)["messages"]}
    channel = workspace_channel(user)
    requester = workspace_requester(user)
    previous_source = getattr(service, "run_source", "")
    previous_channel = getattr(service, "run_channel", "")
    previous_name = getattr(service, "run_requester_name", "")
    service.run_source = "workspace"
    service.run_channel = channel
    service.run_requester_name = workspace_person(user)
    if getattr(service, "validator", None) is not None:
        service.validator.run_source = "workspace"
    payload = {
        "user": {"id": requester},
        "channel": {"id": channel},
        "message": {"ts": str(body.get("message_ts") or "")},
        "actions": [{
            "action_id": action,
            "value": str(body.get("value") or ""),
            "selected_option": body.get("selected_option") or {},
        }],
        "state": {"values": body.get("values") or {}},
    }
    try:
        error = handle_interaction(service, payload, _workspace_links(service))
    finally:
        service.run_source = previous_source
        service.run_channel = previous_channel
        service.run_requester_name = previous_name
        if getattr(service, "validator", None) is not None:
            service.validator.run_source = previous_source
    history = chat_history(service, user)
    if error:
        history["ok"] = False
        history["text"] = error
        return history
    history["ok"] = True
    history["text"] = "Saved."
    return history


def _workspace_links(service):
    def links(message_ts, request):
        base = getattr(service, "public_url", "") or ""
        progress = ""
        page = getattr(service, "progress_url", None)
        if page:
            progress = page(request) or ""
        return {
            "progress": progress or (f"{base}/r/{request.public_id}" if request is not None else ""),
            "notify": "",
            "run_anyway": "",
        }
    return links


def _with_finished_links(message: dict, public_url: str) -> dict:
    text = str(message.get("text") or "")
    found = re.search(r"(QH-\d+) has finished", text)
    if not found:
        return message
    updated = dict(message)
    updated["text"] = with_run_links(text, found.group(1), public_url)
    return updated


def _waiting_prompt(service, user: dict, messages: list[dict] | None = None) -> str:
    previous = getattr(service, "run_channel", "")
    service.run_channel = workspace_channel(user)
    try:
        requester = workspace_requester(user)
        spec = _latest_spec(service, requester)
        prompt = ""
        if spec and spec["status"] in SPEC_NOTES.values():
            prompt = "Write the change request."
        else:
            development = _latest_development(service, requester)
            if development and development["status"] in DEV_NOTES.values():
                prompt = "Write the change request."
            else:
                bug = _latest_bug(service, requester)
                if bug and bug["status"] in bugfix.NOTE_STATUSES.values():
                    prompt = "Write the change request."
                else:
                    support = _latest_support(service, requester)
                    if support and support["status"] == "needs_details":
                        prompt = "Add the missing support details."
        if not prompt:
            return ""
        last = ""
        if messages:
            last = str(messages[-1].get("text") or "")
        lowered = last.lower()
        if prompt == "Add the missing support details.":
            if any(token in lowered for token in ("support", "detail", "missing", "account to use", "test data")):
                return prompt
            return ""
        if prompt == "Write the change request." and "change" not in lowered:
            return ""
        return prompt
    finally:
        service.run_channel = previous


def _apply_waiting_note(service, user: dict, text: str) -> dict | None:
    lowered = text.lower().lstrip("/")
    first = lowered.split(" ", 1)[0]
    if first in _COMMANDS or lowered.startswith("qualityhub") or lowered.startswith("change") or lowered.startswith("details"):
        return None
    previous = getattr(service, "run_channel", "")
    previous_source = getattr(service, "run_source", "")
    previous_name = getattr(service, "run_requester_name", "")
    channel = workspace_channel(user)
    requester = workspace_requester(user)
    service.run_channel = channel
    service.run_source = "workspace"
    service.run_requester_name = workspace_person(user)
    try:
        spec = _latest_spec(service, requester)
        if spec and spec["status"] in SPEC_NOTES.values():
            chat = ide_chat(service)
            chat._save(channel, text, spec.get("thread_ts") or "", requester)
            error = service.specify_review(requester, str(spec["id"]), "change", text)
            return _note_result(service, user, error, "Change request saved.")
        development = _latest_development(service, requester)
        if development and development["status"] in DEV_NOTES.values():
            chat = ide_chat(service)
            chat._save(channel, text, development.get("thread_ts") or "", requester)
            error = service.develop_review(requester, str(development["id"]), "change", text)
            return _note_result(service, user, error, "Change request saved.")
        bug = _latest_bug(service, requester)
        if bug and bug["status"] in bugfix.NOTE_STATUSES.values():
            request = service.store.get(bug["request_id"])
            thread = (request.reply_ts or request.thread_ts or "") if request else ""
            chat = ide_chat(service)
            chat._save(channel, text, thread, requester)
            error = service.review_bug(requester, request.public_id, "change", text)
            return _note_result(service, user, error, "Change request saved.")
        support = _latest_support(service, requester)
        if support and support["status"] == "needs_details":
            from ondemand.support import merge_details
            chat = ide_chat(service)
            chat._save(channel, text, support.get("thread_ts") or "", requester)
            case = merge_details(support, text)
            service._run_support(channel, support["thread_ts"], requester, case, support["id"])
            return _note_result(service, user, None, "Support replay ran again.")
        return None
    finally:
        service.run_channel = previous
        service.run_source = previous_source
        service.run_requester_name = previous_name


def _note_result(service, user: dict, error: str | None, ok_text: str) -> dict:
    history = chat_history(service, user)
    if error:
        history["ok"] = False
        history["text"] = error
        return history
    history["ok"] = True
    history["text"] = ok_text
    return history
