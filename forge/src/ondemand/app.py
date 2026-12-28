"""Slack endpoints. The request engine does not import Slack types."""

import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import FastAPI, Form, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from ondemand.bugfix import ACTIONS as BUG_ACTIONS
from ondemand.develop import ACTIONS as DEVELOP_ACTIONS
from ondemand.specify import ACTIONS as SPECIFY_ACTIONS
from ondemand.catalog import REVIEW_CHANNEL_ID, canary_suite
from ondemand.progress import plan_info, render_confirm, render_notice
from ondemand.slack_api import verify_signature
from ondemand.slack_ui import duplicate_choices, status_label
from ondemand.start_form import render_start_form


def run_key_for(secret: str, message_ts: str) -> str:
    return hmac.new(secret.encode(), message_ts.encode(), hashlib.sha256).hexdigest()


log = logging.getLogger("ondemand")
_LOCAL_IDE_SIGN_IN = {
    "email": (os.environ.get("FORGE_SESSION_EMAIL") or os.environ.get("FORGE_ADMIN_EMAIL") or "").strip(),
    "password": os.environ.get("FORGE_SESSION_PASSWORD") or os.environ.get("FORGE_ADMIN_PASSWORD") or "",
}


def in_thread(work) -> None:
    """Slack wants an answer within 3 seconds, so GitLab and Slack calls run after it."""
    def run():
        try:
            work()
        except Exception:
            log.exception("background work failed")

    threading.Thread(target=run, daemon=True).start()


def create_app(service, signing_secret: str, run_secret: str = "", requester_id: str = "",
               background=in_thread, runs_dir: str | None = None) -> FastAPI:
    app = FastAPI(title="On-demand Frontend Test")
    reports_dir = getattr(service, "reports_dir", None)
    save_attempts = {}
    if reports_dir:
        # Reports saved when a GitLab run ends, so nobody needs GitLab access to read them.
        app.mount("/reports", StaticFiles(directory=reports_dir, check_dir=False), name="reports")
    if runs_dir:
        # Local runs: pytest.log and the canary report for each job.
        app.mount("/runs", StaticFiles(directory=runs_dir, check_dir=False), name="runs")
        # Lets trace.playwright.dev load a run's trace zip from here.
        app.add_middleware(CORSMiddleware, allow_origins=["https://trace.playwright.dev"], allow_methods=["GET"])

    def authorized(request_body: bytes, request: Request) -> bool:
        return verify_signature(
            request_body,
            request.headers.get("X-Slack-Request-Timestamp", ""),
            request.headers.get("X-Slack-Signature", ""),
            signing_secret,
        )

    def valid(message_ts: str, key: str) -> bool:
        return bool(run_secret and message_ts and hmac.compare_digest(run_key_for(run_secret, message_ts), key))

    def links(message_ts: str, request) -> dict:
        return interaction_links(service, run_secret, message_ts, request)

    def start(message_ts: str, key: str) -> HTMLResponse | None:
        """The signed link. Opening the page does not start a run."""
        if not valid(message_ts, key):
            return HTMLResponse("This run link is not valid.", status_code=403)
        return None

    def submit_run(message_ts: str, key: str, force: bool = False,
                   platforms: list[str] | None = None) -> HTMLResponse:
        denied = start(message_ts, key)
        if denied:
            return denied
        selection = _canary_selection()
        if platforms:
            selection["platforms"] = platforms
        channel = service.store.form_channel(message_ts) or REVIEW_CHANNEL_ID
        result = service.run_from_form(
            service.store.form_requester(channel, message_ts) or requester_id or "unknown",
            channel,
            message_ts,
            selection,
            force=force,
            links=links,
        )
        if result.error:
            return HTMLResponse(result.error, status_code=400)
        if result.duplicate:
            same = service.store.get_public(result.public_id)
            return HTMLResponse(render_notice(
                f"Already {same.status}: {same.public_id}",
                "The same test run was requested recently. Follow it, or start your own run.",
                duplicate_choices(same, links(message_ts, same)),
            ))
        return HTMLResponse(
            f"<h1>{result.public_id} started</h1><p>Status: {result.status}. "
            "Follow the progress in the Slack thread. You can close this tab.</p>"
        )

    def _opened_request(message_ts: str, force: bool) -> bool:
        """A form that already started, or a duplicate of a recent run, still answers on GET."""
        channel = service.store.form_channel(message_ts) or REVIEW_CHANNEL_ID
        if service.store.by_form(channel, message_ts):
            return True
        if service.store.form_closed(channel, message_ts):
            return True
        return not force and service._recent_same_request() is not None

    def _retry_save(request, job) -> bool:
        """A report that could not be copied when the run ended is tried again, at most once a minute."""
        save = getattr(service.runner, "save_report", None)
        if not (save and reports_dir) or time.monotonic() - save_attempts.get(request.id, -60) < 60:
            return False
        save_attempts[request.id] = time.monotonic()
        try:
            return save(job.pipeline_id, Path(reports_dir) / request.public_id)
        except Exception:
            log.exception("request %s report not saved", request.public_id)
            return False

    @app.get("/r/{public_id}", response_class=HTMLResponse)
    def request_page(public_id: str):
        """Live progress while the run is going, then the saved report."""
        request = service.store.get_public(public_id)
        if request is None:
            return HTMLResponse(render_notice(public_id, "No such request.", []), status_code=404)
        if reports_dir and (Path(reports_dir) / public_id / "index.html").exists():
            return RedirectResponse(f"/reports/{public_id}/index.html", status_code=302)
        job = service.store.jobs(request.id)[0]
        active = request.status in ("queued", "running")
        if not active and job.pipeline_id:
            saved = request.status != "cancelled" and _retry_save(request, job)  # GitLab keeps no artifacts then
            if saved:
                return RedirectResponse(f"/reports/{public_id}/index.html", status_code=302)
            report_path = getattr(service.runner, "report_path", None)
            path = report_path(job.pipeline_id, service.report_details(job.pipeline_id)) if report_path else None
            if path:
                return RedirectResponse(f"/runs/{path}", status_code=302)
        queued = service.queued_info(job.id)
        if queued and hasattr(service.runner, "queued_page"):
            return HTMLResponse(service.runner.queued_page(queued["title"], queued["note"], tests=request.tests,
                                                           plan=plan_info(request)))
        page = service.runner.status_page(job.pipeline_id, f"{public_id} · {service.run_title(request)}", active,
                                          tests=request.tests, plan=plan_info(request, finished=not active)) \
            if job.pipeline_id else None
        if page is None:
            return HTMLResponse(render_notice(public_id, status_label(request.status), []))
        return HTMLResponse(page)

    @app.get("/status/{run_id}", response_class=HTMLResponse)
    def status(run_id: int):
        page = getattr(service.runner, "status_page", lambda _: None)(run_id)
        if page is None:
            queued = service.queued_info(run_id) if hasattr(service, "queued_info") else None
            if queued is None or not hasattr(service.runner, "queued_page"):
                return HTMLResponse("No such run.", status_code=404)
            page = service.runner.queued_page(queued["title"], queued["note"], tests=queued["tests"],
                                              plan=queued["plan"])
        return HTMLResponse(page)

    @app.get("/report/{run_id}")
    def report(run_id: int):
        report_path = getattr(service.runner, "report_path", None)
        path = report_path(run_id, service.report_details(run_id)) if report_path else None
        if path is None:
            return HTMLResponse("No report for this run yet.", status_code=404)
        return RedirectResponse(f"/runs/{path}")

    @app.get("/prd/{page_id}", response_class=HTMLResponse)
    def prd_page(page_id: str, v: int = 0):
        """The local PRD. v selects an earlier version of the same page."""
        from ondemand.prd_doc import html_page
        from ondemand.providers import get_confluence_page, list_prd_versions, read_prd_version

        if not re.fullmatch(r"[A-Za-z0-9_-]+", page_id):
            return HTMLResponse("No such PRD.", status_code=404)
        state = service._confluence_dir()
        versions = list_prd_versions(page_id, state)
        try:
            found = read_prd_version(page_id, v, state) if v else get_confluence_page(page_id, state_dir=state)
        except ValueError:
            return HTMLResponse("No such PRD.", status_code=404)
        return HTMLResponse(html_page(
            found["body"], page_id, version=int(found.get("version") or 1), versions=versions,
        ))

    @app.get("/health")
    def health():
        return {"ok": True, "suite": "frontend-canary"}

    @app.get("/run", response_class=HTMLResponse)
    def run_page(ts: str = "", key: str = "", force: str = ""):
        """The Run Tests button opens this. Slack's URL button cannot send the checkboxes, so the phone
        is checked when this form is submitted. A repeat open of a form that already started shows that request."""
        denied = start(ts, key)
        if denied:
            return denied
        if _opened_request(ts, force == "1"):
            return submit_run(ts, key, force=force == "1")
        fields = {"ts": ts, "key": key}
        if force == "1":
            fields["force"] = "1"
        return HTMLResponse(render_start_form(service.suite.application_id, "/run", fields))

    @app.get("/close", response_class=HTMLResponse)
    def close_confirm(ts: str = "", key: str = ""):
        """The form's Cancel button opens this; closing needs the confirm click."""
        if not valid(ts, key):
            return HTMLResponse("This link is not valid.", status_code=403)
        return HTMLResponse(render_confirm("Close this form?", "No test will run from it.", "Close form",
                                           "/close", {"ts": ts, "key": key}))

    @app.post("/close", response_class=HTMLResponse)
    def close_post(ts: str = Form(""), key: str = Form("")):
        if not valid(ts, key):
            return HTMLResponse("This link is not valid.", status_code=403)
        error = service.close_form(service.store.form_channel(ts) or REVIEW_CHANNEL_ID, ts)
        if error:
            return HTMLResponse(render_notice("Not closed", error, []), status_code=400)
        return HTMLResponse(render_notice("Form closed", "No test was run. You can close this tab.", []))

    @app.get("/follow", response_class=HTMLResponse)
    def follow(ts: str = "", key: str = "", id: str = ""):
        # The request id is signed too, so a form's link can only follow the request it was offered.
        if not valid(f"{ts}:{id}", key):
            return HTMLResponse("This link is not valid.", status_code=403)
        same = service.store.get_public(id)
        channel = service.store.form_channel(ts) or REVIEW_CHANNEL_ID
        error = service.follow(id, service.store.form_requester(channel, ts) or requester_id or "unknown",
                               form_ts=ts, progress_url=links(ts, same)["progress"] if same else None)
        if error:
            return HTMLResponse(render_notice(id, error, []), status_code=400)
        return HTMLResponse(render_notice(
            f"You will be notified: {id}",
            "You will be mentioned in its Slack thread when it ends. You can close this tab.",
            [("Live progress", links(ts, service.store.get_public(id))["progress"])],
        ))

    @app.get("/cancel", response_class=HTMLResponse)
    def cancel_confirm(id: str = "", key: str = ""):
        """The requester's private Cancel button opens this; cancelling needs the confirm click."""
        if not valid(f"cancel:{id}", key):
            return HTMLResponse("This link is not valid.", status_code=403)
        return HTMLResponse(render_confirm(f"Cancel {id}?", "Queued: it won't start. Running: it stops.",
                                           f"Cancel {id}", "/cancel", {"id": id, "key": key}))

    @app.post("/cancel", response_class=HTMLResponse)
    def cancel_post(id: str = Form(""), key: str = Form("")):
        # A browser link can't tell who clicked; only the requester is sent this link.
        if not valid(f"cancel:{id}", key):
            return HTMLResponse("This link is not valid.", status_code=403)
        request = service.store.get_public(id)
        if request is None:
            return HTMLResponse(render_notice(id, "No such request.", []), status_code=404)
        try:
            error = service.cancel(request.requester, request.slack_channel, request.form_message_ts)
        except Exception:
            log.exception("request %s cancel page failed", id)
            status = status_label(service.store.get_public(id).status)
            return HTMLResponse(render_notice(f"{id}: {status}", "Cancel was sent, but Slack was not updated.",
                                              [("Request page", links("", request)["progress"])]))
        if error:
            return HTMLResponse(render_notice(id, error, []), status_code=400)
        return HTMLResponse(render_notice(f"{id} cancelled", "You can close this tab.", []))

    @app.post("/run", response_class=HTMLResponse)
    def run_post(ts: str = Form(""), key: str = Form(""), platforms: list[str] = Form([]),
                 force: str = Form("")):
        return submit_run(ts, key, force=force == "1", platforms=platforms)

    @app.post("/mcp")
    async def mcp_rpc(request: Request):
        """JSON-RPC MCP endpoint for an open Claude, OpenCode, or Cursor session."""
        from ondemand.ide import ide_allowed
        from ondemand.mcp import handle_rpc
        host = request.client.host if request.client else ""
        if not ide_allowed(host, request.headers.get("X-Forge-Ide-Token", "")):
            return Response(status_code=403)
        body = await request.json()
        reply = handle_rpc(body)
        return reply or {"jsonrpc": "2.0", "result": {}}

    @app.post("/api/ide/sidebar")
    async def ide_sidebar(request: Request):
        """Session sidebar for the signed-in role. Local IDE calls only."""
        from ondemand.ide import ide_allowed
        from ondemand.session_sidebar import session_sidebar
        host = request.client.host if request.client else ""
        if not ide_allowed(host, request.headers.get("X-Forge-Ide-Token", "")):
            return Response(status_code=403)
        body = await request.json()
        email = str(body.get("email") or "").strip()
        password = str(body.get("password") or "")
        if not email or not password:
            email = email or _LOCAL_IDE_SIGN_IN["email"]
            password = password or _LOCAL_IDE_SIGN_IN["password"]
        data = session_sidebar(
            service.store,
            email,
            password,
            {
                "label": str(body.get("session") or "FORGE"),
                "mode": str(body.get("mode") or "standalone"),
            },
        )
        if data.get("signed_in") and email and password:
            _LOCAL_IDE_SIGN_IN["email"] = email
            _LOCAL_IDE_SIGN_IN["password"] = password
        return data

    @app.post("/api/ide/command")
    async def ide_command(request: Request):
        """Same sentences as Slack, from an IDE terminal. Messages stay on this machine."""
        from ondemand.ide import ide_allowed, run_ide_command
        host = request.client.host if request.client else ""
        if not ide_allowed(host, request.headers.get("X-Forge-Ide-Token", "")):
            return Response(status_code=403)
        body = await request.json()
        return run_ide_command(
            service,
            str(body.get("text") or ""),
            str(body.get("user") or ""),
            auto=bool(body.get("auto")),
            email=str(body.get("email") or ""),
            password=str(body.get("password") or ""),
            source=str(body.get("source") or ""),
        )

    @app.post("/api/ide/progress")
    async def ide_progress_api(request: Request):
        """Later IDE progress lines and the stored status of a running request."""
        from ondemand.ide import ide_allowed, ide_progress
        host = request.client.host if request.client else ""
        if not ide_allowed(host, request.headers.get("X-Forge-Ide-Token", "")):
            return Response(status_code=403)
        body = await request.json()
        try:
            after_id = int(body.get("after_id") or 0)
        except (TypeError, ValueError):
            after_id = 0
        return ide_progress(service, after_id)

    @app.post("/chat/teams")
    async def teams_message(request: Request):
        """A Teams activity, or a plain {text, from} body. Same words as the Slack channel."""
        body = await request.json()
        text = (body.get("text") or "").strip()
        sender = body.get("from") or "teams"
        if isinstance(sender, dict):
            sender = sender.get("id") or "teams"
        message = {"user": str(sender), "ts": f"{time.time():.6f}", "text": text}
        channel = os.environ.get("TEAMS_CHANNEL") or service.channel
        from ondemand.develop import TRIGGER as DEVELOP
        from ondemand.service import _TRIGGER
        from ondemand.specify import TRIGGER as SPECIFY
        from ondemand.support import TRIGGER as SUPPORT
        from ondemand.validate import TRIGGER as VALIDATE
        supported = SUPPORT.match(text)
        if supported:
            service.begin_support(channel, message, supported.group(1))
            return {"ok": True}
        specified = SPECIFY.match(text)
        if specified:
            service.begin_specify(channel, message, specified.group(1))
            return {"ok": True}
        developed = DEVELOP.match(text)
        if developed:
            service.begin_develop(channel, message, developed.group(1))
            return {"ok": True}
        found = VALIDATE.match(text)
        if found:
            service.validator.start(channel, message, found.group(1))
            return {"ok": True}
        if _TRIGGER.match(text):
            service.post_form(requester=str(sender))
            return {"ok": True}
        return {"ok": False, "text": "Say qualityhub, qualityhub validate, qualityhub develop, qualityhub specify, or qualityhub support."}

    @app.post("/slack/commands")
    async def commands(request: Request):
        body = await request.body()
        if not authorized(body, request):
            return Response(status_code=401)
        form = parse_qs(body.decode())
        channel = (form.get("channel_id") or [REVIEW_CHANNEL_ID])[0]
        background(lambda: service.post_form(channel=channel))
        return {
            "response_type": "ephemeral",
            "text": "Configure the Frontend Test in this Slack channel.",
        }

    @app.post("/slack/interactions")
    async def interactions(request: Request):
        body = await request.body()
        if not authorized(body, request):
            return Response(status_code=401)
        form = parse_qs(body.decode())
        payload = json.loads(form["payload"][0])
        response_url = payload.get("response_url")

        def work_and_answer():
            error = handle_interaction(service, payload, links)
            if error and response_url:
                service.slack.respond(response_url, error)

        background(work_and_answer)
        return Response(status_code=200)

    from ondemand.admin import mount_admin
    from ondemand.workspace import mount_workspace
    mount_admin(app, service)
    mount_workspace(app, service)
    return app


def interaction_links(service, run_secret: str, message_ts: str, request) -> dict:
    """Signed thread links. Run itself is a Slack button and does not use these."""
    base = getattr(service, "public_url", "") or getattr(service.runner, "base_url", "")
    key = run_key_for(run_secret, message_ts)
    return {
        "progress": service.progress_url(request) or f"{base}/r/{request.public_id}",
        "notify": f"{base}/follow?ts={message_ts}&id={request.public_id}"
                  f"&key={run_key_for(run_secret, f'{message_ts}:{request.public_id}')}",
        "run_anyway": f"{base}/run?ts={message_ts}&key={key}&force=1",
    }


def handle_interaction(service, payload: dict, links) -> str | None:
    """Runs the button clicked in the Slack message. Returns an error to show that person."""
    action = (payload.get("actions") or [{}])[0].get("action_id")
    user_id = (payload.get("user") or {}).get("id") or ""
    channel_obj = payload.get("channel") or {}
    channel = channel_obj.get("id") if isinstance(channel_obj, dict) else str(channel_obj or "")
    message_ts = (payload.get("message") or {}).get("ts") or (payload.get("container") or {}).get("message_ts") or ""
    if action == "start_validate":
        return service.start_validate_from_form(user_id, channel, message_ts, _validate_selection(payload))
    if action == "run_tests":
        return service.run_from_form(user_id, channel, message_ts, _selection(payload), links=links).error
    if action == "run_anyway":
        raw = (payload.get("actions") or [{}])[0].get("value") or ""
        try:
            chosen = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            chosen = None
        selection = chosen if isinstance(chosen, dict) and chosen.get("application") else _canary_selection()
        return service.run_from_form(user_id, channel, message_ts, selection, force=True, links=links).error
    if action in ("team", "application"):
        chosen = payload["actions"][0]["selected_option"]["value"]
        values = payload.get("state", {}).get("values", {})
        if service.store.validate_form(channel, message_ts):
            team = chosen if action == "team" else _selected(values, "team")
            application = chosen if action == "application" else _selected(values, "application")
            service.redraw_validate_form(
                channel, message_ts, team, application, _typed(values, "refs"),
                _typed(values, "test_data"), _checked(values, "platforms"), _checked(values, "auto_mode"),
            )
            return None
        run_url = _run_url(payload.get("message", {}).get("blocks", []))
        team = chosen if action == "team" else _selected(values, "team")
        application = chosen if action == "application" else None
        service.redraw_form(channel, message_ts, team, application, run_url, _checked(values, "auto_mode"))
        return None
    if action == "close_form":
        return service.close_form(channel, message_ts)
    if action == "cancel_request":
        return service.cancel(user_id, channel, message_ts)
    if action == "support_more":
        case_id = (payload.get("actions") or [{}])[0].get("value") or ""
        return service.support_more(user_id, case_id)
    if action == "specify_start":
        spec_id = (payload.get("actions") or [{}])[0].get("value") or ""
        values = payload.get("state", {}).get("values", {})
        return service.start_specify(user_id, spec_id, "on" in _checked(values, "auto_mode"))
    if action in SPECIFY_ACTIONS:
        spec_id = (payload.get("actions") or [{}])[0].get("value") or ""
        if action == "specify_yes":
            return service.specify_review(user_id, spec_id, "approve")
        if action == "specify_change":
            return service.specify_review(user_id, spec_id, "ask_change")
        if action == "specify_regenerate":
            return service.specify_review(user_id, spec_id, "regenerate")
        if action == "specify_skip":
            return service.specify_review(user_id, spec_id, "skip")
        if action == "specify_test":
            return service.specify_review(user_id, spec_id, "yes")
        return service.specify_review(user_id, spec_id, "no")
    if action in DEVELOP_ACTIONS:
        dev_id = (payload.get("actions") or [{}])[0].get("value") or ""
        if action == "develop_yes":
            return service.develop_review(user_id, dev_id, "approve")
        if action == "develop_change":
            return service.develop_review(user_id, dev_id, "ask_change")
        if action == "develop_skip":
            return service.develop_review(user_id, dev_id, "skip")
        if action == "develop_test":
            return service.develop_review(user_id, dev_id, "yes")
        return service.develop_review(user_id, dev_id, "no")
    if action in BUG_ACTIONS:
        public_id = (payload.get("actions") or [{}])[0].get("value") or ""
        if action == "create_jira_bug":
            return service.file_bug(user_id, public_id, payload.get("response_url"))
        if action == "fix_it":
            return service.begin_fix(user_id, public_id)
        if action == "start_fix":
            return service.begin_fix(user_id, public_id)
        if action == "review_yes":
            return service.review_bug(user_id, public_id, "approve")
        if action == "review_change":
            return service.review_bug(user_id, public_id, "ask_change")
        if action == "review_skip":
            return service.review_bug(user_id, public_id, "skip")
        if action == "validate_yes":
            return service.start_fix_validation(user_id, public_id)
        if action == "validate_no":
            return service.decline_fix_validation(user_id, public_id)
        return service.decline_bug(user_id, public_id, keep_key=action == "decline_fix")
    return None


def _canary_selection() -> dict:
    suite = canary_suite()
    return {
        "team": suite.team_id,
        "application": suite.application_id,
        "platforms": [suite.platform],
        "environment": suite.environment,
        "test_type": suite.test_type,
    }


def _run_url(blocks: list[dict]) -> str | None:
    """The start link lives on the Run Tests button, so a re-drawn form keeps it."""
    for block in blocks:
        for element in block.get("elements", []):
            if element.get("action_id") == "run_tests":
                return element.get("url")
    return None


def _selected(values: dict, block_id: str) -> str | None:
    chosen = values.get(block_id, {}).get(block_id, {}).get("selected_option")
    return chosen.get("value") if chosen else None


def _checked(values: dict, block_id: str) -> list[str]:
    chosen = values.get(block_id, {}).get(block_id, {}).get("selected_options") or []
    return [item["value"] for item in chosen]


def _typed(values: dict, block_id: str) -> str:
    return values.get(block_id, {}).get(block_id, {}).get("value") or ""


def _validate_selection(payload: dict) -> dict:
    values = payload.get("state", {}).get("values", {})
    suite = canary_suite()
    return {
        "team": _selected(values, "team") or suite.team_id,
        "application": _selected(values, "application") or "auto",
        "platforms": _checked(values, "platforms") or ["web"],
        "refs": _typed(values, "refs"),
        "test_data": _typed(values, "test_data"),
        "auto": "on" in _checked(values, "auto_mode"),
    }


def _selection(payload: dict) -> dict:
    values = payload.get("state", {}).get("values", {})
    suite = canary_suite()
    return {
        "team": _selected(values, "team") or suite.team_id,
        "application": _selected(values, "application"),
        "platforms": _checked(values, "platforms"),
        "environment": _selected(values, "environment"),
        "test_type": _selected(values, "test_type"),
        "auto": "on" in _checked(values, "auto_mode"),
    }
