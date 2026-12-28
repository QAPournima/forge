"""FORGE Workspace Dashboard: engineering work for one workspace."""

from __future__ import annotations

import html
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from ondemand.admin import _audit, _login_page, _require_user, _session_user, _shell
from ondemand.llm_providers import AGENT_ROUTES, effective_route
from ondemand.providers import _live, list_prd_versions, read_prd_version

PLANET_NAMES = {
    "requirements": "Mercury",
    "planning": "Venus",
    "development": "Earth",
    "review": "Mars",
    "qa": "Jupiter",
    "reporting": "Saturn",
}
AGENT_RESPONSIBILITY = {
    "requirements": "Requirements",
    "planning": "Planning",
    "development": "Development",
    "review": "Code review",
    "qa": "Quality assurance",
    "reporting": "Reporting",
}
STAGE_LABELS = {
    "requirements": "Requirements",
    "planning": "Planning",
    "development": "Development",
    "review": "Review",
    "qa": "QA",
    "reporting": "Reporting",
}
APPROVAL_GATES = {
    "requirements": "PRD approval",
    "planning": "Development plan approval",
    "development": "",
    "review": "Merge request approval",
    "qa": "QA decision",
    "reporting": "",
}
AGENT_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .'-]{0,39}")
JIRA_ID_RE = re.compile(r"[A-Z][A-Z0-9]+-\d+")

OPEN_REQUEST = ("queued", "running", "plan", "choose")
COMPLETED_REQUEST = ("passed", "partially_passed")
FAILED_REQUEST = ("failed",)
OPEN_JOB = ("queued", "running")
COMPLETED_JOB = ("passed",)
FAILED_JOB = ("failed",)
COMPLETED_SPEC = ("finished",)
BLOCKED_SPEC = ("stopped",)
COMPLETED_DEV = ("testing",)
BLOCKED_DEV = ("stopped",)
REQUEST_STATUS_GROUPS = {
    "failed": FAILED_REQUEST,
    "completed": COMPLETED_REQUEST,
    "in_progress": OPEN_REQUEST,
}
OPEN_SPEC = (
    "queued", "prd", "WAITING_PRD_APPROVAL", "tickets", "code",
    "note_prd", "note_tickets", "note_code", "offer_qa", "auto",
)
ACTIVE_SPEC = ("prd", "tickets", "code", "auto")
WAITING_SPEC = ("queued", "WAITING_PRD_APPROVAL", "note_prd", "note_tickets", "note_code", "offer_qa")
OPEN_DEV = ("queued", "plan", "change", "note_plan", "note_change", "offer_test")
MOVING_SPEC = ("queued", "auto")
MOVING_DEV = ("queued",)
AWAITING_SPEC = (
    "prd", "WAITING_PRD_APPROVAL", "tickets", "code",
    "note_prd", "note_tickets", "note_code", "offer_qa",
)
AWAITING_DEV = ("plan", "change", "note_plan", "note_change", "offer_test")
AWAITING_BUG = (
    "review_findings", "review_fix", "review_mr",
    "note_findings", "note_fix", "note_mr", "offer_validate",
)
AWAITING_SUPPORT = ("needs_details",)
WORK_TABLES = (
    "requests", "jobs", "specifications", "developments", "support_cases", "bugs", "plans",
)

NAV = (
    ("/workspace", "Dashboard"),
    ("/workspace/projects", "Projects"),
    ("/workspace/requests", "Requests"),
    ("/workspace/specifications", "Specifications & PRDs"),
    ("/workspace/jobs", "Jobs & Tasks"),
    ("/workspace/development", "Development"),
    ("/workspace/agents", "Agent orchestration"),
    ("/workspace/qa", "Quality Center"),
    ("/workspace/approvals", "Reviews & Approvals"),
    ("/workspace/reports", "Reports & Analytics"),
    ("/workspace/integrations", "Integrations"),
    ("/workspace/settings", "Workspace Settings"),
)
PAGE_SIZE = 15

NAV_ICONS = {
    "Dashboard": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><rect x="3.5" y="3.5" width="7" height="7" rx="1.2"/><rect x="13.5" y="3.5" width="7" height="7" rx="1.2"/><rect x="3.5" y="13.5" width="7" height="7" rx="1.2"/><rect x="13.5" y="13.5" width="7" height="7" rx="1.2"/></svg>',
    "Projects": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M4 7.5h16M4 12h16M4 16.5h10"/></svg>',
    "Requests": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M5 6.5h14v11H5z"/><path d="M8 10h8M8 13.5h5"/></svg>',
    "Specifications & PRDs": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M7 4.5h7l4 4V19.5H7z"/><path d="M14 4.5V9h4.5"/></svg>',
    "Jobs & Tasks": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M8 7h12M8 12h12M8 17h12"/><path d="M4.5 7h.01M4.5 12h.01M4.5 17h.01"/></svg>',
    "Development": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="m8 8-4 4 4 4M16 8l4 4-4 4"/></svg>',
    "Agent orchestration": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><rect x="7" y="7" width="10" height="10" rx="2"/><path d="M12 3.5v3.5M12 17v3.5M3.5 12H7M17 12h3.5"/></svg>',
    "Quality Center": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M9 12.5 11 14.5 15.5 9"/><rect x="4.5" y="4.5" width="15" height="15" rx="2"/></svg>',
    "Reviews & Approvals": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M12 3.5 19 6.5v5.2c0 4.2-2.8 7.2-7 8.8-4.2-1.6-7-4.6-7-8.8V6.5L12 3.5z"/></svg>',
    "Reports & Analytics": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M5 19V9M12 19V5M19 19v-7"/></svg>',
    "Integrations": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M8 8h3v3H8zM13 13h3v3h-3z"/><path d="M11 9.5h3.5V13M9.5 11v3.5H13"/></svg>',
    "Workspace Settings": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M12 3.5v2.2M12 18.3v2.2M4.8 7.2l1.9 1.1M17.3 15.7l1.9 1.1"/></svg>',
}


def mount_workspace(app: FastAPI, service) -> None:
    store = getattr(service, "store", None)
    if store is None:
        return

    def signed_page(request: Request, builder):
        user = _session_user(store, request)
        if user is None:
            return HTMLResponse(_workspace_login_page())
        return HTMLResponse(builder(user))

    @app.get("/workspace", response_class=HTMLResponse)
    def overview_page(request: Request):
        return signed_page(request, lambda user: _overview_page(user))

    @app.get("/workspace/bugs")
    def bugs_page():
        return RedirectResponse("/workspace/qa?tab=bugs", status_code=302)

    @app.get("/workspace/{page}", response_class=HTMLResponse)
    def section_page(page: str, request: Request):
        titles = {href.rsplit("/", 1)[-1]: label for href, label in NAV if href != "/workspace"}
        if page not in titles:
            return HTMLResponse("No such workspace page.", status_code=404)
        return signed_page(request, lambda user: _section_page(user, page, titles[page]))

    @app.get("/api/workspace/overview")
    def overview_api(request: Request, workspace_id: int | None = None, project_id: int | None = None,
                     date_from: str = "", date_to: str = ""):
        user, error = _require_user(store, request)
        if error:
            return error
        try:
            payload = overview_payload(store, user, workspace_id, project_id, date_from, date_to)
            payload["active_work"] = [_with_source(row, store, service) for row in payload.get("active_work") or []]
            from ondemand.access import has_permission
            payload["permissions"] = {
                "can_approve": has_permission(store.conn, user["organisation_id"], user["role_key"], "approve_changes"),
                "can_execute": has_permission(store.conn, user["organisation_id"], user["role_key"], "run_agents")
                or has_permission(store.conn, user["organisation_id"], user["role_key"], "run_tests"),
                "can_cancel": has_permission(store.conn, user["organisation_id"], user["role_key"], "run_tests"),
                "can_retry": False,
                "read_only": not (
                    has_permission(store.conn, user["organisation_id"], user["role_key"], "run_agents")
                    or has_permission(store.conn, user["organisation_id"], user["role_key"], "approve_changes")
                ),
            }
            return payload
        except PermissionError as denied:
            return JSONResponse({"error": str(denied)}, status_code=403)
        except KeyError as missing:
            return JSONResponse({"error": f"No such {missing.args[0]}."}, status_code=404)

    @app.get("/api/workspace/records")
    def records_api(request: Request, kind: str = "requests", workspace_id: int | None = None,
                    project_id: int | None = None, date_from: str = "", date_to: str = "",
                    status: str = "", page: int | None = None, page_size: int = PAGE_SIZE):
        user, error = _require_user(store, request)
        if error:
            return error
        try:
            scope = _scope(store, user, workspace_id, project_id, date_from, date_to, status)
            rows = _apply_status(kind, _records(store, scope, kind), status)
            if kind == "specifications":
                rows = [_with_spec_summary(store, _with_jira(row)) for row in rows]
            if kind in {"jobs", "qa", "reports"}:
                rows = [_with_job_links(store, row) for row in rows]
            if kind == "bugs":
                rows = [_with_bug_links(store, row) for row in rows]
            if kind == "support":
                rows = [_with_support_links(store, row) for row in rows]
            rows = [_with_source(row, store, service) for row in rows]
            payload = {"kind": kind, "rows": rows, "filters": scope["filters"], "total": len(rows)}
            if page is not None:
                payload.update(_paginate(rows, page, page_size))
            return payload
        except PermissionError as denied:
            return JSONResponse({"error": str(denied)}, status_code=403)
        except KeyError as missing:
            return JSONResponse({"error": f"No such {missing.args[0]}."}, status_code=404)

    @app.get("/api/workspace/chat")
    def workspace_chat_history(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        from ondemand.workspace_chat import chat_history
        return chat_history(service, user)

    @app.post("/api/workspace/chat")
    async def workspace_chat_send(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Send the chat message as JSON."}, status_code=400)
        from ondemand.workspace_chat import send_chat
        return send_chat(service, user, str(body.get("text") or ""))

    @app.post("/api/workspace/chat/action")
    async def workspace_chat_action(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Send the button click as JSON."}, status_code=400)
        from ondemand.workspace_chat import chat_action
        return chat_action(service, user, body if isinstance(body, dict) else {})

    @app.put("/api/workspace/agent-names")
    async def save_agent_names(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        return JSONResponse(
            {"error": "Agent names and LLM settings are saved on the Admin AI providers page."},
            status_code=403,
        )

    @app.get("/api/workspace/agent-names")
    def read_agent_names(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        with store._lock:
            return {"names": _agent_setting_rows(store, user["organisation_id"])}

    @app.put("/api/workspace/specifications/{spec_id}/jira")
    async def link_specification_jira(spec_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Send the Jira ID as JSON."}, status_code=400)
        try:
            row = _link_specification_jira(store, user, spec_id, body.get("jira_id"))
        except ValueError as invalid:
            return JSONResponse({"error": str(invalid)}, status_code=400)
        except KeyError:
            return JSONResponse({"error": "No such specification."}, status_code=404)
        except PermissionError as denied:
            return JSONResponse({"error": str(denied)}, status_code=403)
        return row

    @app.post("/api/workspace/specifications/{spec_id}/review")
    async def review_specification(spec_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        from ondemand.access import has_permission
        if not has_permission(store.conn, user["organisation_id"], user["role_key"], "approve_changes"):
            return JSONResponse({"error": "This role cannot approve changes."}, status_code=403)
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Send the review as JSON."}, status_code=400)
        try:
            return _review_specification(service, user, spec_id, body)
        except ValueError as invalid:
            return JSONResponse({"error": str(invalid)}, status_code=400)
        except KeyError:
            return JSONResponse({"error": "No such specification."}, status_code=404)
        except PermissionError as denied:
            return JSONResponse({"error": str(denied)}, status_code=403)

    @app.post("/api/workspace/requests/{public_id}/cancel")
    async def cancel_workspace_request(public_id: str, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        try:
            return _workspace_cancel(service, user, public_id)
        except ValueError as invalid:
            return JSONResponse({"error": str(invalid)}, status_code=400)
        except KeyError:
            return JSONResponse({"error": "No such request."}, status_code=404)
        except PermissionError as denied:
            return JSONResponse({"error": str(denied)}, status_code=403)

    @app.get("/api/workspace/specifications/{spec_id}")
    def specification_history(spec_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        try:
            return _specification_history(store, user, spec_id)
        except KeyError:
            return JSONResponse({"error": "No such specification."}, status_code=404)
        except PermissionError as denied:
            return JSONResponse({"error": str(denied)}, status_code=403)


def overview_payload(store, user, workspace_id, project_id, date_from, date_to) -> dict:
    scope = _scope(store, user, workspace_id, project_id, date_from, date_to)
    with store._lock:
        requests = _count(store, "requests", scope)
        completed = _count(store, "requests", scope, COMPLETED_REQUEST)
        in_progress = _count(store, "requests", scope, OPEN_REQUEST)
        failed = _count(store, "requests", scope, FAILED_REQUEST)
        approvals = _approvals(store, scope)
        specs = _count(store, "specifications", scope)
        jobs = _count(store, "jobs", scope)
        developments = _count(store, "developments", scope)
        pipeline = [
            _pipeline_stage("requests", "Requests", "/workspace/requests", requests, completed, failed,
                            "Request records"),
            _pipeline_stage("specifications", "Specifications", "/workspace/specifications", specs,
                            _count(store, "specifications", scope, COMPLETED_SPEC),
                            _count(store, "specifications", scope, BLOCKED_SPEC), "Specification records"),
            _pipeline_stage("jobs", "Jobs", "/workspace/jobs", jobs,
                            _count(store, "jobs", scope, COMPLETED_JOB),
                            _count(store, "jobs", scope, FAILED_JOB), "Job records"),
            _pipeline_stage("development", "Development", "/workspace/development", developments,
                            _count(store, "developments", scope, COMPLETED_DEV),
                            _count(store, "developments", scope, BLOCKED_DEV), "Development records"),
            _pipeline_stage("qa", "Quality Center", "/workspace/qa", jobs,
                            _count(store, "jobs", scope, COMPLETED_JOB),
                            _count(store, "jobs", scope, FAILED_JOB), "QA job records"),
            _pipeline_stage("completed", "Completed", "/workspace/requests?status=completed", completed,
                            completed, 0, "Completed request records"),
        ]
        pipeline[-1]["progress"] = _progress(completed, requests)
        health = _project_health(store, scope)
        agents = _agents(store, scope)
        unlinked = _unlinked_requests(store, scope)
        intervention = [agent for agent in agents if agent["failed"] or agent["waiting"]]
        charts = _kpi_charts(store, scope, approvals)
        board = _request_board(store, scope)
        _attach_workflow_steps(store, board, agents)
        workflow = _task_workflow(agents, board)
        _occupy_agents(agents, workflow.get("lanes") or [])
        stage_queues = _stage_queues(store, scope)
        _occupy_from_stage_queues(agents, stage_queues)
        return {
            "filters": scope["filters"],
            "workspaces": scope["workspaces"],
            "projects": scope["projects"],
            "kpis": {
                "total_requests": requests,
                "completed": completed,
                "in_progress": in_progress,
                "failed": failed,
                "awaiting_approval": len(approvals),
            },
            "kpi_links": {
                "total_requests": "/workspace/requests",
                "completed": "/workspace/requests?status=completed",
                "in_progress": "/workspace/requests?status=in_progress",
                "failed": "/workspace/requests?status=failed",
                "awaiting_approval": "/workspace/approvals",
            },
            "pipeline": pipeline,
            "active_work": _active_work(store, scope),
            "needs_attention": _needs_attention(store, scope),
            "agents": agents,
            "agent_pipeline": _agent_pipeline(agents),
            "workflow": workflow,
            "stage_queues": stage_queues,
            "live_execution": _live_execution(agents, _active_work(store, scope), _activity(store, scope)),
            "request_board": board,
            "agent_outputs": _agent_outputs(store, scope, agents),
            "execution_history": _execution_history(store, scope),
            "can_rename_agents": True,
            "approvals": approvals,
            "activity": _activity(store, scope),
            "project_health": health,
            "kpi_charts": charts,
            "answers": {
                "projects": [
                    {
                        "name": row["name"],
                        "status": row["status"],
                        "progress": row["progress"],
                        "blockers": row["blockers"],
                        "href": row["href"],
                    }
                    for row in health
                ],
                "unlinked_requests": unlinked,
                "blocked_requests": failed,
                "agents_needing_intervention": [
                    {
                        "agent_key": agent["agent_key"],
                        "display_name": agent["display_name"],
                        "state": agent["state"],
                        "href": agent["detail_href"],
                    }
                    for agent in intervention
                ],
                "awaiting_approval": len(approvals),
                "approval_items": [
                    {"title": row["title"], "status": row["status"], "href": row["href"]}
                    for row in approvals[:4]
                ],
                "delivered": completed,
                "delivery_rate": _progress(completed, requests),
            },
            "delivery": {
                "request_failed": failed,
                "job_failed": _count(store, "jobs", scope, FAILED_JOB),
                "qa_failed": _count(store, "jobs", scope, FAILED_JOB),
                "qa_passed": _count(store, "jobs", scope, COMPLETED_JOB),
                "delivered": completed,
            },
            "notes": {
                "project": (
                    "Work is counted for a project only when that record is linked to the project. "
                    "Unlinked work stays on the workspace view."
                ),
                "completed": "Completed counts requests whose jobs have all finished as passed or partially passed.",
                "overdue": "Overdue work is not stored, so project health does not invent an overdue count.",
                "pipeline": "Each stage counts stored records of that type. A stage count is not a unique request count.",
                "status": (
                    "Request status, job execution status, QA result, and delivery status are stored separately. "
                    "A failed request is counted from the request status, not from an agent run."
                ),
                "agents": (
                    "Agent cards count stored work for that route. A separate agent-run table is not stored, "
                    "so these are not independent run counts. Default names are planets. Agent names and LLM routes are saved on the Admin AI providers page."
                ),
                "command_centre": (
                    "This page uses stored work, jobs, and reports. Live execution shows running, queued, "
                    "and finished requests with the stored status. Progress stays Not recorded when it was not stored. "
                    "Retry is not available from this page. Cancel uses the existing request cancel path."
                ),
                "priority": "Priority and assigned agent are not stored on work records.",
                "charts": (
                    "KPI graphs use stored created and finished dates. Each point counts records that "
                    "currently have that status. Status history is not stored."
                ),
            },
        }


def _scope(store, user, workspace_id, project_id, date_from, date_to, status="") -> dict:
    with store._lock:
        workspaces = _allowed_workspaces(store, user)
        if workspace_id:
            if workspace_id not in {row["id"] for row in workspaces}:
                raise PermissionError("That workspace is not available.")
        projects = _allowed_projects(store, user, workspaces, workspace_id)
        if project_id:
            if project_id not in {row["id"] for row in projects}:
                raise PermissionError("That project is not available.")
            project = next(row for row in projects if row["id"] == project_id)
            if workspace_id and project["workspace_id"] != workspace_id:
                raise PermissionError("That project is not in the selected workspace.")
            workspace_id = workspace_id or project["workspace_id"]
        return {
            "organisation_id": user["organisation_id"],
            "workspace_id": workspace_id,
            "project_id": project_id,
            "date_from": date_from,
            "date_to": date_to,
            "workspaces": workspaces,
            "projects": projects,
            "allowed_workspace_ids": [row["id"] for row in workspaces],
            "status": status,
            "filters": {
                "workspace_id": workspace_id,
                "project_id": project_id,
                "date_from": date_from,
                "date_to": date_to,
                "status": status,
            },
        }


def _allowed_workspaces(store, user) -> list[dict]:
    rows = store.conn.execute(
        """SELECT id, slug, name, status FROM workspaces
           WHERE organisation_id = ? AND status != 'removed' ORDER BY id""",
        (user["organisation_id"],),
    ).fetchall()
    if user["role_key"] in {"organisation_admin", "super_admin", "admin"}:
        return [dict(row) for row in rows]
    assigned = [
        row["workspace_id"]
        for row in store.conn.execute(
            "SELECT workspace_id FROM memberships WHERE user_id = ? AND organisation_id = ?",
            (user["user_id"], user["organisation_id"]),
        )
        if row["workspace_id"]
    ]
    if not assigned:
        return [dict(row) for row in rows]
    allowed = set(assigned)
    return [dict(row) for row in rows if row["id"] in allowed]


def _allowed_projects(store, user, workspaces, workspace_id) -> list[dict]:
    workspace_ids = [workspace_id] if workspace_id else [row["id"] for row in workspaces]
    if not workspace_ids:
        return []
    marks = ",".join("?" for _ in workspace_ids)
    rows = store.conn.execute(
        f"""SELECT p.id, p.workspace_id, p.slug, p.name, COALESCE(p.status, 'active') AS status,
                   w.name AS workspace_name
            FROM projects p
            JOIN workspaces w ON w.id = p.workspace_id
            WHERE p.organisation_id = ? AND p.workspace_id IN ({marks})
              AND COALESCE(p.status, 'active') != 'removed' AND w.status != 'removed'
            ORDER BY p.id""",
        (user["organisation_id"], *workspace_ids),
    ).fetchall()
    granted = [
        row["project_id"]
        for row in store.conn.execute(
            "SELECT project_id FROM project_access WHERE user_id = ?", (user["user_id"],)
        )
    ]
    if granted and user["role_key"] not in {"organisation_admin", "super_admin", "admin"}:
        allowed = set(granted)
        return [dict(row) for row in rows if row["id"] in allowed]
    return [dict(row) for row in rows]


def _where(scope, table: str) -> tuple[str, list]:
    clause = ["organisation_id = ?"]
    params: list = [scope["organisation_id"]]
    if scope["workspace_id"]:
        clause.append("workspace_id = ?")
        params.append(scope["workspace_id"])
    elif scope["allowed_workspace_ids"]:
        marks = ",".join("?" for _ in scope["allowed_workspace_ids"])
        clause.append(f"(workspace_id IN ({marks}) OR workspace_id IS NULL)")
        params.extend(scope["allowed_workspace_ids"])
    if scope["project_id"]:
        clause.append("project_id = ?")
        params.append(scope["project_id"])
    if scope["date_from"]:
        clause.append("created_at >= ?")
        params.append(scope["date_from"])
    if scope["date_to"]:
        clause.append("created_at <= ?")
        params.append(scope["date_to"] + "T23:59:59")
    return " AND ".join(clause), params


def _unlinked_requests(store, scope) -> int:
    where, params = _where(scope, "requests")
    row = store.conn.execute(
        f"SELECT COUNT(*) FROM requests WHERE {where} AND project_id IS NULL",
        params,
    ).fetchone()
    return int(row[0] if row else 0)


def _progress(completed: int, total: int):
    if total <= 0:
        return None
    return round((completed / total) * 100)


def _pipeline_stage(key, label, href, count, completed, blocked, unit) -> dict:
    return {
        "key": key,
        "label": label,
        "href": href,
        "count": count,
        "completed": completed,
        "blocked": blocked,
        "progress": _progress(completed, count),
        "unit": unit,
    }


def _apply_status(kind: str, rows: list[dict], status: str) -> list[dict]:
    if not status:
        return rows
    if kind == "requests" and status in REQUEST_STATUS_GROUPS:
        allowed = set(REQUEST_STATUS_GROUPS[status])
        return [row for row in rows if row.get("status") in allowed]
    return [row for row in rows if str(row.get("status") or "") == status]


def _project_names(scope) -> dict:
    return {row["id"]: row["name"] for row in scope["projects"]}


def _day(value) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    if len(raw) >= 10 and raw[4] == "-" and raw[7] == "-":
        return raw[:10]
    try:
        number = float(raw)
    except ValueError:
        return None
    if number > 10_000_000_000:
        number /= 1000
    if number < 1_000_000_000:
        return None
    return datetime.fromtimestamp(number, timezone.utc).date().isoformat()


def _day_range(scope, days: set[str]) -> list[str]:
    start = _day(scope.get("date_from")) or (min(days) if days else None)
    end = _day(scope.get("date_to")) or (max(days) if days else None)
    if not start or not end or start > end:
        return []
    current = datetime.fromisoformat(start).date()
    last = datetime.fromisoformat(end).date()
    span = (last - current).days + 1
    if span > 90:
        current = last - timedelta(days=89)
    labels = []
    while current <= last:
        labels.append(current.isoformat())
        current += timedelta(days=1)
    return labels


def _bucket(rows, day_key, statuses=None) -> dict[str, int]:
    counts: dict[str, int] = {}
    allowed = set(statuses) if statuses else None
    for row in rows:
        if allowed is not None and row.get("status") not in allowed:
            continue
        day = _day(row.get(day_key))
        if not day:
            continue
        counts[day] = counts.get(day, 0) + 1
    return counts


def _series(labels: list[str], counts: dict[str, int]) -> list[int]:
    return [counts.get(day, 0) for day in labels]


def _kpi_charts(store, scope, approvals) -> dict:
    where, params = _where(scope, "requests")
    requests = _rows(
        store,
        f"SELECT status, created_at, finished_at FROM requests WHERE {where}",
        params,
    )
    created_days = {_day(row.get("created_at")) for row in requests}
    finished_days = {_day(row.get("finished_at") or row.get("created_at")) for row in requests if row.get("finished_at") or row.get("status") in COMPLETED_REQUEST + FAILED_REQUEST}
    approval_days = {_day(row.get("updated_at")) for row in approvals}
    days = {day for day in created_days | finished_days | approval_days if day}
    labels = _day_range(scope, days)
    created = _bucket(requests, "created_at")
    finished_rows = [
        {**row, "finished_day": row.get("finished_at") or row.get("created_at")}
        for row in requests
        if row.get("finished_at") or row.get("status") in COMPLETED_REQUEST
    ]
    completed = _bucket(finished_rows, "finished_day", COMPLETED_REQUEST)
    failed = _bucket(requests, "created_at", FAILED_REQUEST)
    in_progress = _bucket(requests, "created_at", OPEN_REQUEST)
    awaiting = {}
    for row in approvals:
        day = _day(row.get("updated_at"))
        if day:
            awaiting[day] = awaiting.get(day, 0) + 1
    status_mix = [
        {"label": "Completed", "value": sum(1 for row in requests if row.get("status") in COMPLETED_REQUEST)},
        {"label": "In progress", "value": sum(1 for row in requests if row.get("status") in OPEN_REQUEST)},
        {"label": "Failed", "value": sum(1 for row in requests if row.get("status") in FAILED_REQUEST)},
    ]
    other = len(requests) - sum(item["value"] for item in status_mix)
    if other:
        status_mix.append({"label": "Other stored statuses", "value": other})
    return {
        "labels": labels,
        "sparklines": {
            "total_requests": _series(labels, created),
            "completed": _series(labels, completed),
            "in_progress": _series(labels, in_progress),
            "failed": _series(labels, failed),
            "awaiting_approval": _series(labels, awaiting),
        },
        "volume": {
            "created": _series(labels, created),
            "finished": _series(labels, _bucket(finished_rows, "finished_day")),
            "failed": _series(labels, failed),
        },
        "status_mix": status_mix,
        "dated_requests": sum(1 for row in requests if _day(row.get("created_at"))),
    }


def _count(store, table: str, scope, statuses: tuple[str, ...] | None = None) -> int:
    where, params = _where(scope, table)
    extra = ""
    if statuses:
        marks = ",".join("?" for _ in statuses)
        extra = f" AND status IN ({marks})"
        params = [*params, *statuses]
    row = store.conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}{extra}", params).fetchone()
    return int(row[0] if row else 0)


def _rows(store, sql: str, params) -> list[dict]:
    return [dict(row) for row in store.conn.execute(sql, params).fetchall()]


def _active_work(store, scope) -> list[dict]:
    items = []
    names = _project_names(scope)
    where, params = _where(scope, "requests")
    for row in _rows(
        store,
        f"""SELECT id, public_id, status, requester, requester_name, project_id, created_at, started_at, finished_at,
                   slack_channel, source
            FROM requests WHERE {where} AND status IN ('queued', 'running', 'plan', 'choose')
            ORDER BY id DESC LIMIT 20""",
        params,
    ):
        item = _work_item("Request", row.get("public_id") or str(row["id"]), "Quality Center", row,
                          f"/r/{row['public_id']}", names)
        item["children"] = []
        items.append(item)
    where, params = _where(scope, "specifications")
    marks = ",".join("?" for _ in MOVING_SPEC)
    for row in _rows(
        store,
        f"""SELECT * FROM specifications WHERE {where} AND status IN ({marks})
            ORDER BY id DESC LIMIT 20""",
        [*params, *MOVING_SPEC],
    ):
        page_id = row.get("prd_page_id") or row.get("confluence_page_id")
        href = f"/prd/{page_id}" if page_id else "/workspace/specifications"
        items.append(_work_item("Specification", row.get("brief") or f"Specification {row['id']}",
                                "Specifications", row, href, names))
    where, params = _where(scope, "developments")
    marks = ",".join("?" for _ in MOVING_DEV)
    for row in _rows(
        store,
        f"""SELECT id, ticket, summary, status, requester, requester_name, project_id, created_at, review_ts, slack_channel
            FROM developments WHERE {where} AND status IN ({marks})
            ORDER BY id DESC LIMIT 20""",
        [*params, *MOVING_DEV],
    ):
        items.append(_work_item("Development", row.get("ticket") or row.get("summary") or str(row["id"]),
                                "Development", row, "/workspace/development", names))
    jobs_by_request = {}
    for row in _rows(
        store,
        f"""SELECT jobs.id, jobs.status, jobs.platform, jobs.project_id, jobs.created_at, jobs.started_at,
                   jobs.finished_at, jobs.report_url, jobs.failure_reason, requests.public_id, requests.requester
            FROM jobs JOIN requests ON requests.id = jobs.request_id
            WHERE jobs.organisation_id = ? AND jobs.status IN ('queued', 'running')
            {"AND jobs.workspace_id = ?" if scope["workspace_id"] else ""}
            {"AND jobs.project_id = ?" if scope["project_id"] else ""}
            ORDER BY jobs.id DESC LIMIT 20""",
        _job_params(scope),
    ):
        href = row.get("report_url") or (f"/r/{row['public_id']}" if row.get("public_id") else "/workspace/jobs")
        child = _work_item("Job", f"{row.get('public_id') or 'Job'} · {row.get('platform')}",
                           "Jobs", row, href, names)
        child.update(_job_live_status(row))
        jobs_by_request.setdefault(row.get("public_id"), []).append(child)
    grouped = []
    used = set()
    for item in items:
        if item["kind"] == "Request":
            item["children"] = jobs_by_request.get(item["title"], [])
            if item["children"]:
                child = item["children"][0]
                item["step"] = child.get("step") or ""
                item["counts"] = child.get("counts")
                if child.get("step"):
                    item["next_action"] = child["step"]
            used.add(item["title"])
        grouped.append(item)
    for public_id, children in jobs_by_request.items():
        if public_id in used:
            continue
        parent = dict(children[0])
        parent["kind"] = "Request"
        parent["title"] = public_id or parent["title"]
        parent["stage"] = "Jobs"
        parent["href"] = f"/r/{public_id}" if public_id else parent["href"]
        parent["children"] = children
        grouped.append(parent)
    return grouped[:30]


def _job_params(scope) -> list:
    params = [scope["organisation_id"]]
    if scope["workspace_id"]:
        params.append(scope["workspace_id"])
    if scope["project_id"]:
        params.append(scope["project_id"])
    return params


def _next_action(status: str) -> str:
    value = str(status or "")
    mapping = {
        "WAITING_PRD_APPROVAL": "Review PRD",
        "note_prd": "Review PRD note",
        "prd": "Review PRD",
        "queued": "Wait for execution",
        "running": "Watch execution",
        "failed": "Open report",
        "offer_validate": "Review bug",
        "offer_qa": "Review QA offer",
        "needs_details": "Add support details",
        "plan": "Review plan",
        "change": "Review change",
        "offer_test": "Review test offer",
    }
    return mapping.get(value, "Open record")


SOURCE_LABELS = {
    "slack": "Slack",
    "ide": "IDE",
    "terminal": "terminal",
    "workspace": "workspace",
}


def source_label(row) -> str:
    """Name the application that started this run, from the stored source."""
    stored = str((row or {}).get("source") or "").strip().lower()
    if stored in SOURCE_LABELS:
        return SOURCE_LABELS[stored]
    if stored in {"from slack", "from ide", "from terminal", "from workspace"}:
        return SOURCE_LABELS[stored.replace("from ", "")]
    channel = str((row or {}).get("slack_channel") or "")
    if channel.startswith("WORKSPACE"):
        return "workspace"
    if channel == "IDE":
        return "IDE"
    if channel:
        return "Slack"
    return "Source not recorded"


def requester_label(row, store=None, service=None) -> str:
    """Show the stored user name or email. Do not invent a name."""
    stored_name = str((row or {}).get("requester_name") or "").strip()
    if stored_name and stored_name.lower() not in {"slack", "ide", "terminal", "workspace"}:
        return stored_name
    requester = str((row or {}).get("requester") or (row or {}).get("assignee") or "").strip()
    if store is not None and requester:
        found = _stored_person(store, requester)
        if found:
            return found
    if "@" in requester:
        return requester
    if service is not None and requester:
        from ondemand.service import _person_name
        found = _person_name(service, requester, str((row or {}).get("slack_channel") or ""))
        if found:
            _cache_person(store, row, found)
            return found
    return "Name not recorded"


def _stored_person(store, requester: str) -> str:
    with store._lock:
        row = store.conn.execute(
            "SELECT name, email FROM users WHERE email = ? OR name = ?",
            (requester.lower(), requester),
        ).fetchone()
    if row is None:
        return ""
    return (row["name"] or "").strip() or row["email"]


def _cache_person(store, row, name: str) -> None:
    if store is None or not name:
        return
    table = ""
    row_id = (row or {}).get("id")
    if (row or {}).get("public_id") and (row or {}).get("form_message_ts"):
        table = "requests"
    elif (row or {}).get("brief") is not None and (row or {}).get("thread_ts") is not None:
        table = "specifications"
    elif (row or {}).get("ticket") is not None:
        table = "developments"
    elif (row or {}).get("request_id") and (row or {}).get("bug_key") is not None or (row or {}).get("details") is not None:
        table = "bugs"
    elif (row or {}).get("problem") is not None:
        table = "support_cases"
    if table and row_id:
        try:
            store.set_requester_name(table, int(row_id), name)
        except Exception:
            return


def _with_source(row: dict, store=None, service=None) -> dict:
    item = dict(row)
    item["source_label"] = source_label(row)
    item["requester_label"] = requester_label(row, store, service)
    if item.get("source") in SOURCE_LABELS.values() or str(item.get("source") or "").startswith("From "):
        item["source"] = item["source_label"]
    return item


def _work_item(kind, title, stage, row, href, names=None) -> dict:
    updated = row.get("finished_at") or row.get("started_at") or row.get("review_ts") or row.get("created_at")
    project_id = row.get("project_id")
    return {
        "kind": kind,
        "title": title,
        "stage": stage,
        "status": row.get("status"),
        "assignee": row.get("requester") or "",
        "project_id": project_id,
        "project": (names or {}).get(project_id) or "Unlinked",
        "priority": None,
        "agent": None,
        "next_action": _next_action(row.get("status")),
        "updated_at": updated,
        "href": href,
        "children": [],
        "step": "",
        "counts": None,
        "source": row.get("source") or "",
        "slack_channel": row.get("slack_channel") or "",
        "requester": row.get("requester") or "",
        "requester_name": row.get("requester_name") or "",
        "source_label": source_label(row),
        "requester_label": requester_label(row),
    }


def _approvals(store, scope) -> list[dict]:
    items = []
    where, params = _where(scope, "specifications")
    marks = ",".join("?" for _ in AWAITING_SPEC)
    for row in _rows(
        store,
        f"""SELECT * FROM specifications WHERE {where} AND status IN ({marks}) ORDER BY id DESC""",
        [*params, *AWAITING_SPEC],
    ):
        page_id = row.get("prd_page_id") or row.get("confluence_page_id")
        href = f"/prd/{page_id}" if page_id else "/workspace/approvals"
        item = _work_item("Specification", row.get("brief") or f"Specification {row['id']}",
                          "Reviews & Approvals", row, href, _project_names(scope))
        item["id"] = row["id"]
        item["reviewable"] = True
        item["prd_href"] = href if page_id else ""
        item["brief"] = row.get("brief") or ""
        item["prd_status"] = row.get("prd_status") or ""
        item["prd_waiting"] = row.get("status") in {"prd", "WAITING_PRD_APPROVAL"}
        items.append(item)
    where, params = _where(scope, "developments")
    marks = ",".join("?" for _ in AWAITING_DEV)
    for row in _rows(
        store,
        f"""SELECT id, ticket, summary, status, requester, requester_name, project_id, created_at, review_ts, slack_channel
            FROM developments WHERE {where} AND status IN ({marks}) ORDER BY id DESC""",
        [*params, *AWAITING_DEV],
    ):
        items.append(_work_item("Development", row.get("ticket") or str(row["id"]),
                                "Reviews & Approvals", row, "/workspace/approvals", _project_names(scope)))
    where, params = _where(scope, "bugs")
    marks = ",".join("?" for _ in AWAITING_BUG)
    for row in _rows(
        store,
        f"""SELECT bugs.id, bugs.status, bugs.requester, bugs.requester_name, bugs.project_id, bugs.created_at, bugs.review_ts, requests.public_id, requests.slack_channel, requests.source
            FROM bugs LEFT JOIN requests ON requests.id = bugs.request_id
            WHERE bugs.organisation_id = ? AND bugs.status IN ({marks})
            {"AND bugs.workspace_id = ?" if scope["workspace_id"] else ""}
            {"AND bugs.project_id = ?" if scope["project_id"] else ""}
            ORDER BY bugs.id DESC""",
        [scope["organisation_id"], *AWAITING_BUG, *(
            [scope["workspace_id"]] if scope["workspace_id"] else []
        ), *(
            [scope["project_id"]] if scope["project_id"] else []
        )],
    ):
        href = f"/r/{row['public_id']}" if row.get("public_id") else "/workspace/approvals"
        items.append(_work_item("Bug review", row.get("public_id") or f"Bug {row['id']}",
                                "Reviews & Approvals", row, href, _project_names(scope)))
    where, params = _where(scope, "support_cases")
    for row in _rows(
        store,
        f"""SELECT id, problem, status, requester, project_id, created_at, review_ts, public_id
            FROM support_cases WHERE {where} AND status = 'needs_details' ORDER BY id DESC""",
        params,
    ):
        items.append(_work_item("Support", row.get("problem") or f"Support {row['id']}",
                                "Reviews & Approvals", row, "/workspace/qa?tab=support", _project_names(scope)))
    return items


def _jira_browse(jira_id: str) -> str:
    base = os.environ.get("JIRA_BASE_URL", "").rstrip("/")
    if jira_id and base and _live(base):
        return f"{base}/browse/{jira_id}"
    return ""


def _with_jira(row: dict) -> dict:
    jira_id = str(row.get("jira_id") or "").strip().upper()
    row = dict(row)
    row["jira_id"] = jira_id
    row["jira_url"] = _jira_browse(jira_id)
    return row


def _link_specification_jira(store, user, spec_id: int, value) -> dict:
    jira_id = str(value or "").strip().upper()
    if jira_id and not JIRA_ID_RE.fullmatch(jira_id):
        raise ValueError("Use a Jira ID such as SHP-13.")
    if jira_id.startswith("SPEC-"):
        raise ValueError("Use the Jira ID, not the specification name.")
    workspaces = _allowed_workspaces(store, user)
    allowed = {row["id"] for row in workspaces}
    with store._lock:
        row = store.conn.execute(
            "SELECT * FROM specifications WHERE id = ? AND organisation_id = ?",
            (spec_id, user["organisation_id"]),
        ).fetchone()
        if row is None:
            raise KeyError("specification")
        spec = dict(row)
        if spec.get("workspace_id") and spec["workspace_id"] not in allowed:
            raise PermissionError("That workspace is not available.")
        store.conn.execute(
            "UPDATE specifications SET jira_id = ? WHERE id = ?",
            (jira_id or None, spec_id),
        )
        _audit(store, user["organisation_id"], user["user_id"], "specification_jira_linked", str(spec_id), jira_id)
        store.conn.commit()
        spec["jira_id"] = jira_id
        return _with_jira(spec)


def _confluence_dir(store) -> Path:
    parent = Path(store.path).parent
    if parent.name == "state":
        return parent / "confluence"
    return parent / "state" / "confluence"


def _prd_field(body: str, label: str) -> str:
    match = re.search(rf"\*\*{re.escape(label)}\*\* \| ([^\n|]+)", body or "")
    raw = (match.group(1) if match else "").strip()
    tick = re.search(r"`([^`]+)`", raw)
    value = (tick.group(1) if tick else raw).strip().strip("`")
    if value in {"", "—", "-"}:
        return ""
    return value


def _prd_change_note(body: str) -> str:
    match = re.search(r"### Change\n(.+?)(?=\n### |\n## |\n<!-- HUMAN_PRD_END -->|\Z)", body or "", re.S)
    return " ".join((match.group(1) if match else "").split())


def _page_id(row: dict) -> str:
    return str(row.get("prd_page_id") or row.get("confluence_page_id") or "").strip()


def _version_issued_at(state: Path, page_id: str, number: int, versions: list[int]) -> str:
    if not page_id:
        return ""
    current = max(versions) if versions else 0
    path = state / f"{page_id}.md" if number == current else state / "versions" / page_id / f"v{number}.md"
    if not path.is_file():
        return ""
    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()


def _linked_finished_at(store, row: dict) -> str:
    if row.get("status") != "finished":
        return ""
    thread = str(row.get("thread_ts") or "")
    channel = str(row.get("slack_channel") or "")
    if not thread:
        return ""
    with store._lock:
        found = store.conn.execute(
            """SELECT finished_at FROM requests
               WHERE thread_ts = ? AND slack_channel = ? AND finished_at IS NOT NULL AND finished_at != ''
               ORDER BY finished_at DESC LIMIT 1""",
            (thread, channel),
        ).fetchone()
    return str(found["finished_at"]) if found else ""


def _version_rows(store, row: dict) -> list[dict]:
    page_id = _page_id(row)
    stored = {int(item["version"]): item for item in store.specification_revisions(row["id"])}
    versions = list_prd_versions(page_id, _confluence_dir(store)) if page_id else []
    numbers = sorted(set(versions) | set(stored))
    history = []
    state = _confluence_dir(store)
    for number in numbers:
        saved = stored.get(number) or {}
        body = ""
        if page_id and number in versions:
            try:
                body = read_prd_version(page_id, number, state).get("body") or ""
            except ValueError:
                body = ""
        status = saved.get("status") or _prd_field(body, "Status") or ""
        approved_by = saved.get("approved_by") or _prd_field(body, "Approved By")
        requested_by = saved.get("requested_by") or ""
        change_note = saved.get("change_note") or _prd_change_note(body)
        proposed_fix = saved.get("proposed_fix") or (
            f"Updated the PRD with this change: {change_note}" if change_note else ""
        )
        issued = saved.get("created_at") or _version_issued_at(state, page_id, number, versions)
        history.append({
            "version": number,
            "status": status,
            "requested_by": requested_by,
            "change_note": change_note,
            "proposed_fix": proposed_fix,
            "approved_by": approved_by,
            "issued_at": issued,
            "href": f"/prd/{page_id}?v={number}" if page_id else "",
            "asked_for_change": bool(change_note) or (
                number > 1 and str(status).upper() not in {"APPROVED", "AUTO_APPROVED", "VERIFIED"}
            ),
        })
    return history


def _final_approver(row: dict, history: list[dict]) -> str:
    if str(row.get("approver") or "").strip():
        return str(row["approver"]).strip()
    for item in reversed(history):
        if item.get("approved_by"):
            return item["approved_by"]
    return ""


def _with_spec_summary(store, row: dict) -> dict:
    history = _version_rows(store, row)
    approver = _final_approver(row, history)
    author = str(row.get("requester") or "")
    row = dict(row)
    row["started_at"] = row.get("created_at") or ""
    row["completed_at"] = row.get("finished_at") or _linked_finished_at(store, row)
    row["version_count"] = len(history)
    row["approver"] = approver
    row["approved_at"] = row.get("approved_at") or ""
    row["author_differs"] = bool(approver and author and approver != author)
    return row


def _specification_history(store, user, spec_id: int) -> dict:
    workspaces = _allowed_workspaces(store, user)
    allowed = {item["id"] for item in workspaces}
    with store._lock:
        found = store.conn.execute(
            "SELECT * FROM specifications WHERE id = ? AND organisation_id = ?",
            (spec_id, user["organisation_id"]),
        ).fetchone()
    if found is None:
        raise KeyError("specification")
    row = _with_spec_summary(store, _with_jira(dict(found)))
    if row.get("workspace_id") and row["workspace_id"] not in allowed:
        raise PermissionError("That workspace is not available.")
    history = _version_rows(store, row)
    draft = row.get("brief") or ""
    page_id = _page_id(row)
    if page_id and history:
        try:
            draft = read_prd_version(page_id, history[-1]["version"], _confluence_dir(store)).get("body") or draft
        except ValueError:
            draft = draft
    return {
        "id": row["id"],
        "brief": row.get("brief") or f"Specification {row['id']}",
        "draft": draft,
        "status": row.get("status") or "",
        "jira_id": row.get("jira_id") or "",
        "started_at": row.get("started_at") or "",
        "completed_at": row.get("completed_at") or "",
        "version_count": len(history),
        "author": row.get("requester") or "",
        "approver": row.get("approver") or "",
        "approved_at": row.get("approved_at") or "",
        "author_differs": row.get("author_differs"),
        "prd_href": f"/prd/{_page_id(row)}" if _page_id(row) else "",
        "prd_status": row.get("prd_status") or "",
        "source": source_label(row),
        "jira_url": row.get("jira_url") or "",
        "history": history,
    }


def _review_specification(service, user, spec_id: int, body: dict) -> dict:
    store = service.store
    workspaces = _allowed_workspaces(store, user)
    allowed = {item["id"] for item in workspaces}
    with store._lock:
        found = store.conn.execute(
            "SELECT * FROM specifications WHERE id = ? AND organisation_id = ?",
            (spec_id, user["organisation_id"]),
        ).fetchone()
    if found is None:
        raise KeyError("specification")
    row = dict(found)
    if row.get("workspace_id") and row["workspace_id"] not in allowed:
        raise PermissionError("That workspace is not available.")
    decision = str(body.get("decision") or "").strip().lower()
    comment = str(body.get("comment") or "").strip()
    if decision not in {"approve", "change", "reviewed"}:
        raise ValueError("Choose Reviewed, Approve, or send a comment as a change request.")
    if decision == "change" and not comment:
        raise ValueError("Add a comment. That comment is the change request.")
    reviewer = str(user.get("name") or user.get("email") or "workspace").strip()
    if decision == "reviewed":
        if row.get("status") not in {"prd", "WAITING_PRD_APPROVAL"}:
            raise ValueError("This specification is not waiting for a PRD review.")
        store.update_specification(spec_id, prd_status="REVIEWED")
        _audit(store, user["organisation_id"], user["user_id"], "specification.review", str(spec_id), "reviewed")
        return _specification_history(store, user, spec_id)
    if decision == "approve" and row.get("status") in {"prd", "WAITING_PRD_APPROVAL"}:
        if str(row.get("prd_status") or "") != "REVIEWED":
            raise ValueError("Mark the PRD as reviewed before approving it for development.")
    mapped = "approve" if decision == "approve" else "change"
    if decision == "approve" and row.get("status") == "offer_qa":
        mapped = "yes"
    error = service.specify_review(reviewer, str(spec_id), mapped, comment, reviewer_ok=True)
    if error:
        raise ValueError(error)
    _audit(store, user["organisation_id"], user["user_id"], "specification.review", str(spec_id), decision)
    return _specification_history(store, user, spec_id)


def _workspace_cancel(service, user, public_id: str) -> dict:
    from ondemand.access import has_permission

    store = service.store
    if not has_permission(store.conn, user["organisation_id"], user["role_key"], "run_tests"):
        raise PermissionError("This role cannot cancel a run.")
    with store._lock:
        found = store.conn.execute(
            "SELECT * FROM requests WHERE public_id = ? AND organisation_id = ?",
            (public_id, user["organisation_id"]),
        ).fetchone()
    if found is None:
        raise KeyError("request")
    row = dict(found)
    allowed = {item["id"] for item in _allowed_workspaces(store, user)}
    if row.get("workspace_id") and row["workspace_id"] not in allowed:
        raise PermissionError("That workspace is not available.")
    cancel = getattr(service, "cancel", None)
    if cancel is None:
        raise ValueError("Cancel is not available.")
    message = cancel(row["requester"], row["slack_channel"], row["form_message_ts"])
    if message:
        raise ValueError(message)
    _audit(store, user["organisation_id"], user["user_id"], "request.cancel", public_id, "workspace")
    return {"ok": True, "public_id": public_id}


def _job_mr_links(spec: dict | None) -> list[str]:
    if not spec:
        return []
    links = []
    stored = str(spec.get("mr_url") or "").strip()
    if stored.startswith("http"):
        links.append(stored)
    try:
        tickets = json.loads(spec.get("ticket_queue") or "[]")
    except json.JSONDecodeError:
        tickets = []
    for ticket in tickets if isinstance(tickets, list) else []:
        url = str((ticket or {}).get("mr_url") or "").strip()
        if url.startswith("http") and url not in links:
            links.append(url)
    return links


def _with_job_links(store, row: dict) -> dict:
    row = dict(row)
    spec = None
    thread = str(row.get("thread_ts") or "")
    channel = str(row.get("slack_channel") or "")
    if thread:
        with store._lock:
            found = store.conn.execute(
                """SELECT * FROM specifications
                   WHERE thread_ts = ? AND slack_channel = ?
                   ORDER BY id DESC LIMIT 1""",
                (thread, channel),
            ).fetchone()
        spec = dict(found) if found else None
    page_id = _page_id(spec) if spec else ""
    jira_id = str(row.get("plan_ticket") or (spec or {}).get("jira_id") or "").strip().upper()
    row["specification_id"] = spec["id"] if spec else None
    row["specification"] = (spec.get("brief") if spec else "") or ""
    row["prd_href"] = f"/prd/{page_id}" if page_id else ""
    row["jira_id"] = jira_id
    row["jira_url"] = _jira_browse(jira_id)
    row["mr_urls"] = _job_mr_links(spec)
    return row


def _thread_spec(store, thread: str, channel: str) -> dict | None:
    if not thread:
        return None
    with store._lock:
        found = store.conn.execute(
            """SELECT * FROM specifications
               WHERE thread_ts = ? AND slack_channel = ?
               ORDER BY id DESC LIMIT 1""",
            (thread, channel),
        ).fetchone()
    return dict(found) if found else None


def _bug_review(row: dict) -> tuple[str, str]:
    decision = str(row.get("review_decision") or "").strip().lower()
    if not decision:
        status = str(row.get("status") or "")
        if status in {"declined", "skipped", "drafted", "stopped"}:
            decision = "rejected"
        elif status == "validated":
            decision = "approved"
        elif status in {"offered", "filed", "offer_validate"} or status.startswith("review_") or status.startswith("note_"):
            decision = "waiting"
        else:
            decision = ""
    reviewed_by = str(row.get("reviewed_by") or "").strip()
    return decision, reviewed_by


def _with_bug_links(store, row: dict) -> dict:
    from ondemand.bugfix import draft_url

    row = _with_job_links(store, row)
    bug_jira = str(row.get("bug_key") or "").strip().upper()
    row["bug_jira_id"] = bug_jira
    row["bug_jira_url"] = _jira_browse(bug_jira)
    if bug_jira:
        draft = draft_url(bug_jira)
        if draft not in row["mr_urls"]:
            row["mr_urls"] = [*row["mr_urls"], draft]
    decision, reviewed_by = _bug_review(row)
    row["review_decision"] = decision
    row["reviewed_by"] = reviewed_by
    row["reviewed_at"] = row.get("reviewed_at") or ""
    return row


def _with_support_links(store, row: dict) -> dict:
    spec = _thread_spec(store, str(row.get("thread_ts") or ""), str(row.get("slack_channel") or ""))
    page_id = _page_id(spec) if spec else ""
    jira_id = str((spec or {}).get("jira_id") or "").strip().upper()
    row = dict(row)
    row["specification"] = (spec.get("brief") if spec else "") or ""
    row["prd_href"] = f"/prd/{page_id}" if page_id else ""
    row["jira_id"] = jira_id
    row["jira_url"] = _jira_browse(jira_id)
    row["mr_urls"] = _job_mr_links(spec)
    return row


def _clean_agent_name(value) -> str:
    name = " ".join(str(value or "").split())
    if not name:
        return ""
    if not AGENT_NAME_RE.fullmatch(name):
        raise ValueError("Use 1 to 40 letters, numbers, spaces, dots, apostrophes, or hyphens.")
    return name


def _agent_name_rows(store, organisation_id: int) -> list[dict]:
    saved = {
        row["agent_key"]: row["display_name"]
        for row in store.conn.execute(
            "SELECT agent_key, display_name FROM agent_names WHERE organisation_id = ?",
            (organisation_id,),
        )
    }
    rows = []
    for key, _purpose in AGENT_ROUTES:
        custom = saved.get(key) or ""
        planet = PLANET_NAMES[key]
        rows.append({
            "agent_key": key,
            "planet_name": planet,
            "custom_name": custom,
            "display_name": custom or planet,
        })
    return rows


def _agent_setting_rows(store, organisation_id: int) -> list[dict]:
    rows = []
    for row in _agent_name_rows(store, organisation_id):
        effective = effective_route(store.conn, organisation_id, row["agent_key"])
        item = dict(row)
        item["responsibility"] = AGENT_RESPONSIBILITY[row["agent_key"]]
        item["provider_name"] = effective["provider_name"] or "Not recorded"
        item["model_id"] = effective["model_id"] or "Not recorded"
        item["llm_source"] = effective["source"]
        rows.append(item)
    return rows


def _save_agent_names(store, user, names: dict) -> list[dict]:
    if not isinstance(names, dict):
        raise ValueError("Send a name for each agent route.")
    cleaned = {}
    for key, _purpose in AGENT_ROUTES:
        if key in names:
            cleaned[key] = _clean_agent_name(names.get(key))
    now = datetime.now(timezone.utc).isoformat()
    with store._lock:
        for key, name in cleaned.items():
            if name:
                store.conn.execute(
                    """INSERT INTO agent_names (organisation_id, agent_key, display_name, updated_at)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT(organisation_id, agent_key) DO UPDATE SET
                         display_name = excluded.display_name, updated_at = excluded.updated_at""",
                    (user["organisation_id"], key, name, now),
                )
            else:
                store.conn.execute(
                    "DELETE FROM agent_names WHERE organisation_id = ? AND agent_key = ?",
                    (user["organisation_id"], key),
                )
        _audit(store, user["organisation_id"], user["user_id"], "agent_names_set", "agents")
        store.conn.commit()
        return _agent_name_rows(store, user["organisation_id"])


def _latest_row(store, sql: str, params) -> dict | None:
    row = store.conn.execute(sql, params).fetchone()
    return dict(row) if row else None


def _agent_model(store, organisation_id: int, key: str) -> str:
    row = store.conn.execute(
        """SELECT r.model_id, p.name AS provider_name
           FROM model_routes r
           LEFT JOIN ai_providers p ON p.id = r.provider_id
           WHERE r.organisation_id = ? AND r.agent_key = ?""",
        (organisation_id, key),
    ).fetchone()
    used = store.conn.execute(
        """SELECT model_id FROM usage_events
           WHERE organisation_id = ? AND agent_key = ? AND model_id IS NOT NULL AND model_id != ''
           ORDER BY id DESC LIMIT 1""",
        (organisation_id, key),
    ).fetchone()
    if used and used["model_id"]:
        return f"Model {used['model_id']}"
    if row and row["model_id"]:
        provider = f"{row['provider_name']} · " if row["provider_name"] else ""
        return f"Model {provider}{row['model_id']} · usage not recorded"
    effective = effective_route(store.conn, organisation_id, key)
    if effective["model_id"]:
        provider = f"{effective['provider_name']} · " if effective["provider_name"] else ""
        source = "default LLM" if effective["source"] == "default" else "usage not recorded"
        return f"Model {provider}{effective['model_id']} · {source}"
    return "Model not recorded"


def _runs_dir() -> Path:
    configured = os.environ.get("QH_RUNS_DIR")
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[2] / "state" / "runs"


def _job_live_status(row: dict) -> dict:
    run_id = row.get("pipeline_id") or row.get("id")
    folder = _runs_dir() / str(run_id) if run_id else None
    log_file = folder / "pytest.log" if folder else None
    if not log_file or not log_file.exists():
        return {"step": "", "counts": None}
    from ondemand.progress import area_progress, current_step, run_counts

    log = log_file.read_text(errors="replace")
    listed = folder / "tests.txt"
    files = listed.read_text().split() if listed.exists() else []
    counts = run_counts(area_progress(files, log, finished=False), log) if files else None
    step = current_step(log)
    if counts and step:
        step = (
            f"{step} · {counts['passed']} passed · {counts['failed']} failed"
            f" · {counts['skipped']} skipped · {counts['done']} of {counts['total']}"
        )
    return {"step": step, "counts": counts}


def _recorded(value, fallback: str = "Not recorded") -> str:
    text = str(value or "").strip()
    return text or fallback


def _clip(value, limit: int = 800) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return text if len(text) <= limit else text[:limit] + "…"


def _parse_when(value):
    raw = str(value or "").strip()
    if not raw:
        return None
    if raw.isdigit() or (raw.replace(".", "", 1).isdigit() and raw.count(".") < 2):
        try:
            number = float(raw)
        except ValueError:
            return None
        if number > 10_000_000_000:
            number /= 1000
        if number < 1_000_000_000:
            return None
        return datetime.fromtimestamp(number, timezone.utc)
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _duration_label(started, finished=None, running: bool = False) -> str:
    start = _parse_when(started)
    if start is None:
        return "Not recorded"
    if finished:
        end = _parse_when(finished)
    elif running:
        end = datetime.now(timezone.utc)
    else:
        return "Not recorded"
    if end is None:
        return "Not recorded"
    seconds = int((end - start).total_seconds())
    if seconds < 0:
        return "Not recorded"
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {sec}s"
    return f"{sec}s"


def _empty_task(state: str) -> dict:
    return {
        "title": "No current task",
        "status": state,
        "href": "/workspace/agents",
        "project": "Not recorded",
        "when": None,
        "step": "",
        "request": "Not recorded",
        "duration": "Not recorded",
        "failure_reason": "",
        "retry_count": None,
        "input": "",
        "output": "",
        "links": {},
        "spec_id": None,
        "public_id": "",
        "record_kind": "",
        "record_id": None,
        "counts": None,
    }


def _ticket_output(raw) -> str:
    try:
        tickets = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return ""
    if not isinstance(tickets, list) or not tickets:
        return ""
    lines = []
    for ticket in tickets[:12]:
        if isinstance(ticket, dict):
            lines.append(str(ticket.get("title") or ticket.get("key") or ticket.get("summary") or ticket.get("ticket") or ticket))
        else:
            lines.append(str(ticket))
    return "\n".join(line for line in lines if line)


def _job_output(row: dict) -> str:
    parts = []
    if row.get("failure_reason"):
        parts.append(str(row["failure_reason"]))
    try:
        result = json.loads(row.get("result_json") or "{}")
    except json.JSONDecodeError:
        result = {}
    if isinstance(result, dict) and result.get("total") is not None:
        parts.append(
            f"{result.get('passed', 0)} passed · {result.get('failed', 0)} failed · "
            f"{result.get('skipped', 0)} skipped · {result.get('total')} total"
        )
    return " · ".join(parts)


def _task_links(row: dict, spec: dict | None = None) -> dict:
    source = spec or row
    page_id = _page_id(source) if source else ""
    jira_id = str(row.get("jira_id") or row.get("plan_ticket") or (spec or {}).get("jira_id") or "").strip().upper()
    mrs = []
    stored_mr = str(row.get("mr_url") or (spec or {}).get("mr_url") or "").strip()
    if stored_mr.startswith("http"):
        mrs.append(stored_mr)
    for url in _job_mr_links(spec):
        if url not in mrs:
            mrs.append(url)
    public_id = str(row.get("public_id") or "")
    return {
        "prd": f"/prd/{page_id}" if page_id else "",
        "jira": _jira_browse(jira_id),
        "jira_id": jira_id,
        "mr": mrs,
        "report": row.get("report_url") or "",
        "run": f"/r/{public_id}" if public_id else "",
    }


def _spec_task(store, scope, row: dict) -> dict:
    names = _project_names(scope)
    page_id = _page_id(row)
    running = str(row.get("status") or "") in ACTIVE_SPEC
    finished = row.get("finished_at") if str(row.get("status") or "") in COMPLETED_SPEC + BLOCKED_SPEC else None
    return {
        "title": row.get("brief") or f"Specification {row['id']}",
        "status": row.get("status"),
        "href": f"/prd/{page_id}" if page_id else "/workspace/specifications",
        "project": names.get(row.get("project_id")) or "Unlinked",
        "when": row.get("review_ts") or row.get("created_at"),
        "step": str(row.get("status") or "").replace("_", " "),
        "request": "Not recorded",
        "duration": _duration_label(row.get("created_at"), finished, running=running),
        "failure_reason": "Specification stopped." if row.get("status") == "stopped" else "",
        "retry_count": None,
        "input": _clip(row.get("brief")),
        "output": _clip(row.get("ai_spec") or row.get("brief")),
        "links": _task_links(row),
        "spec_id": row.get("id"),
        "public_id": "",
        "record_kind": "specification",
        "record_id": row.get("id"),
        "counts": None,
    }


def _dev_task(scope, row: dict) -> dict:
    names = _project_names(scope)
    running = str(row.get("status") or "") in {"plan", "change", "queued"}
    return {
        "title": row.get("ticket") or row.get("summary") or f"Development {row['id']}",
        "status": row.get("status"),
        "href": "/workspace/development",
        "project": names.get(row.get("project_id")) or "Unlinked",
        "when": row.get("review_ts") or row.get("created_at"),
        "step": str(row.get("status") or "").replace("_", " "),
        "request": row.get("ticket") or "Not recorded",
        "duration": _duration_label(row.get("created_at"), None, running=running),
        "failure_reason": "Development stopped." if row.get("status") == "stopped" else "",
        "retry_count": None,
        "input": _clip(row.get("summary") or row.get("ticket")),
        "output": _clip(row.get("mr_url") or row.get("summary")),
        "links": _task_links(row),
        "spec_id": None,
        "public_id": "",
        "record_kind": "development",
        "record_id": row.get("id"),
        "counts": None,
    }


def _job_spec(store, row: dict) -> dict | None:
    thread = str(row.get("thread_ts") or "")
    channel = str(row.get("slack_channel") or "")
    if not thread:
        return None
    found = store.conn.execute(
        """SELECT * FROM specifications
           WHERE thread_ts = ? AND slack_channel = ?
           ORDER BY id DESC LIMIT 1""",
        (thread, channel),
    ).fetchone()
    return dict(found) if found else None


def _job_task(store, scope, row: dict) -> dict:
    names = _project_names(scope)
    spec = _job_spec(store, row)
    linked = dict(row)
    page_id = _page_id(spec) if spec else ""
    linked["specification"] = (spec.get("brief") if spec else "") or ""
    linked["specification_id"] = spec["id"] if spec else None
    linked["prd_href"] = f"/prd/{page_id}" if page_id else ""
    linked["jira_id"] = str(row.get("plan_ticket") or (spec or {}).get("jira_id") or "").strip().upper()
    linked["mr_urls"] = _job_mr_links(spec)
    live = _job_live_status(row)
    public_id = row.get("public_id") or ""
    href = row.get("report_url") or (f"/r/{public_id}" if public_id else "/workspace/qa")
    running = str(row.get("status") or "") in OPEN_JOB
    return {
        "title": public_id or f"Job {row.get('id')}",
        "status": row.get("status"),
        "href": href,
        "project": names.get(row.get("project_id")) or "Unlinked",
        "when": row.get("finished_at") or row.get("started_at") or row.get("created_at"),
        "step": live.get("step") or "",
        "request": public_id or "Not recorded",
        "duration": _duration_label(row.get("started_at") or row.get("created_at"), row.get("finished_at"), running=running),
        "failure_reason": row.get("failure_reason") or "",
        "retry_count": row.get("retry_count"),
        "input": _clip(linked.get("specification") or public_id),
        "output": _clip(_job_output(row) or row.get("report_url")),
        "links": _task_links(linked),
        "spec_id": linked.get("specification_id"),
        "public_id": public_id,
        "record_kind": "job",
        "record_id": row.get("id"),
        "counts": live.get("counts"),
    }


def _agent_task(store, scope, key: str, state: str) -> dict:
    if key in {"requirements", "planning"}:
        where, params = _where(scope, "specifications")
        statuses = ACTIVE_SPEC if state == "active" else WAITING_SPEC if state == "waiting" else BLOCKED_SPEC
        marks = ",".join("?" for _ in statuses)
        row = _latest_row(
            store,
            f"""SELECT * FROM specifications WHERE {where} AND status IN ({marks})
                ORDER BY id DESC LIMIT 1""",
            [*params, *statuses],
        )
        if row:
            return _spec_task(store, scope, row)
    if key in {"planning", "development"}:
        where, params = _where(scope, "developments")
        statuses = ("plan", "change") if state == "active" else OPEN_DEV if state == "waiting" else BLOCKED_DEV
        marks = ",".join("?" for _ in statuses)
        row = _latest_row(
            store,
            f"""SELECT * FROM developments WHERE {where} AND status IN ({marks})
                ORDER BY id DESC LIMIT 1""",
            [*params, *statuses],
        )
        if row:
            return _dev_task(scope, row)
    if key == "review":
        approvals = _approvals(store, scope)
        if approvals:
            row = approvals[0]
            task = _empty_task(state)
            task.update({
                "title": row.get("title"),
                "status": row.get("status"),
                "href": row.get("href") or "/workspace/approvals",
                "project": row.get("project") or "Unlinked",
                "when": row.get("updated_at"),
                "step": str(row.get("status") or "").replace("_", " "),
                "request": row.get("title") or "Not recorded",
                "duration": _duration_label(row.get("updated_at"), None, running=True),
                "input": _clip(row.get("brief") or row.get("title")),
                "output": _clip(row.get("next_action") or row.get("status")),
                "links": {"prd": row.get("prd_href") or "", "jira": "", "jira_id": "", "mr": [], "report": "", "run": ""},
                "spec_id": row.get("id") if row.get("kind") == "Specification" else None,
                "record_kind": str(row.get("kind") or "approval").lower(),
                "record_id": row.get("id"),
            })
            return task
    if key in {"qa", "reporting"}:
        jobs = _job_rows(store, scope)
        preferred = [row for row in jobs if row.get("status") in OPEN_JOB]
        if not preferred and state == "failed":
            preferred = [row for row in jobs if row.get("status") in FAILED_JOB]
        if not preferred and key == "reporting":
            preferred = [row for row in jobs if row.get("report_url")]
        if preferred:
            return _job_task(store, scope, preferred[0])
    return _empty_task(state)


def _agent_output_line(agent: dict) -> str:
    name = agent["display_name"]
    task = agent["current_task"]["title"]
    model = agent.get("model") or "Model not recorded"
    step = agent["current_task"].get("step") or ""
    detail = f" Step: {step}." if step else ""
    if agent["state"] == "active":
        return f"{name} is working on {task}.{detail} {model}."
    if agent["state"] == "waiting":
        return f"{name} is waiting on {task}.{detail} {model}."
    if agent["state"] == "failed":
        return f"{name} failed on {task}.{detail} {model}."
    return f"{name} has no current task. {model}."


def _agent_pipeline(agents: list[dict]) -> dict:
    active = [agent for agent in agents if agent["state"] == "active"]
    current = next((agent["agent_key"] for agent in agents if agent["state"] == "active"), None)
    if current is None:
        current = next((agent["agent_key"] for agent in agents if agent["state"] == "waiting"), None)
    if current is None:
        current = next((agent["agent_key"] for agent in agents if agent["state"] == "failed"), None)
    return {
        "active_count": len(active),
        "current_stage": current,
        "output": [_agent_output_line(agent) for agent in agents],
    }


def _agents(store, scope) -> list[dict]:
    jobs_running = _count(store, "jobs", scope, ("running",))
    jobs_waiting = _count(store, "jobs", scope, ("queued",))
    jobs_failed = _count(store, "jobs", scope, ("failed",))
    spec_active = _count(store, "specifications", scope, ACTIVE_SPEC)
    spec_waiting = _count(store, "specifications", scope, WAITING_SPEC)
    spec_failed = _count(store, "specifications", scope, ("stopped",))
    dev_active = _count(store, "developments", scope, ("plan", "change"))
    dev_waiting = _count(store, "developments", scope, ("queued", "note_plan", "note_change", "offer_test"))
    spec_done = _count(store, "specifications", scope, COMPLETED_SPEC)
    dev_done = _count(store, "developments", scope, COMPLETED_DEV)
    jobs_done = _count(store, "jobs", scope, COMPLETED_JOB)
    reports_done = len([row for row in _job_rows(store, scope) if row.get("report_url")])
    mapping = {
        "requirements": (spec_active, spec_waiting, spec_failed, spec_done),
        "planning": (spec_active + dev_active, spec_waiting + dev_waiting, spec_failed, spec_done + dev_done),
        "development": (dev_active, dev_waiting, _count(store, "developments", scope, BLOCKED_DEV), dev_done),
        "review": (0, len(_approvals(store, scope)), 0, 0),
        "qa": (jobs_running, jobs_waiting, jobs_failed, jobs_done),
        "reporting": (0, 0, 0 if jobs_running or jobs_waiting else jobs_failed, reports_done),
    }
    names = {row["agent_key"]: row for row in _agent_name_rows(store, scope["organisation_id"])}
    agents = []
    for key, _purpose in AGENT_ROUTES:
        active, waiting, failed, completed = mapping[key]
        if failed and not active:
            state = "failed"
        elif active:
            state = "active"
        elif waiting:
            state = "waiting"
        else:
            state = "idle"
        named = names[key]
        agent = {
            "agent_key": key,
            "display_name": named["display_name"],
            "planet_name": named["planet_name"],
            "custom_name": named["custom_name"],
            "state": state,
            "active": active,
            "waiting": waiting,
            "failed": failed,
            "completed": completed,
            "needs_intervention": bool(failed or waiting),
            "href": "/workspace/agents",
            "detail_href": "/workspace/qa" if key in {"qa", "reporting"} else (
                "/workspace/development" if key == "development" else (
                    "/workspace/approvals" if key == "review" else "/workspace/specifications"
                )
            ),
        }
        agent["model"] = _agent_model(store, scope["organisation_id"], key)
        agent["current_task"] = _agent_task(store, scope, key, state)
        agent["responsibility"] = AGENT_RESPONSIBILITY[key]
        agent["last_activity"] = agent["current_task"].get("when")
        agent["duration"] = agent["current_task"].get("duration") or "Not recorded"
        agent["request"] = agent["current_task"].get("request") or "Not recorded"
        agent["project"] = agent["current_task"].get("project") or "Not recorded"
        agent["output"] = _agent_output_line(agent)
        agents.append(agent)
    return agents


def _workflow(agents: list[dict]) -> dict:
    current = _agent_pipeline(agents)["current_stage"]
    stages = []
    previous = None
    for agent in agents:
        key = agent["agent_key"]
        task = agent.get("current_task") or {}
        stages.append({
            "key": key,
            "label": STAGE_LABELS[key],
            "agent_key": key,
            "display_name": agent["display_name"],
            "status": agent["state"],
            "current": key == current,
            "completed": bool(agent.get("completed")) and agent["state"] == "idle",
            "pending": agent["state"] in {"waiting", "idle"} and not (
                bool(agent.get("completed")) and agent["state"] == "idle"
            ),
            "queued": int(agent.get("waiting") or 0),
            "blocked": int(agent.get("failed") or 0),
            "depends_on": previous,
            "approval_gate": APPROVAL_GATES.get(key) or "",
            "failure_reason": task.get("failure_reason") or (
                "Failure reason not recorded." if agent["state"] == "failed" else ""
            ),
            "task": task,
        })
        previous = key
    return {
        "label": "Requirements → Planning → Development → Review → QA → Reporting",
        "current_stage": current,
        "stages": stages,
    }


STAGE_ORDER = ("requirements", "planning", "development", "review", "qa", "reporting")


def _attach_workflow_steps(store, board: dict, agents: list[dict]) -> None:
    names = {agent["agent_key"]: agent["display_name"] for agent in agents}
    for key in ("live", "queued", "completed"):
        for row in board.get(key) or []:
            row.update(_row_workflow_step(store, row, names))


def _row_workflow_step(store, row: dict, names: dict) -> dict:
    spec = None
    if row.get("record_kind") == "specification" and row.get("spec_id"):
        found = store.conn.execute(
            "SELECT * FROM specifications WHERE id = ?", (int(row["spec_id"]),)
        ).fetchone()
        spec = dict(found) if found else None
    elif row.get("thread_ts"):
        found = store.conn.execute(
            "SELECT * FROM specifications WHERE thread_ts = ? ORDER BY id DESC LIMIT 1",
            (str(row["thread_ts"]),),
        ).fetchone()
        spec = dict(found) if found else None
    if row.get("record_kind") == "development":
        stages = _stages_for_development(row)
    else:
        stages = _stages_for_work(spec, row)
    current = next((stage for stage in stages if stage["current"]), None)
    agent_key = (current or {}).get("key") or ""
    return {
        "workflow_step": (current or {}).get("label") or "Not recorded",
        "workflow_agent": names.get(agent_key) or "Not recorded",
        "workflow_status": (current or {}).get("status") or row.get("status") or "Not recorded",
        "workflow_stages": stages,
    }


def _stages_for_work(spec: dict | None, row: dict) -> list[dict]:
    """Done, current, and next steps from the stored specification or request."""
    status = str((spec or {}).get("status") or row.get("status") or "")
    approved = str((spec or {}).get("prd_status") or "") == "APPROVED"
    request_status = str(row.get("status") or "")
    current = ""
    current_status = "pending"
    done_through = -1
    if spec is None:
        if request_status == "running":
            current, current_status = "qa", "active"
        elif request_status == "queued":
            current, current_status = "qa", "waiting"
        elif request_status in {"passed", "partially_passed"}:
            done_through = 5
        elif request_status == "failed":
            current, current_status = "qa", "failed"
    elif status in {"choose", "queued", "prd", "WAITING_PRD_APPROVAL", "note_prd"} or not approved:
        current, current_status = "requirements", "waiting"
    elif status in {"tickets", "note_tickets"}:
        done_through = 0
        auto = str((spec or {}).get("auto_mode") or "") == "1"
        current, current_status = "planning", "active" if auto and not status.startswith("note") else "waiting"
    elif status in {"code", "note_code"}:
        done_through = 1
        auto = str((spec or {}).get("auto_mode") or "") == "1"
        current, current_status = "development", "active" if auto and not status.startswith("note") else "waiting"
    elif status == "offer_qa":
        done_through = 2
        auto = str((spec or {}).get("auto_mode") or "") == "1"
        current, current_status = "review", "active" if auto else "waiting"
    elif request_status == "running":
        done_through = 3
        current, current_status = "qa", "active"
    elif status == "auto":
        current, current_status = "requirements", "active"
    elif status == "testing" or request_status == "running":
        done_through = 3
        current, current_status = "qa", "active" if request_status == "running" or status == "testing" else "waiting"
    elif request_status == "failed" or status in {"stopped", "skipped"}:
        done_through = 3 if approved or status in {"finished", "testing"} else -1
        current, current_status = "qa", "failed"
    elif status == "finished" or request_status in {"passed", "partially_passed"}:
        done_through = 4 if not row.get("report_href") else 5
        if done_through == 4:
            current, current_status = "reporting", "waiting"
    stages = []
    for index, key in enumerate(STAGE_ORDER):
        if index <= done_through:
            step_status = "completed"
        elif key == current:
            step_status = current_status
        else:
            step_status = "pending"
        stages.append({
            "key": key,
            "label": STAGE_LABELS[key],
            "status": step_status,
            "current": key == current,
            "completed": step_status == "completed",
            "pending": step_status == "pending",
        })
    if spec is None and current == "qa":
        for stage in stages:
            if stage["key"] in {"requirements", "planning", "development", "review"} and stage["status"] == "pending":
                stage["status"] = "not_applicable"
                stage["pending"] = False
    return stages


def _stages_for_development(row: dict) -> list[dict]:
    """A develop ticket starts at Development. Earlier AIDLC stages are not in this request."""
    status = str(row.get("status") or "")
    current = "development"
    current_status = "waiting"
    done_through = -1
    if status == "queued":
        current_status = "waiting"
    elif status in {"plan", "change", "note_plan", "note_change", "offer_test"}:
        current_status = "waiting"
    elif status == "testing":
        done_through = 2
        current, current_status = "qa", "active"
    elif status in {"skipped", "stopped"}:
        current, current_status = "development", "failed"
    stages = []
    for index, key in enumerate(STAGE_ORDER):
        if key in {"requirements", "planning"}:
            step_status = "not_applicable"
        elif index <= done_through:
            step_status = "completed"
        elif key == current:
            step_status = current_status
        else:
            step_status = "pending"
        stages.append({
            "key": key,
            "label": STAGE_LABELS[key],
            "status": step_status,
            "current": key == current,
            "completed": step_status == "completed",
            "pending": step_status == "pending",
        })
    return stages


def _row_when(row: dict) -> str:
    return str(row.get("finished_at") or row.get("started_at") or row.get("created_at") or "")


def _latest_workflow_row(board: dict) -> dict | None:
    """When nothing is live, show the newest stored task, not an older queued card."""
    rows = [row for row in [*(board.get("completed") or []), *(board.get("queued") or [])] if row]
    if not rows:
        return None
    return max(rows, key=_row_when)


def _task_workflow(agents: list[dict], board: dict) -> dict:
    names = {agent["agent_key"]: agent for agent in agents}
    focus = next(
        (row for row in (board.get("live") or []) if row.get("status") in LIVE_WORKFLOW_STATUSES),
        None,
    )
    if focus is None:
        open_waiting = [row for row in (board.get("queued") or []) if row.get("open_stage")]
        if open_waiting:
            focus = open_waiting[0]
        else:
            focus = _latest_workflow_row(board)
    stages = []
    source_stages = (focus or {}).get("workflow_stages") or []
    if not source_stages:
        source_stages = _stages_for_work(None, {})
    current = ""
    for stage in source_stages:
        agent = names.get(stage["key"]) or {}
        item = dict(stage)
        item["agent_key"] = stage["key"]
        item["display_name"] = agent.get("display_name") or PLANET_NAMES[stage["key"]]
        item["task"] = {
            "title": (focus or {}).get("public_id") or "No current task",
            "status": (focus or {}).get("status") or "Not recorded",
        }
        item["when"] = (focus or {}).get("finished_at") or (focus or {}).get("started_at") or (focus or {}).get("created_at")
        if stage.get("current"):
            current = stage["key"]
        stages.append(item)
    workflow = {
        "label": "Requirements → Planning → Development → Review → QA → Reporting",
        "current_stage": current,
        "stages": stages,
        "task_id": (focus or {}).get("public_id") or "",
        "task_status": (focus or {}).get("status") or "",
        "agent": (focus or {}).get("workflow_agent") or "",
        "step": (focus or {}).get("workflow_step") or "",
    }
    workflow["handover"] = _handover(workflow, board)
    workflow["lanes"] = _workflow_lanes(agents, board)
    return workflow


def _lane_group_key(row: dict) -> str:
    thread = str(row.get("thread_ts") or "")
    if thread:
        return f"thread:{thread}"
    if row.get("spec_id"):
        return f"spec:{row['spec_id']}"
    return f"{row.get('record_kind') or 'task'}:{row.get('public_id') or ''}"


def _merge_lane_rows(rows: list[dict]) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    order: list[str] = []
    for row in rows:
        key = _lane_group_key(row)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(row)
    merged = []
    for key in order:
        items = groups[key]
        request = next((item for item in items if item.get("record_kind") == "request"), None)
        spec = next((item for item in items if item.get("record_kind") == "specification"), None)
        base = dict(request or spec or items[0])
        if request and spec:
            base["title"] = f"{spec.get('public_id')} · {request.get('public_id')}"
            base["spec_id"] = spec.get("spec_id")
            base["brief"] = spec.get("public_id")
            base["auto_mode"] = spec.get("auto_mode") or ""
            for field in (
                "workflow_stages", "workflow_step", "workflow_agent", "workflow_status",
            ):
                if spec.get(field) not in (None, ""):
                    base[field] = spec.get(field)
            if request.get("status") in {"queued", "running", "passed", "failed", "partially_passed"}:
                for field in ("progress", "percent", "step", "href", "status"):
                    if request.get(field) not in (None, ""):
                        base[field] = request.get(field)
        else:
            base["title"] = base.get("public_id") or "Request"
        merged.append(base)
    return merged


def _queued_lane_rows(board: dict) -> list[dict]:
    live_created = min(
        (str(row.get("created_at") or "") for row in (board.get("live") or []) if row.get("created_at")),
        default="",
    )
    completed_when = max((_row_when(row) for row in (board.get("completed") or [])), default="")
    rows = []
    for row in board.get("queued") or []:
        created = str(row.get("created_at") or "")
        if row.get("open_stage") or row.get("record_kind") == "request":
            rows.append(row)
        elif live_created and created and created >= live_created:
            rows.append(row)
        elif not live_created and created and created > completed_when:
            rows.append(row)
    return rows


def _enrich_lane_stages(agents: list[dict], row: dict) -> list[dict]:
    names = {agent["agent_key"]: agent for agent in agents}
    stages = []
    for stage in row.get("workflow_stages") or _stages_for_work(None, row):
        agent = names.get(stage["key"]) or {}
        item = dict(stage)
        item["agent_key"] = stage["key"]
        item["display_name"] = agent.get("display_name") or PLANET_NAMES[stage["key"]]
        item["when"] = row.get("finished_at") or row.get("started_at") or row.get("created_at")
        stages.append(item)
    return stages


def _workflow_lanes(agents: list[dict], board: dict) -> list[dict]:
    """One lane per open task, so concurrent and queued requests stay visible."""
    live = _merge_lane_rows(list(board.get("live") or []))
    queued = _merge_lane_rows(_queued_lane_rows(board))
    lanes = []
    for kind, rows in (("live", live), ("queued", queued)):
        for row in rows:
            stages = _enrich_lane_stages(agents, row)
            current = next((stage for stage in stages if stage.get("current")), None)
            status = str(row.get("status") or "")
            lanes.append({
                "kind": kind,
                "task_id": row.get("public_id") or "",
                "title": row.get("title") or row.get("public_id") or "Request",
                "status": status or "Not recorded",
                "source": row.get("source") or "Source not recorded",
                "progress": row.get("progress") or "Not recorded",
                "percent": row.get("percent"),
                "step": row.get("step") or "Not recorded",
                "href": row.get("href") or "",
                "agent": (current or {}).get("display_name") or row.get("workflow_agent") or "Not recorded",
                "agent_key": (current or {}).get("key") or "",
                "workflow_step": (current or {}).get("label") or row.get("workflow_step") or "Not recorded",
                "running": status in {"running", "auto", "testing"} or (
                    status in {"tickets", "code", "offer_qa"} and str(row.get("auto_mode") or "") == "1"
                ),
                "stages": stages,
                "when": row.get("started_at") or row.get("created_at") or "",
            })
    return lanes


def _stage_queues(store, scope) -> list[dict]:
    """Queued, running, waiting, and completed work on each independent stage queue."""
    from ondemand.catalog import stage_workers
    from ondemand.pipeline import STAGE_LABELS, STAGES

    queues = []
    where = ["organisation_id = ?"]
    params: list = [scope["organisation_id"]]
    if scope.get("workspace_id"):
        where.append("workspace_id = ?")
        params.append(scope["workspace_id"])
    clause = " AND ".join(where)
    for stage in STAGES:
        rows = _rows(
            store,
            f"""SELECT public_id, status, request_kind, request_id
                FROM stage_tasks WHERE {clause} AND stage = ?
                ORDER BY priority DESC, id ASC""",
            [*params, stage],
        )
        grouped = {"queued": [], "running": [], "waiting": [], "completed": [], "failed": []}
        for row in rows:
            status = str(row.get("status") or "")
            if status in grouped:
                grouped[status].append(row.get("public_id") or "Request")
        queues.append({
            "stage": stage,
            "label": STAGE_LABELS[stage],
            "agent": PLANET_NAMES[stage],
            "workers": stage_workers(stage),
            "queued": grouped["queued"],
            "running": grouped["running"],
            "waiting": grouped["waiting"],
            "completed": grouped["completed"][-8:],
            "failed": grouped["failed"],
            "queue_depth": len(grouped["queued"]) + len(grouped["waiting"]),
        })
    return queues


def _occupy_from_stage_queues(agents: list[dict], queues: list[dict]) -> None:
    by_stage = {queue["stage"]: queue for queue in queues}
    open_work = any(queue.get("running") or queue.get("queued") or queue.get("waiting") for queue in queues)
    for agent in agents:
        queue = by_stage.get(agent.get("agent_key")) or {}
        occupied = list(queue.get("running") or [])
        agent["workers"] = int(queue.get("workers") or 0)
        agent["queue_depth"] = int(queue.get("queue_depth") or 0)
        agent["queue_running"] = list(queue.get("running") or [])
        agent["queue_waiting"] = list(queue.get("waiting") or [])
        agent["queue_queued"] = list(queue.get("queued") or [])
        if not open_work:
            continue
        if occupied:
            agent["occupied_tasks"] = occupied
            agent["occupied"] = len(occupied)
            agent["state"] = "active"
        elif (queue.get("queued") or queue.get("waiting")) and agent.get("state") != "active":
            agent["state"] = "waiting"


def _occupy_agents(agents: list[dict], lanes: list[dict]) -> None:
    for agent in agents:
        mine = [lane for lane in lanes if lane.get("agent_key") == agent.get("agent_key")]
        occupied = [lane.get("title") or lane.get("task_id") for lane in mine]
        agent["occupied_tasks"] = occupied
        agent["occupied"] = len(occupied)
        if not lanes:
            if agent.get("state") == "active":
                agent["state"] = "waiting" if agent.get("waiting") else "idle"
            continue
        if any(lane.get("running") for lane in mine):
            agent["state"] = "active"
        elif any(str(lane.get("status") or "") in {"failed", "stopped"} for lane in mine):
            agent["state"] = "failed"
        elif mine:
            agent["state"] = "waiting"
        elif agent.get("state") in {"active", "waiting"}:
            agent["state"] = "idle"


def _handover(workflow: dict, board: dict) -> dict:
    """The live step and the next planet. Empty when nothing is actually working."""
    stages = workflow.get("stages") or []
    current = next((stage for stage in stages if stage.get("current")), None)
    live = next(
        (row for row in (board.get("live") or []) if row.get("status") in LIVE_WORKFLOW_STATUSES),
        None,
    )
    working = live is not None or (current is not None and current.get("status") == "active")
    if current is None or not working:
        return {"active": False, "current": "", "next": "", "line": ""}
    index = stages.index(current)
    nxt = stages[index + 1] if index + 1 < len(stages) else None
    title = (live or {}).get("public_id") or workflow.get("task_id") or ((current.get("task") or {}).get("title") or "")
    if not title or title == "No current task":
        title = "this task"
    status = (live or {}).get("status") or workflow.get("task_status") or current.get("status") or "Not recorded"
    done = [stage["label"] for stage in stages if stage.get("status") == "completed"]
    done_text = ", ".join(done) if done else "none yet"
    if nxt:
        line = (
            f"{title} · {status}. {current['display_name']} is on {current['label']}. "
            f"Done: {done_text}. Next: {nxt['display_name']} · {nxt['label']}."
        )
    else:
        line = f"{title} · {status}. {current['display_name']} is on {current['label']}. Done: {done_text}."
    return {
        "active": True,
        "current": current["key"],
        "next": (nxt or {}).get("key") or "",
        "line": line,
    }


def _live_execution(agents: list[dict], active_work: list[dict], activity: list[dict]) -> dict:
    pipeline = _agent_pipeline(agents)
    current = next((agent for agent in agents if agent["agent_key"] == pipeline["current_stage"]), None)
    work = active_work[0] if active_work else None
    task = (current or {}).get("current_task") or _empty_task("idle")
    counts = task.get("counts") or (work or {}).get("counts")
    progress = "Not recorded"
    if isinstance(counts, dict) and counts.get("total"):
        progress = f"{counts.get('done', 0)} of {counts['total']}"
    public_id = task.get("public_id") or ""
    if not public_id and work and work.get("kind") == "Request":
        public_id = work.get("title") or ""
    status = (work or {}).get("status") or (current or {}).get("state") or "idle"
    return {
        "workflow": STAGE_LABELS.get(pipeline["current_stage"] or "", "Not recorded"),
        "request": (work or {}).get("title") or task.get("request") or "Not recorded",
        "project": (work or {}).get("project") or task.get("project") or "Not recorded",
        "agent": (current or {}).get("display_name") or "Not recorded",
        "agent_key": (current or {}).get("agent_key") or "",
        "task": task.get("title") or "No current task",
        "status": status,
        "task_status": task.get("status") or "Not recorded",
        "progress": progress,
        "step": task.get("step") or (work or {}).get("step") or "",
        "events": activity[:12],
        "tool_calls": "Not recorded",
        "input": task.get("input") or "Not recorded",
        "output": task.get("output") or "Not recorded",
        "errors": task.get("failure_reason") or "Not recorded",
        "retries": task.get("retry_count") if task.get("retry_count") is not None else "Not recorded",
        "links": task.get("links") or {},
        "href": task.get("href") or (work or {}).get("href") or "/workspace/agents",
        "public_id": public_id,
        "can_cancel": bool(public_id and status in OPEN_REQUEST),
        "spec_id": task.get("spec_id"),
    }


LIVE_REQUEST = ("running",)
QUEUED_REQUEST = ("queued", "plan", "choose")
FINISHED_REQUEST = ("passed", "partially_passed", "failed", "skipped")
# The workflow starts only after the specification is reviewed and approved.
# testing is the QA step of that started workflow.
LIVE_SPEC_BOARD = ("auto", "testing")
AUTO_PIPELINE_BOARD = ("tickets", "code", "offer_qa")
LIVE_WORKFLOW_STATUSES = {"running", "auto", "testing", "tickets", "code", "offer_qa"}
QUEUED_SPEC_BOARD = (
    "choose", "queued", "prd", "tickets", "code",
    "WAITING_PRD_APPROVAL", "note_prd", "note_tickets", "note_code", "offer_qa",
)
STARTED_SPEC_STAGE = {
    "tickets": "planning",
    "note_tickets": "planning",
    "code": "development",
    "note_code": "development",
    "offer_qa": "review",
    "auto": "requirements",
    "testing": "qa",
}
FINISHED_SPEC_BOARD = ("finished", "stopped", "skipped")


def _started_workflow_stage(store, scope) -> str:
    """Current planet after a specification is reviewed and approved. Empty before that."""
    where, params = _where(scope, "specifications")
    marks = ",".join("?" for _ in STARTED_SPEC_STAGE)
    row = _latest_row(
        store,
        f"""SELECT status FROM specifications
            WHERE {where} AND status IN ({marks})
              AND prd_status = 'APPROVED'
            ORDER BY id DESC LIMIT 1""",
        [*params, *STARTED_SPEC_STAGE],
    )
    if row is None:
        return ""
    return STARTED_SPEC_STAGE.get(str(row.get("status") or ""), "")


def _request_board(store, scope) -> dict:
    names = _project_names(scope)
    live = [_request_board_row(store, scope, row, names) for row in _request_board_rows(store, scope, LIVE_REQUEST, 8)]
    live.extend(_spec_board_row(scope, row, names) for row in _live_spec_board_rows(store, scope, 8))
    live.extend(_dev_board_row(scope, row, names) for row in _dev_board_rows(store, scope, ("testing",), 8))
    live = [row for row in live if row.get("record_kind") != "development" or _development_has_open_stage(store, row)]
    queued = [_request_board_row(store, scope, row, names) for row in _request_board_rows(store, scope, QUEUED_REQUEST, 8)]
    live_spec_ids = {row.get("spec_id") for row in live if row.get("spec_id")}
    queued.extend(
        _spec_board_row(scope, row, names)
        for row in _spec_board_rows(store, scope, QUEUED_SPEC_BOARD, 8)
        if row.get("id") not in live_spec_ids
    )
    queued.extend(
        row for row in (_dev_board_row(scope, item, names) for item in _dev_board_rows(store, scope, OPEN_DEV, 8))
        if _development_has_open_stage(store, row)
    )
    completed = [_request_board_row(store, scope, row, names) for row in _request_board_rows(store, scope, FINISHED_REQUEST, 12)]
    completed.extend(_spec_board_row(scope, row, names) for row in _spec_board_rows(store, scope, FINISHED_SPEC_BOARD, 12))
    _mark_open_stages(store, [*live, *queued, *completed])
    live = _merge_lane_rows(live)[:8]
    queued = _merge_lane_rows(queued)
    open_queued = [row for row in queued if row.get("open_stage")]
    other_queued = [row for row in queued if not row.get("open_stage")]
    open_queued.sort(key=lambda row: (-int(row.get("queue_priority") or 0), int(row.get("queue_id") or 0)))
    other_queued.sort(key=lambda row: str(row.get("created_at") or ""))
    queued = (open_queued + other_queued)[: max(8, len(open_queued))]
    completed = completed[:12]
    current = live[0] if live else None
    return {
        "status": "running" if live else ("queued" if queued else "idle"),
        "current": current,
        "live": live,
        "queued": queued,
        "completed": completed,
    }


def _request_board_rows(store, scope, statuses: tuple[str, ...], limit: int) -> list[dict]:
    where, params = _where(scope, "requests")
    marks = ",".join("?" for _ in statuses)
    return _rows(
        store,
        f"""SELECT id, public_id, status, project_id, created_at, started_at, finished_at, source, slack_channel, thread_ts
            FROM requests WHERE {where} AND status IN ({marks})
            ORDER BY id DESC LIMIT {int(limit)}""",
        [*params, *statuses],
    )


def _request_board_row(store, scope, row: dict, names: dict) -> dict:
    public_id = row.get("public_id") or ""
    jobs = _rows(
        store,
        """SELECT id, status, pipeline_id, started_at, finished_at, report_url, failure_reason
           FROM jobs WHERE request_id = ? ORDER BY id""",
        (row["id"],),
    )
    counts = None
    step = ""
    report = ""
    for job in jobs:
        live = _job_live_status(job)
        if live.get("counts") and counts is None:
            counts = live["counts"]
            step = live.get("step") or ""
        if job.get("report_url") and not report:
            report = job["report_url"]
    progress = "Not recorded"
    percent = None
    if isinstance(counts, dict) and counts.get("total"):
        progress = f"{counts.get('done', 0)} of {counts['total']}"
        percent = round(100 * int(counts.get("done") or 0) / int(counts["total"]))
    status = row.get("status") or ""
    return {
        "public_id": public_id,
        "status": status or "Not recorded",
        "project": names.get(row.get("project_id")) or "Unlinked",
        "progress": progress,
        "percent": percent,
        "step": step or "Not recorded",
        "created_at": row.get("created_at"),
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "href": f"/r/{public_id}" if public_id else "/workspace/requests",
        "report_href": report,
        "can_cancel": bool(public_id and status in OPEN_REQUEST),
        "stages": _request_board_stages(row),
        "source": source_label(row),
        "thread_ts": row.get("thread_ts") or "",
        "record_kind": "request",
        "record_id": row["id"],
    }


def _spec_board_rows(store, scope, statuses: tuple[str, ...], limit: int) -> list[dict]:
    where, params = _where(scope, "specifications")
    marks = ",".join("?" for _ in statuses)
    return _rows(
        store,
        f"""SELECT * FROM specifications WHERE {where} AND status IN ({marks})
            ORDER BY id DESC LIMIT {int(limit)}""",
        [*params, *statuses],
    )


def _live_spec_board_rows(store, scope, limit: int) -> list[dict]:
    """Auto and QA specifications, plus auto-mode specs still in tickets, code, or review."""
    where, params = _where(scope, "specifications")
    live_marks = ",".join("?" for _ in LIVE_SPEC_BOARD)
    auto_marks = ",".join("?" for _ in AUTO_PIPELINE_BOARD)
    return _rows(
        store,
        f"""SELECT * FROM specifications WHERE {where} AND (
                status IN ({live_marks})
                OR (auto_mode = '1' AND status IN ({auto_marks}))
            )
            ORDER BY id DESC LIMIT {int(limit)}""",
        [*params, *LIVE_SPEC_BOARD, *AUTO_PIPELINE_BOARD],
    )


def _dev_board_rows(store, scope, statuses: tuple[str, ...], limit: int) -> list[dict]:
    where, params = _where(scope, "developments")
    marks = ",".join("?" for _ in statuses)
    return _rows(
        store,
        f"""SELECT * FROM developments WHERE {where} AND status IN ({marks})
            ORDER BY id DESC LIMIT {int(limit)}""",
        [*params, *statuses],
    )


def _dev_board_row(scope, row: dict, names: dict) -> dict:
    status = str(row.get("status") or "")
    return {
        "development_id": row["id"],
        "record_id": row["id"],
        "thread_ts": row.get("thread_ts") or "",
        "public_id": row.get("ticket") or f"Development {row['id']}",
        "status": status or "Not recorded",
        "project": names.get(row.get("project_id")) or "Unlinked",
        "progress": "Not recorded",
        "percent": None,
        "step": status.replace("_", " ") or "Not recorded",
        "created_at": row.get("created_at"),
        "started_at": row.get("created_at"),
        "finished_at": None,
        "href": "/workspace/development",
        "report_href": "",
        "can_cancel": False,
        "stages": [],
        "source": source_label(row),
        "record_kind": "development",
    }


def _development_has_open_stage(store, row: dict) -> bool:
    found = store.conn.execute(
        """SELECT 1 FROM stage_tasks
           WHERE request_kind = 'development' AND request_id = ?
             AND status IN ('queued', 'running', 'waiting')
           LIMIT 1""",
        (int(row["development_id"]),),
    ).fetchone()
    return bool(found)


def _mark_open_stages(store, rows: list[dict]) -> None:
    for row in rows:
        kind = row.get("record_kind")
        record_id = row.get("spec_id") or row.get("development_id") or row.get("record_id")
        if kind not in {"specification", "development", "request"} or not record_id:
            row["open_stage"] = False
            continue
        found = store.conn.execute(
            """SELECT id, priority FROM stage_tasks
               WHERE request_kind = ? AND request_id = ?
                 AND status IN ('queued', 'running', 'waiting')
               ORDER BY priority DESC, id ASC
               LIMIT 1""",
            (kind, int(record_id)),
        ).fetchone()
        row["open_stage"] = bool(found)
        row["queue_id"] = int(found["id"]) if found else None
        row["queue_priority"] = int(found["priority"]) if found else 0


def _spec_board_row(scope, row: dict, names: dict) -> dict:
    page_id = _page_id(row) or f"QH-{row['id']}"
    status = str(row.get("status") or "")
    started = None if status == "choose" else (row.get("created_at") or "")
    finished = row.get("finished_at") if status in FINISHED_SPEC_BOARD else None
    step = _next_action(status)
    if step == "Open record":
        step = status.replace("_", " ") or "Not recorded"
    return {
        "spec_id": row["id"],
        "thread_ts": row.get("thread_ts") or "",
        "public_id": row.get("brief") or f"Specification {row['id']}",
        "status": status or "Not recorded",
        "project": names.get(row.get("project_id")) or "Unlinked",
        "progress": "Not recorded",
        "percent": None,
        "step": step,
        "created_at": row.get("created_at"),
        "started_at": started,
        "finished_at": finished,
        "href": f"/prd/{page_id}",
        "report_href": "",
        "can_cancel": False,
        "stages": _spec_board_stages(row),
        "source": source_label(row),
        "record_kind": "specification",
        "auto_mode": row.get("auto_mode") or "",
    }


def _spec_board_stages(row: dict) -> list[dict]:
    status = str(row.get("status") or "")
    created = row.get("created_at")
    finished = row.get("finished_at")
    started = status not in {"", "choose"}
    waiting = status in QUEUED_SPEC_BOARD
    live_now = (
        status in LIVE_SPEC_BOARD
        or status == "testing"
        or (str(row.get("auto_mode") or "") == "1" and status in AUTO_PIPELINE_BOARD)
    )
    finished_now = status in FINISHED_SPEC_BOARD
    return [
        {"label": "Request created", "state": "completed" if created else "pending", "when": created},
        {
            "label": "Started",
            "state": "completed" if started else ("current" if status == "choose" else "pending"),
            "when": created if started else None,
        },
        {
            "label": "Review" if waiting else "Running",
            "state": "current" if waiting or live_now else ("completed" if finished_now else "pending"),
            "when": created if waiting or live_now or finished_now else None,
            "detail": status if waiting or live_now else "",
        },
        {
            "label": "Finished",
            "state": "completed" if finished_now else "pending",
            "when": finished,
            "detail": status if finished_now else "",
        },
    ]


def _request_board_stages(row: dict) -> list[dict]:
    status = str(row.get("status") or "")
    created = row.get("created_at")
    started = row.get("started_at")
    finished = row.get("finished_at")
    queued_now = status in QUEUED_REQUEST
    live_now = status in LIVE_REQUEST
    finished_now = status in FINISHED_REQUEST
    return [
        {
            "label": "Request created",
            "state": "completed" if created else "pending",
            "when": created,
        },
        {
            "label": "Queued",
            "state": "current" if queued_now else ("completed" if created else "pending"),
            "when": created,
        },
        {
            "label": "Running",
            "state": "current" if live_now else ("completed" if started else "pending"),
            "when": started,
        },
        {
            "label": "Finished",
            "state": "completed" if finished_now or finished else "pending",
            "when": finished,
            "detail": status if finished_now else "",
        },
    ]


def _latest_spec(store, scope) -> dict | None:
    where, params = _where(scope, "specifications")
    return _latest_row(store, f"SELECT * FROM specifications WHERE {where} ORDER BY id DESC LIMIT 1", params)


def _latest_dev(store, scope) -> dict | None:
    where, params = _where(scope, "developments")
    return _latest_row(store, f"SELECT * FROM developments WHERE {where} ORDER BY id DESC LIMIT 1", params)


def _agent_outputs(store, scope, agents: list[dict]) -> list[dict]:
    spec = _latest_spec(store, scope)
    development = _latest_dev(store, scope)
    jobs = _job_rows(store, scope)
    approvals = _approvals(store, scope)
    outputs = []
    for agent in agents:
        key = agent["agent_key"]
        item = {
            "agent_key": key,
            "display_name": agent["display_name"],
            "responsibility": agent.get("responsibility") or AGENT_RESPONSIBILITY[key],
            "title": "Not recorded",
            "status": "Not recorded",
            "input": "Not recorded",
            "output": "Not recorded",
            "href": agent.get("detail_href") or "/workspace/agents",
            "spec_id": None,
            "links": {},
        }
        if key == "requirements" and spec:
            task = _spec_task(store, scope, spec)
            item.update({
                "title": task["title"],
                "status": task["status"],
                "input": task["input"] or "Not recorded",
                "output": task["output"] or "Not recorded",
                "href": task["href"],
                "spec_id": spec["id"],
                "links": task["links"],
            })
        elif key == "planning":
            if spec and (spec.get("ticket_queue") or spec.get("ai_spec")):
                tickets = _ticket_output(spec.get("ticket_queue"))
                item.update({
                    "title": spec.get("brief") or f"Specification {spec['id']}",
                    "status": spec.get("status") or "Not recorded",
                    "input": _clip(spec.get("brief")) or "Not recorded",
                    "output": tickets or _clip(spec.get("ai_spec")) or "Not recorded",
                    "href": "/workspace/specifications",
                    "spec_id": spec["id"],
                    "links": _task_links(spec),
                })
            elif development:
                task = _dev_task(scope, development)
                item.update({
                    "title": task["title"],
                    "status": task["status"],
                    "input": task["input"] or "Not recorded",
                    "output": task["output"] or "Not recorded",
                    "href": task["href"],
                    "links": task["links"],
                })
        elif key == "development" and development:
            task = _dev_task(scope, development)
            item.update({
                "title": task["title"],
                "status": task["status"],
                "input": task["input"] or "Not recorded",
                "output": task["output"] or "Not recorded",
                "href": task["href"],
                "links": task["links"],
            })
        elif key == "review" and approvals:
            row = approvals[0]
            item.update({
                "title": row.get("title") or "Not recorded",
                "status": row.get("status") or "Not recorded",
                "input": _clip(row.get("brief") or row.get("title")) or "Not recorded",
                "output": _clip(row.get("next_action") or row.get("status")) or "Not recorded",
                "href": row.get("href") or "/workspace/approvals",
                "spec_id": row.get("id") if row.get("kind") == "Specification" else None,
                "links": {"prd": row.get("prd_href") or ""},
            })
        elif key == "qa" and jobs:
            task = _job_task(store, scope, jobs[0])
            item.update({
                "title": task["title"],
                "status": task["status"],
                "input": task["input"] or "Not recorded",
                "output": task["output"] or "Not recorded",
                "href": task["href"],
                "spec_id": task.get("spec_id"),
                "links": task["links"],
            })
        elif key == "reporting":
            reported = next((row for row in jobs if row.get("report_url")), None)
            if reported:
                task = _job_task(store, scope, reported)
                item.update({
                    "title": task["title"],
                    "status": task["status"],
                    "input": task["input"] or "Not recorded",
                    "output": reported.get("report_url") or task["output"] or "Not recorded",
                    "href": reported.get("report_url") or task["href"],
                    "spec_id": task.get("spec_id"),
                    "links": task["links"],
                })
        outputs.append(item)
    return outputs


def _execution_history(store, scope) -> list[dict]:
    names = _project_names(scope)
    rows = []
    where, params = _where(scope, "specifications")
    for row in _rows(store, f"SELECT * FROM specifications WHERE {where} ORDER BY id DESC LIMIT 40", params):
        rows.append({
            "agent_key": "requirements",
            "kind": "Specification",
            "title": row.get("brief") or f"Specification {row['id']}",
            "request": "Not recorded",
            "project": names.get(row.get("project_id")) or "Unlinked",
            "status": row.get("status") or "",
            "when": row.get("review_ts") or row.get("created_at"),
            "href": f"/prd/{_page_id(row)}" if _page_id(row) else "/workspace/specifications",
            "spec_id": row["id"],
            "public_id": "",
        })
    where, params = _where(scope, "developments")
    for row in _rows(store, f"SELECT * FROM developments WHERE {where} ORDER BY id DESC LIMIT 40", params):
        rows.append({
            "agent_key": "development",
            "kind": "Development",
            "title": row.get("ticket") or row.get("summary") or f"Development {row['id']}",
            "request": row.get("ticket") or "Not recorded",
            "project": names.get(row.get("project_id")) or "Unlinked",
            "status": row.get("status") or "",
            "when": row.get("review_ts") or row.get("created_at"),
            "href": "/workspace/development",
            "spec_id": None,
            "public_id": "",
        })
    for row in _job_rows(store, scope)[:40]:
        rows.append({
            "agent_key": "qa" if not row.get("report_url") else "reporting",
            "kind": "QA job" if not row.get("report_url") else "Report",
            "title": row.get("public_id") or f"Job {row.get('id')}",
            "request": row.get("public_id") or "Not recorded",
            "project": names.get(row.get("project_id")) or "Unlinked",
            "status": row.get("status") or "",
            "when": row.get("finished_at") or row.get("started_at") or row.get("created_at"),
            "href": row.get("report_url") or (f"/r/{row['public_id']}" if row.get("public_id") else "/workspace/qa"),
            "spec_id": None,
            "public_id": row.get("public_id") or "",
        })
    where, params = _where(scope, "requests")
    for row in _rows(
        store,
        f"""SELECT public_id, status, project_id, created_at, finished_at FROM requests
            WHERE {where} ORDER BY id DESC LIMIT 40""",
        params,
    ):
        rows.append({
            "agent_key": "qa",
            "kind": "Request",
            "title": row["public_id"],
            "request": row["public_id"],
            "project": names.get(row.get("project_id")) or "Unlinked",
            "status": row.get("status") or "",
            "when": row.get("finished_at") or row.get("created_at"),
            "href": f"/r/{row['public_id']}",
            "spec_id": None,
            "public_id": row["public_id"],
        })
    rows.sort(key=lambda item: item.get("when") or "", reverse=True)
    return rows[:80]


def _activity(store, scope) -> list[dict]:
    events = []
    where, params = _where(scope, "requests")
    for row in _rows(
        store,
        f"""SELECT public_id, status, created_at, finished_at FROM requests
            WHERE {where} ORDER BY id DESC LIMIT 12""",
        params,
    ):
        events.append({
            "when": row.get("finished_at") or row.get("created_at"),
            "title": f"Request {row['public_id']}",
            "kind": "Delivery" if row.get("finished_at") else "Request",
            "detail": row["status"],
            "href": f"/r/{row['public_id']}",
        })
    where, params = _where(scope, "specifications")
    for row in _rows(
        store,
        f"""SELECT * FROM specifications
            WHERE {where} ORDER BY id DESC LIMIT 8""",
        params,
    ):
        page_id = row.get("prd_page_id") or row.get("confluence_page_id")
        events.append({
            "when": row.get("review_ts") or row.get("created_at"),
            "title": row.get("brief") or f"Specification {row['id']}",
            "kind": "Approval" if row.get("status") in AWAITING_SPEC else "Specification",
            "detail": row["status"],
            "href": f"/prd/{page_id}" if page_id else "/workspace/specifications",
        })
    where, params = _where(scope, "developments")
    for row in _rows(
        store,
        f"""SELECT ticket, summary, status, created_at, review_ts FROM developments
            WHERE {where} ORDER BY id DESC LIMIT 8""",
        params,
    ):
        events.append({
            "when": row.get("review_ts") or row.get("created_at"),
            "title": row.get("ticket") or row.get("summary") or "Development",
            "kind": "Development",
            "detail": row["status"],
            "href": "/workspace/development",
        })
    grouped = {}
    for item in events:
        grouped.setdefault(item["kind"], []).append(item)
    mixed = []
    for rows in grouped.values():
        rows.sort(key=lambda item: item.get("when") or "", reverse=True)
        mixed.extend(rows[:6])
    mixed.sort(key=lambda item: item.get("when") or "", reverse=True)
    return mixed[:20]


def _project_health(store, scope) -> list[dict]:
    health = []
    for project in scope["projects"]:
        project_scope = dict(scope)
        project_scope["project_id"] = project["id"]
        linked_requests = _count(store, "requests", project_scope)
        linked = linked_requests + _count(store, "specifications", project_scope)
        completed = _count(store, "requests", project_scope, COMPLETED_REQUEST)
        failed = _count(store, "requests", project_scope, FAILED_REQUEST)
        in_progress = _count(store, "requests", project_scope, OPEN_REQUEST)
        if not linked_requests:
            health_status = "No linked requests"
        elif failed:
            health_status = "Blocked"
        elif completed == linked_requests:
            health_status = "Completed"
        elif in_progress:
            health_status = "In progress"
        else:
            health_status = project["status"]
        health.append({
            "id": project["id"],
            "name": project["name"],
            "status": health_status,
            "project_status": project["status"],
            "workspace_name": project.get("workspace_name"),
            "linked_work": linked,
            "failed": failed,
            "in_progress": in_progress,
            "blockers": failed,
            "progress": _progress(completed, linked_requests),
            "overdue": None,
            "href": f"/workspace/requests?project_id={project['id']}",
        })
    return health


def _needs_attention(store, scope) -> list[dict]:
    items = []
    jobs_by_request = {}
    for row in _job_rows(store, scope):
        jobs_by_request.setdefault(row.get("public_id"), []).append(row)
    where, params = _where(scope, "requests")
    failed_request_ids = {
        row["public_id"]
        for row in _rows(
            store,
            f"""SELECT public_id FROM requests WHERE {where} AND status = 'failed'""",
            params,
        )
    }
    for row in _rows(
        store,
        f"""SELECT public_id, status, requester, created_at, finished_at FROM requests
            WHERE {where} AND status = 'failed' ORDER BY id DESC LIMIT 8""",
        params,
    ):
        jobs = jobs_by_request.get(row["public_id"], [])
        failed_jobs = [job for job in jobs if job.get("status") == "failed"]
        reason = "Request status is failed."
        href = f"/r/{row['public_id']}"
        if failed_jobs:
            job = failed_jobs[0]
            reason = (
                f"Request status is failed. QA job {job.get('platform') or ''} is failed. "
                + (job.get("failure_reason") or "Failure reason not recorded.")
            )
            href = job.get("report_url") or href
        items.append({
            "kind": "Failed request",
            "title": row["public_id"],
            "status": row["status"],
            "reason": reason.strip(),
            "href": href,
            "when": row.get("finished_at") or row.get("created_at"),
        })
    for row in _job_rows(store, scope):
        if row.get("status") in OPEN_JOB:
            items.append({
                "kind": "Job in execution",
                "title": f"{row.get('public_id') or 'Job'} · {row.get('platform')}",
                "status": row["status"],
                "reason": "Job is queued or running.",
                "href": row.get("report_url") or (f"/r/{row['public_id']}" if row.get("public_id") else "/workspace/jobs"),
                "when": row.get("started_at") or row.get("created_at"),
            })
        elif row.get("status") == "failed" and row.get("public_id") not in failed_request_ids:
            items.append({
                "kind": "Failed QA job",
                "title": f"{row.get('public_id') or 'Job'} · {row.get('platform')}",
                "status": row["status"],
                "reason": row.get("failure_reason") or "Failure reason not recorded.",
                "href": row.get("report_url") or (f"/r/{row['public_id']}" if row.get("public_id") else "/workspace/qa"),
                "when": row.get("finished_at") or row.get("created_at"),
            })
    for row in _approvals(store, scope)[:8]:
        items.append({
            "kind": "Pending approval",
            "title": row["title"],
            "status": row["status"],
            "reason": row.get("next_action") or "Waiting for a person to review.",
            "href": row["href"],
            "when": row.get("updated_at"),
        })
    if not scope["project_id"]:
        providers = store.conn.execute(
            """SELECT name, last_error FROM ai_providers
               WHERE organisation_id = ? AND enabled = 1 AND last_error IS NOT NULL AND last_error != ''
               ORDER BY id""",
            (scope["organisation_id"],),
        ).fetchall()
        for row in providers:
            items.append({
                "kind": "Provider credential",
                "title": row["name"],
                "status": "failed",
                "reason": row["last_error"],
                "href": "/admin/providers",
                "when": None,
            })
        integrations = store.conn.execute(
            """SELECT name, kind, status, last_error FROM integrations
               WHERE organisation_id = ? AND status != 'connected' ORDER BY id""",
            (scope["organisation_id"],),
        ).fetchall()
        for row in integrations:
            items.append({
                "kind": "Integration",
                "title": row["name"] or row["kind"],
                "status": row["status"],
                "reason": row["last_error"] or "Integration is not connected.",
                "href": "/admin",
                "when": None,
            })
    return items[:24]


def _paginate(rows: list[dict], page: int, page_size: int) -> dict:
    size = min(max(int(page_size or PAGE_SIZE), 1), 100)
    total = len(rows)
    pages = max(1, (total + size - 1) // size) if total else 1
    current = min(max(int(page or 1), 1), pages)
    start = (current - 1) * size
    return {
        "rows": rows[start:start + size],
        "page": current,
        "page_size": size,
        "pages": pages,
        "total": total,
    }


def _records(store, scope, kind: str) -> list[dict]:
    with store._lock:
        if kind == "projects":
            return scope["projects"]
        if kind == "settings":
            workspace_id = scope["workspace_id"] or (scope["workspaces"][0]["id"] if scope["workspaces"] else None)
            workspace = next((row for row in scope["workspaces"] if row["id"] == workspace_id), None)
            return [workspace] if workspace else []
        if kind == "agents":
            return _agents(store, scope)
        if kind == "approvals":
            return _approvals(store, scope)
        if kind == "activity":
            return _activity(store, scope)
        if kind == "reports":
            return _report_rows(store, scope)
        if kind in {"jobs", "qa"}:
            return _job_rows(store, scope)
        if kind == "bugs":
            return _bug_rows(store, scope)
        table = {
            "requests": "requests",
            "specifications": "specifications",
            "development": "developments",
            "support": "support_cases",
        }.get(kind)
        if table is None:
            raise KeyError("record")
        where, params = _where(scope, table)
        return _rows(store, f"SELECT * FROM {table} WHERE {where} ORDER BY id DESC", params)


def _members(store, scope) -> list[dict]:
    rows = store.conn.execute(
        """SELECT u.id, u.email, u.name, u.status, m.role_key, m.workspace_id
           FROM memberships m
           JOIN users u ON u.id = m.user_id
           WHERE m.organisation_id = ?
           ORDER BY u.email""",
        (scope["organisation_id"],),
    ).fetchall()
    members = []
    allowed = set(scope["allowed_workspace_ids"])
    for row in rows:
        if row["workspace_id"] and row["workspace_id"] not in allowed:
            continue
        if scope["workspace_id"] and row["workspace_id"] and row["workspace_id"] != scope["workspace_id"]:
            continue
        members.append(dict(row))
    return members


def _job_where(scope) -> tuple[str, list]:
    clause = ["jobs.organisation_id = ?"]
    params: list = [scope["organisation_id"]]
    if scope["workspace_id"]:
        clause.append("jobs.workspace_id = ?")
        params.append(scope["workspace_id"])
    elif scope["allowed_workspace_ids"]:
        marks = ",".join("?" for _ in scope["allowed_workspace_ids"])
        clause.append(f"(jobs.workspace_id IN ({marks}) OR jobs.workspace_id IS NULL)")
        params.extend(scope["allowed_workspace_ids"])
    if scope["project_id"]:
        clause.append("jobs.project_id = ?")
        params.append(scope["project_id"])
    if scope["date_from"]:
        clause.append("jobs.created_at >= ?")
        params.append(scope["date_from"])
    if scope["date_to"]:
        clause.append("jobs.created_at <= ?")
        params.append(scope["date_to"] + "T23:59:59")
    return " AND ".join(clause), params


def _job_rows(store, scope) -> list[dict]:
    where, params = _job_where(scope)
    return _rows(
        store,
        f"""SELECT jobs.*, requests.public_id, requests.requester, requests.requester_name, requests.plan_ticket,
                   requests.thread_ts, requests.slack_channel, requests.source
            FROM jobs JOIN requests ON requests.id = jobs.request_id
            WHERE {where}
            ORDER BY jobs.id DESC""",
        params,
    )


def _bug_rows(store, scope) -> list[dict]:
    where, params = _where(scope, "bugs")
    where = where.replace("organisation_id", "bugs.organisation_id").replace("workspace_id", "bugs.workspace_id").replace("project_id", "bugs.project_id").replace("created_at", "bugs.created_at")
    return _rows(
        store,
        f"""SELECT bugs.*, requests.public_id, requests.plan_ticket,
                   requests.thread_ts, requests.slack_channel, requests.source
            FROM bugs LEFT JOIN requests ON requests.id = bugs.request_id
            WHERE {where}
            ORDER BY bugs.id DESC""",
        params,
    )


def _report_rows(store, scope) -> list[dict]:
    return _job_rows(store, scope)


def _workspace_login_page() -> str:
    page = _login_page(True)
    return page.replace("window.location = '/admin';", "window.location = '/workspace';").replace(
        "FORGE admin · Sign in", "FORGE workspace · Sign in"
    )


def _workspace_nav(active: str) -> str:
    items = []
    for href, label in NAV:
        cls = "active" if label == active else ""
        items.append(
            f'<a href="{href}" class="{cls}" title="{html.escape(label)}" aria-label="{html.escape(label)}">'
            f'<span class="tab-icon">{NAV_ICONS[label]}</span>'
            f'<span class="tab-label">{html.escape(label)}</span></a>'
        )
    return (
        '<aside class="sidebar" id="sidebar">'
        '<div class="sidebar-head">'
        '<span class="sidebar-brand">FORGE</span>'
        '<button type="button" id="sidebar-toggle" aria-controls="sidebar" aria-expanded="true" '
        'aria-label="Close sidebar" title="Close sidebar">'
        '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">'
        '<path d="M15 6 9 12l6 6"/></svg>'
        "</button></div>"
        '<nav class="tabs" aria-label="Workspace">' + "".join(items) + "</nav>"
        '<div class="sidebar-foot">'
        '<a href="/admin" title="Admin Control Centre" aria-label="Admin Control Centre">'
        '<span class="tab-label">Admin Control Centre</span></a>'
        '<button type="button" id="logout" title="Sign out" aria-label="Sign out">'
        '<span class="tab-label">Sign out</span></button>'
        "</div></aside>"
    )


def _filters() -> str:
    return """
    <form id="filters" class="filters">
      <label>Workspace <select name="workspace_id"><option value="">All workspaces</option></select></label>
      <label>Project <select name="project_id"><option value="">All projects</option></select></label>
      <label>From <input name="date_from" type="date"></label>
      <label>To <input name="date_to" type="date"></label>
      <button type="submit" disabled>Apply filters</button>
    </form>
    <p id="status" class="muted">Loading workspace…</p>
    <p id="error" class="error" hidden></p>
    """


def _filter_script(loader: str) -> str:
    return f"""
    const status = document.getElementById('status');
    const error = document.getElementById('error');
    function escapeHtml(value) {{
      return String(value ?? '').replace(/[&<>"']/g, (char) => ({{
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
      }}[char]));
    }}
    function statusTag(value) {{
      const status = String(value || '').toLowerCase().replaceAll('_', ' ');
      const kind = status === 'failed' || status === 'stopped' ? 'failed'
        : status === 'skipped' || status === 'skip' ? 'skipped'
        : status === 'passed' || status === 'partially passed' || status === 'finished' || status === 'validated' ? 'passed'
        : status === 'running' ? 'running'
        : 'pending';
      return `<span class="tag ${{kind}}">${{escapeHtml(String(value || '').replaceAll('_', ' '))}}</span>`;
    }}
    function formatWhen(value) {{
      if (value == null || value === '') return '';
      const raw = String(value);
      const slack = raw.match(/^(\\d{{10}})(?:\\.\\d+)?$/);
      const date = slack ? new Date(Number(slack[1]) * 1000) : new Date(raw);
      return Number.isNaN(date.getTime()) ? escapeHtml(raw) : escapeHtml(date.toLocaleString());
    }}
    function statusKind(value) {{
      const status = String(value || '').toLowerCase().replaceAll('_', ' ');
      return status === 'failed' || status === 'stopped' ? 'failed'
        : status === 'skipped' || status === 'skip' ? 'skipped'
        : status === 'passed' || status === 'partially passed' || status === 'finished' || status === 'validated' ? 'passed'
        : 'pending';
    }}
    function fillFilters(data) {{
      const form = document.getElementById('filters');
      const selectedWorkspace = form.workspace_id.value;
      const selectedProject = form.project_id.value;
      const workspaceHtml = '<option value="">All workspaces</option>' + (data.workspaces || []).map(
        (item) => `<option value="${{item.id}}">${{escapeHtml(item.name)}}</option>`).join('');
      const projectHtml = '<option value="">All projects</option>' + (data.projects || []).map(
        (item) => `<option value="${{item.id}}">${{escapeHtml(item.name)}}</option>`).join('');
      if (form.workspace_id.dataset.options !== workspaceHtml) {{
        form.workspace_id.innerHTML = workspaceHtml;
        form.workspace_id.dataset.options = workspaceHtml;
      }}
      if (form.project_id.dataset.options !== projectHtml) {{
        form.project_id.innerHTML = projectHtml;
        form.project_id.dataset.options = projectHtml;
      }}
      form.workspace_id.value = selectedWorkspace;
      form.project_id.value = selectedProject;
      if (window.syncFilterButtons) window.syncFilterButtons();
    }}
    function queryString() {{
      const form = document.getElementById('filters');
      const params = new URLSearchParams();
      if (form.workspace_id.value) params.set('workspace_id', form.workspace_id.value);
      if (form.project_id.value) params.set('project_id', form.project_id.value);
      if (form.date_from.value) params.set('date_from', form.date_from.value);
      if (form.date_to.value) params.set('date_to', form.date_to.value);
      return params.toString();
    }}
    async function load() {{
      if (!window.workspaceReady) {{
        status.hidden = false;
        status.textContent = 'Loading workspace…';
      }}
      error.hidden = true;
      try {{
        {loader}
      }} finally {{
        window.workspaceReady = true;
      }}
    }}
    document.getElementById('filters').addEventListener('submit', (event) => {{
      event.preventDefault();
      load();
    }});
    load();
    """


def _workspace_chat_panel() -> str:
    return """
    <aside class="workspace-chat" id="workspace-chat" aria-label="FORGE chat">
      <div class="workspace-chat-head">
        <div class="chat-head-copy">
          <p class="kicker">FORGE chat</p>
          <h2>Start a flow</h2>
        </div>
        <button type="button" id="chat-toggle" aria-controls="workspace-chat" aria-expanded="true" aria-label="Close chat" title="Close chat">
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="M15 6 9 12l6 6"/>
          </svg>
        </button>
      </div>
      <div class="workspace-chat-log" id="chat-log"><p class="chat-empty">Choose a flow, or type a qualityhub command.</p></div>
      <div class="workspace-chat-compose">
        <div class="chat-starters-panel" id="chat-starters-panel">
          <div class="chat-starters-head">
            <span>Flows</span>
            <button type="button" id="chat-starters-toggle" aria-expanded="true" aria-controls="chat-starters" aria-label="Minimize flows" title="Minimize flows">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                <path d="M6 15 12 9l6 6"/>
              </svg>
            </button>
          </div>
          <div class="chat-starters" id="chat-starters">
            <button type="button" data-chat-start="qualityhub">Test request</button>
            <button type="button" data-chat-prompt="validate">Validate</button>
            <button type="button" data-chat-prompt="develop">Develop</button>
            <button type="button" data-chat-prompt="specify">Specify</button>
            <button type="button" data-chat-prompt="support">Support</button>
          </div>
        </div>
        <label>Message
          <textarea id="chat-text" rows="1" placeholder="qualityhub specify Add a gift note"></textarea>
        </label>
        <button type="button" id="chat-send" disabled>Send</button>
        <p class="muted" id="chat-note" hidden></p>
      </div>
    </aside>
    """


def _workspace_chat_script() -> str:
    return """
    (() => {
      const log = document.getElementById('chat-log');
      const box = document.getElementById('chat-text');
      const note = document.getElementById('chat-note');
      const send = document.getElementById('chat-send');
      const toggle = document.getElementById('chat-toggle');
      const panel = document.getElementById('workspace-chat');
      if (!log || !box || !send) return;
      const escapeChat = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
      }[char]));
      const plain = (value) => String(value || '')
        .replace(/<([^|>]+)\\|([^>]+)>/g, '$2')
        .replace(/<@([^>]+)>/g, '$1')
        .replace(/:[a-z0-9_+-]+:/g, '')
        .replace(/[*_`]/g, '')
        .replace(/[ \\t]+\\n/g, '\\n')
        .trim();
      const rich = (value) => {
        const text = String(value || '')
          .replace(/<@([^>]+)>/g, '$1')
          .replace(/:[a-z0-9_+-]+:/g, '')
          .replace(/[*_`]/g, '');
        const parts = [];
        const pattern = /<([^|>]+)\\|([^>]+)>/g;
        let last = 0;
        let match = pattern.exec(text);
        while (match) {
          parts.push(escapeChat(text.slice(last, match.index)));
          const href = match[1];
          const label = match[2];
          if (/^https?:\\/\\//.test(href) || href.startsWith('/')) {
            parts.push('<a href="' + escapeChat(href) + '" target="_blank" rel="noopener">' + escapeChat(label) + '</a>');
          } else {
            parts.push(escapeChat(label));
          }
          last = match.index + match[0].length;
          match = pattern.exec(text);
        }
        parts.push(escapeChat(text.slice(last)));
        return parts.join('').replace(/[ \\t]+\\n/g, '\\n').trim();
      };
      const showNote = (text, bad) => {
        note.hidden = !text;
        note.textContent = text || '';
        note.className = bad ? 'error' : 'muted';
      };
      const fieldValue = (block) => {
        const element = block.element || {};
        if (element.type === 'static_select') return (element.initial_option || {}).value || '';
        if (element.type === 'plain_text_input') return element.initial_value || '';
        return '';
      };
      const specifyStart = (message) => {
        for (const block of message.blocks || []) {
          if (block.type !== 'actions') continue;
          const found = (block.elements || []).find((element) => element.action_id === 'specify_start');
          if (found) return found;
        }
        return null;
      };
      const chatTime = (ts) => {
        const value = Number(ts);
        if (!value) return '';
        return new Date(value * 1000).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
      };
      const renderBlocks = (message) => {
        const blocks = message.blocks || [];
        if (!blocks.length) return `<div class="chat-text">${rich(message.text)}</div>`;
        const start = specifyStart(message);
        const rendered = blocks.map((block) => {
          if (block.type === 'section' || block.type === 'context') {
            const text = ((block.text || {}).text) || ((block.elements || [])[0] || {}).text || message.text;
            return `<div class="chat-text">${rich(text)}</div>`;
          }
          if (block.type === 'input') {
            const element = block.element || {};
            const label = ((block.label || {}).text) || block.block_id;
            if (element.type === 'static_select') {
              const options = element.options || (element.option_groups || []).flatMap((group) => group.options || []);
              return `<label>${escapeChat(plain(label))}<select data-chat-field="${escapeChat(block.block_id)}" data-chat-kind="select">${options.map((option) =>
                `<option value="${escapeChat(option.value)}" ${option.value === fieldValue(block) ? 'selected' : ''}>${escapeChat(plain((option.text || {}).text || option.value))}</option>`
              ).join('')}</select></label>`;
            }
            if (element.type === 'checkboxes' && block.block_id === 'auto_mode') {
              const checked = (element.initial_options || []).some((option) => option.value === 'on');
              const action = start
                ? ` data-chat-action="specify_start" data-chat-value="${escapeChat(start.value || '')}" data-chat-ts="${escapeChat(message.ts)}"`
                : '';
              return `<div class="chat-actions chat-mode" data-chat-field="auto_mode" data-chat-kind="mode" data-chat-mode="${checked ? 'on' : ''}">
                <button type="button" class="${checked ? '' : 'secondary'}"${action} data-chat-mode-set="on">Auto mode</button>
                <button type="button" class="${checked ? 'secondary' : ''}"${action} data-chat-mode-set="">Manual</button>
              </div>`;
            }
            if (element.type === 'checkboxes') {
              const checked = new Set((element.initial_options || []).map((option) => option.value));
              return `<fieldset data-chat-field="${escapeChat(block.block_id)}" data-chat-kind="checks"><legend>${escapeChat(plain(label))}</legend>${(element.options || []).map((option) =>
                `<label class="chat-check"><input type="checkbox" value="${escapeChat(option.value)}" ${checked.has(option.value) ? 'checked' : ''}> <span>${escapeChat(plain((option.text || {}).text || option.value))}</span></label>`
              ).join('')}</fieldset>`;
            }
            const tag = element.multiline ? 'textarea' : 'input';
            return `<label>${escapeChat(label)}<${tag} data-chat-field="${escapeChat(block.block_id)}" data-chat-kind="text">${escapeChat(fieldValue(block))}</${tag}></label>`;
          }
          if (block.type === 'actions') {
            const elements = (block.elements || []).filter((element) => !(start && element.action_id === 'specify_start'));
            if (!elements.length) return '';
            return `<div class="chat-actions">${elements.map((element) => {
              const label = escapeChat(((element.text || {}).text) || 'Continue');
              const kind = element.style === 'primary' ? '' : 'secondary';
              const href = String(element.url || '');
              if (/^https?:\\/\\//.test(href) || href.startsWith('/')) {
                return `<a class="${kind}" href="${escapeChat(href)}" target="_blank" rel="noopener">${label}</a>`;
              }
              return `<button type="button" class="${kind}" data-chat-action="${escapeChat(element.action_id || '')}" data-chat-value="${escapeChat(element.value || '')}" data-chat-ts="${escapeChat(message.ts)}">${label}</button>`;
            }).join('')}</div>`;
          }
          return '';
        }).join('');
        const hasForm = blocks.some((block) => block.type === 'input' || block.type === 'actions');
        return hasForm ? `<div class="chat-form">${rendered}</div>` : rendered;
      };
      const collectValues = (root) => {
        const values = {};
        root.querySelectorAll('[data-chat-field]').forEach((field) => {
          const id = field.dataset.chatField;
          if (field.dataset.chatKind === 'select') {
            values[id] = {[id]: {selected_option: {value: field.value}}};
          } else if (field.dataset.chatKind === 'checks') {
            values[id] = {[id]: {selected_options: [...field.querySelectorAll('input:checked')].map((input) => ({value: input.value}))}};
          } else if (field.dataset.chatKind === 'mode') {
            values[id] = {[id]: {selected_options: field.dataset.chatMode === 'on' ? [{value: 'on'}] : []}};
          } else {
            values[id] = {[id]: {value: field.value || ''}};
          }
        });
        return values;
      };
      const render = (data) => {
        const messages = data.messages || [];
        const person = data.requester || 'You';
        if (!messages.length) {
          log.innerHTML = '<p class="chat-empty">Choose a flow, or type a qualityhub command.</p>';
        } else {
          log.innerHTML = messages.map((message) => {
            const mine = message.user && message.user !== 'forge';
            const who = mine ? person : 'FORGE';
            const mark = escapeChat((who || 'F').slice(0, 1).toUpperCase());
            const body = mine ? `<div class="chat-text">${escapeChat(plain(message.text))}</div>` : renderBlocks(message);
            return `<article class="chat-line ${mine ? 'user' : ''}" data-chat-message="${escapeChat(message.ts)}"><span class="chat-avatar">${mark}</span><div class="chat-body"><div class="chat-meta"><span class="chat-who">${escapeChat(who)}</span><span class="chat-time">${escapeChat(chatTime(message.ts))}</span></div>${body}</div></article>`;
          }).join('');
        }
        if (data.waiting) showNote(data.waiting, false);
        log.scrollTop = log.scrollHeight;
        log.querySelectorAll('[data-chat-mode-set]').forEach((button) => {
          if (button.dataset.chatAction) return;
          button.addEventListener('click', () => {
            const field = button.closest('[data-chat-kind="mode"]');
            if (!field) return;
            field.dataset.chatMode = button.dataset.chatModeSet || '';
            field.querySelectorAll('[data-chat-mode-set]').forEach((item) => {
              item.classList.toggle('secondary', (item.dataset.chatModeSet || '') !== field.dataset.chatMode);
            });
          });
        });
        log.querySelectorAll('[data-chat-action]').forEach((button) => {
          button.addEventListener('click', async () => {
            const card = button.closest('[data-chat-message]');
            const mode = button.closest('[data-chat-kind="mode"]');
            if (mode && button.dataset.chatModeSet !== undefined) mode.dataset.chatMode = button.dataset.chatModeSet || '';
            const response = await fetch('/api/workspace/chat/action', {
              method: 'POST',
              headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({
                action_id: button.dataset.chatAction,
                value: button.dataset.chatValue,
                message_ts: button.dataset.chatTs,
                values: collectValues(card || log),
              }),
            });
            const body = await response.json();
            if (response.status === 401) { window.location = '/workspace'; return; }
            render(body);
            if (!body.ok) showNote(body.text || 'The button could not be saved.', true);
          });
        });
      };
      const loadChat = async () => {
        const response = await fetch('/api/workspace/chat');
        if (response.status === 401) { window.location = '/workspace'; return; }
        render(await response.json());
      };
      const sendChat = async (text) => {
        const response = await fetch('/api/workspace/chat', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({text}),
        });
        const body = await response.json();
        if (response.status === 401) { window.location = '/workspace'; return; }
        box.value = '';
        syncSend();
        render(body);
        if (!body.ok) showNote(body.text || 'The message could not be sent.', true);
      };
      const syncSend = () => {
        send.disabled = !(box.value || '').trim();
      };
      const sendTyped = () => {
        if (!(box.value || '').trim()) {
          syncSend();
          return;
        }
        sendChat(box.value);
      };
      box.addEventListener('input', syncSend);
      syncSend();
      send.addEventListener('click', sendTyped);
      box.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' && !event.shiftKey) {
          event.preventDefault();
          sendTyped();
        }
      });
      document.querySelectorAll('[data-chat-start]').forEach((button) => {
        button.addEventListener('click', () => sendChat(button.dataset.chatStart));
      });
      document.querySelectorAll('[data-chat-prompt]').forEach((button) => {
        button.addEventListener('click', async () => {
          const kind = button.dataset.chatPrompt;
          const titles = {
            validate: 'Validate',
            develop: 'Develop',
            specify: 'Specify',
            support: 'Support',
          };
          const hints = {
            validate: 'Ticket or merge request',
            develop: 'Ticket',
            specify: 'Specification',
            support: 'What the customer hit',
          };
          const answer = window.askPagePrompt
            ? await window.askPagePrompt(titles[kind] || 'Details', hints[kind] || 'Details', hints[kind] || 'Details')
            : '';
          if (answer && answer.trim()) sendChat('qualityhub ' + kind + ' ' + answer.trim());
        });
      });
      if (toggle && panel) {
        const applyChat = (hidden) => {
          panel.classList.toggle('chat-collapsed', hidden);
          document.body.classList.toggle('chat-collapsed', hidden);
          toggle.setAttribute('aria-expanded', hidden ? 'false' : 'true');
          toggle.setAttribute('aria-label', hidden ? 'Open chat' : 'Close chat');
          toggle.title = hidden ? 'Open chat' : 'Close chat';
          localStorage.setItem('forge_chat', hidden ? 'closed' : 'open');
        };
        applyChat(localStorage.getItem('forge_chat') === 'closed');
        toggle.addEventListener('click', () => {
          applyChat(!panel.classList.contains('chat-collapsed'));
        });
      }
      const startersPanel = document.getElementById('chat-starters-panel');
      const startersToggle = document.getElementById('chat-starters-toggle');
      const setStarters = (minimized) => {
        if (!startersPanel || !startersToggle) return;
        startersPanel.classList.toggle('starters-minimized', minimized);
        startersToggle.setAttribute('aria-expanded', minimized ? 'false' : 'true');
        startersToggle.setAttribute('aria-label', minimized ? 'Open flows' : 'Minimize flows');
        startersToggle.title = minimized ? 'Open flows' : 'Minimize flows';
        localStorage.setItem('forge-chat-starters', minimized ? 'minimized' : 'open');
      };
      if (startersToggle) {
        setStarters(localStorage.getItem('forge-chat-starters') === 'minimized');
        startersToggle.addEventListener('click', () => {
          setStarters(!startersPanel.classList.contains('starters-minimized'));
        });
      }
      loadChat();
      window.clearInterval(window.workspaceChatTimer);
      window.workspaceChatTimer = window.setInterval(loadChat, 3000);
    })();
    """


def _overview_page(user) -> str:
    body = f"""
    <header class="top home-top">
      <div>
        <p class="kicker">FORGE Workspace</p>
        <h1>Dashboard</h1>
        <p class="muted">Engineering delivery status for this workspace: what is moving, what is blocked, and what needs a person.</p>
      </div>
    </header>
    {_filters()}
    <section id="answers" class="answer-grid" hidden></section>
    <section id="kpis" class="kpi-grid" hidden></section>
    <section id="key-kpi" class="key-kpi" hidden></section>
    <section id="work" hidden></section>
    """
    script = _filter_script("""
      const response = await fetch('/api/workspace/overview?' + queryString());
      if (response.status === 401) { window.location = '/workspace'; return; }
      const data = await response.json();
      if (!response.ok) {
        status.hidden = true;
        error.hidden = false;
        error.textContent = data.error || 'Workspace dashboard could not be loaded.';
        return;
      }
      fillFilters(data);
      const answers = document.getElementById('answers');
      answers.hidden = false;
      const projectAnswer = data.answers.projects.length
        ? data.answers.projects.map((row) =>
            `${escapeHtml(row.name)}: ${escapeHtml(row.status)}${row.progress == null ? '' : ' · ' + escapeHtml(row.progress) + '%'}`
          ).join('<br>')
        : 'No projects in this workspace.';
      const agentAnswer = data.answers.agents_needing_intervention.length
        ? data.answers.agents_needing_intervention.map((agent) =>
            `${escapeHtml(agent.display_name || agent.agent_key)} · ${escapeHtml(agent.state)}`
          ).join('<br>')
        : 'No agent route needs intervention.';
      const approvalAnswer = data.answers.approval_items.length
        ? data.answers.approval_items.map((row) =>
            `${escapeHtml(row.title)}`
          ).join(', ')
        : 'Nothing is waiting for approval.';
      answers.innerHTML = [
        ['Which projects are progressing?', projectAnswer + (data.answers.unlinked_requests ? `<br>${escapeHtml(data.answers.unlinked_requests)} requests are not linked to a project.` : ''), '/workspace/projects'],
        ['Which requests are blocked?', `<strong>${escapeHtml(data.answers.blocked_requests)}</strong> failed requests`, data.kpi_links.failed],
        ['Which agents need intervention?', agentAnswer, '/workspace/agents'],
        ['What is waiting for human approval?', `<strong>${escapeHtml(data.answers.awaiting_approval)}</strong> items<br>${approvalAnswer}`, '/workspace/approvals'],
        ['What has actually been delivered?', `<strong>${escapeHtml(data.answers.delivered)}</strong> completed requests · ${data.answers.delivery_rate == null ? 'Not recorded' : escapeHtml(data.answers.delivery_rate) + '%'}`, data.kpi_links.completed],
      ].map(([question, answer, href]) =>
        `<a class="answer-card" href="${href}"><span>${escapeHtml(question)}</span><div>${answer}</div></a>`
      ).join('');
      const sparkColors = {
        total_requests: '#2ee6a6',
        completed: '#22c55e',
        in_progress: '#3b82f6',
        failed: '#f87171',
        awaiting_approval: '#f59e0b',
      };
      function sparkline(values, color) {
        const points = (values && values.length) ? values.map((value) => Number(value) || 0) : [0];
        const max = Math.max(...points, 1);
        const width = 180;
        const height = 40;
        const pad = 3;
        const step = points.length > 1 ? (width - pad * 2) / (points.length - 1) : 0;
        const coords = points.map((value, index) => {
          const x = points.length > 1 ? pad + index * step : width / 2;
          const y = height - pad - (value / max) * (height - pad * 2);
          return [x, y];
        });
        const line = coords.map((point) => point.join(',')).join(' ');
        const area = `${pad},${height - pad} ${line} ${coords[coords.length - 1][0]},${height - pad}`;
        const last = coords[coords.length - 1];
        return `<svg class="sparkline" viewBox="0 0 ${width} ${height}" aria-hidden="true"><polygon points="${area}" fill="${color}" opacity=".18"></polygon><polyline fill="none" stroke="${color}" stroke-width="2" points="${line}"></polyline><circle cx="${last[0]}" cy="${last[1]}" r="2.6" fill="${color}"></circle></svg>`;
      }
      const kpis = document.getElementById('kpis');
      kpis.hidden = false;
      kpis.innerHTML = [
        ['Total requests', data.kpis.total_requests, data.kpi_links.total_requests, '', '', 'total_requests'],
        ['Completed', data.kpis.completed, data.kpi_links.completed, '', data.answers.delivery_rate, 'completed'],
        ['In progress', data.kpis.in_progress, data.kpi_links.in_progress, '', '', 'in_progress'],
        ['Failed', data.kpis.failed, data.kpi_links.failed, 'failed', '', 'failed'],
        ['Awaiting approval', data.kpis.awaiting_approval, data.kpi_links.awaiting_approval, '', '', 'awaiting_approval'],
      ].map(([label, value, href, tone, rate, key]) =>
        `<a class="kpi-card ${tone}" href="${href}"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong>${sparkline((data.kpi_charts.sparklines || {})[key], sparkColors[key])}${rate === '' ? '' : `<small>Delivery rate ${rate == null ? 'Not recorded' : escapeHtml(rate) + '%'}</small><i class="meter"><b style="width:${rate || 0}%"></b></i>`}</a>`
      ).join('');
      const keyKpi = document.getElementById('key-kpi');
      keyKpi.hidden = false;
      const labels = data.kpi_charts.labels || [];
      const volume = data.kpi_charts.volume || {created: [], finished: [], failed: []};
      const mix = data.kpi_charts.status_mix || [];
      function lineChart() {
        if (!labels.length) {
          return '<p class="muted">No stored request dates are available for this range.</p>';
        }
        const width = 640;
        const height = 240;
        const left = 36;
        const right = 16;
        const top = 16;
        const bottom = 32;
        const plotW = width - left - right;
        const plotH = height - top - bottom;
        const series = [
          ['Failed', volume.failed || [], '#f87171', ''],
          ['Finished', volume.finished || [], '#a78bfa', '7 5'],
          ['Created', volume.created || [], '#2ee6a6', '2 4'],
        ];
        const max = Math.max(1, ...series.flatMap((row) => row[1].map((value) => Number(value) || 0)));
        const xAt = (index) => left + (labels.length === 1 ? plotW / 2 : (index / (labels.length - 1)) * plotW);
        const yAt = (value) => top + plotH - ((Number(value) || 0) / max) * plotH;
        const grid = [0, 0.5, 1].map((part) => {
          const y = top + plotH - part * plotH;
          return `<line x1="${left}" y1="${y}" x2="${width - right}" y2="${y}" stroke="currentColor" opacity=".12"></line><text x="4" y="${y + 4}" fill="currentColor" opacity=".55" font-size="11">${Math.round(max * part)}</text>`;
        }).join('');
        const paths = series.map(([name, values, color, dash]) => {
          const coords = labels.map((_, index) => `${xAt(index)},${yAt(values[index] || 0)}`);
          const area = `${xAt(0)},${top + plotH} ${coords.join(' ')} ${xAt(labels.length - 1)},${top + plotH}`;
          return `<polygon points="${area}" fill="${color}" opacity=".10"></polygon><polyline fill="none" stroke="${color}" stroke-width="2.4" stroke-dasharray="${dash}" points="${coords.join(' ')}"></polyline>`;
        }).join('');
        const ticks = labels.map((label, index) => {
          if (labels.length > 8 && index !== 0 && index !== labels.length - 1 && index % Math.ceil(labels.length / 6) !== 0) return '';
          return `<text x="${xAt(index)}" y="${height - 8}" text-anchor="middle" fill="currentColor" opacity=".55" font-size="11">${escapeHtml(label.slice(5))}</text>`;
        }).join('');
        const legend = [['Created', '#2ee6a6'], ['Finished', '#a78bfa'], ['Failed', '#f87171']].map(([name, color]) =>
          `<li><span class="legend-swatch" style="background:${color}"></span>${escapeHtml(name)}</li>`
        ).join('');
        return `<div class="kpi-chart" id="volume-chart"><svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Requests created, finished, and failed by stored date">${grid}${paths}${ticks}</svg><div class="chart-tooltip" hidden></div><ul class="donut-legend chart-legend">${legend}</ul></div>`;
      }
      function mixChart() {
        const items = mix.length ? mix : [{label: 'No requests', value: 0}];
        const total = items.reduce((sum, row) => sum + (Number(row.value) || 0), 0);
        let cursor = 0;
        const colors = {Completed: '#22c55e', 'In progress': '#3b82f6', Failed: '#f87171', 'Other stored statuses': '#94a3b8', 'No requests': '#1c2740'};
        const stops = items.map((row) => {
          const value = Number(row.value) || 0;
          const start = total ? (cursor / total) * 100 : 0;
          cursor += value;
          const end = total ? (cursor / total) * 100 : 0;
          return `${colors[row.label] || '#94a3b8'} ${start}% ${end}%`;
        });
        const ring = total ? `conic-gradient(${stops.join(', ')})` : 'conic-gradient(var(--line) 0 100%)';
        const legend = items.map((row) =>
          `<li><span class="legend-swatch" style="background:${colors[row.label] || '#94a3b8'}"></span>${escapeHtml(row.label)} · ${escapeHtml(row.value)}</li>`
        ).join('');
        return `<div class="donut-wrap"><div class="donut" style="background:${ring}"><div class="donut-hole"><strong>${escapeHtml(total)}</strong><span>Requests</span></div></div><ul class="donut-legend">${legend}</ul></div>`;
      }
      keyKpi.innerHTML = '<h2>Key KPI</h2><p class="muted">' + escapeHtml(data.notes.charts) + '</p><div class="chart-grid"><article class="chart-card"><h2>Requests over time</h2><p class="muted">Daily counts from stored created and finished dates.</p>' + lineChart() + '</article><article class="chart-card"><h2>Request status mix</h2><p class="muted">Current stored request statuses in this filter.</p>' + mixChart() + '</article></div>';
      const chart = document.getElementById('volume-chart');
      if (chart && labels.length) {
        const svg = chart.querySelector('svg');
        const tip = chart.querySelector('.chart-tooltip');
        svg.addEventListener('mousemove', (event) => {
          const box = svg.getBoundingClientRect();
          const ratio = (event.clientX - box.left) / box.width;
          const index = Math.max(0, Math.min(labels.length - 1, Math.round(ratio * (labels.length - 1))));
          tip.hidden = false;
          tip.style.left = Math.max(8, event.clientX - box.left + 12) + 'px';
          tip.style.top = Math.max(8, event.clientY - box.top - 12) + 'px';
          tip.innerHTML = `<strong>${escapeHtml(labels[index])}</strong><br>Created ${escapeHtml(volume.created[index] || 0)} · Finished ${escapeHtml(volume.finished[index] || 0)} · Failed ${escapeHtml(volume.failed[index] || 0)}`;
        });
        svg.addEventListener('mouseleave', () => { tip.hidden = true; });
      }
      const liveDetail = (row) => {
        const counts = row.counts || {};
        const bits = [row.next_action || 'Open record'];
        if (row.step && row.step !== row.next_action) bits.push(row.step);
        if (counts.total != null && counts.passed != null) {
          bits.push(counts.passed + ' passed · ' + counts.failed + ' failed · ' + counts.skipped + ' skipped · ' + counts.done + ' of ' + counts.total);
        }
        return bits.join(' · ');
      };
      const work = document.getElementById('work');
      work.hidden = false;
      const liveTasks = data.active_work || [];
      work.className = 'live-task';
      work.innerHTML = '<div class="section-head"><div><h2>Live task</h2><p class="muted">Only queued or running work is shown here.</p></div></div>' +
        (liveTasks.length
          ? '<div class="live-slide"><button type="button" class="live-nav" data-live="-1" aria-label="Previous live task">‹</button><div class="live-track">' +
            liveTasks.map((row, index) =>
              `<article class="live-card${index === 0 ? ' active' : ''}"><span>${escapeHtml(row.project || 'Unlinked')}</span><strong>${escapeHtml(row.title)}</strong><small>${escapeHtml(row.stage || '')} · ${escapeHtml(row.status || '')} · ${escapeHtml(row.source_label || row.source || 'Source not recorded')}</small><small>${escapeHtml(liveDetail(row))} · ${formatWhen(row.updated_at)}</small><a href="${escapeHtml(row.href)}" target="_blank" rel="noopener">Open</a></article>`
            ).join('') + '</div><button type="button" class="live-nav" data-live="1" aria-label="Next live task">›</button></div><div class="live-dots">' +
            liveTasks.map((_, index) => `<button type="button" data-live-dot="${index}" class="${index === 0 ? 'active' : ''}" aria-label="Show live task ${index + 1}"></button>`).join('') + '</div>'
          : '<p class="muted">No live task is queued or running.</p>');
      if (liveTasks.length) {
        let liveIndex = 0;
        const showLive = (next) => {
          liveIndex = (next + liveTasks.length) % liveTasks.length;
          work.querySelectorAll('.live-card').forEach((card, index) => card.classList.toggle('active', index === liveIndex));
          work.querySelectorAll('[data-live-dot]').forEach((dot, index) => dot.classList.toggle('active', index === liveIndex));
        };
        work.querySelectorAll('[data-live]').forEach((button) => {
          button.addEventListener('click', () => showLive(liveIndex + Number(button.dataset.live)));
        });
        work.querySelectorAll('[data-live-dot]').forEach((dot) => {
          dot.addEventListener('click', () => showLive(Number(dot.dataset.liveDot)));
        });
        if (liveTasks.length > 1) {
          window.clearInterval(window.liveTaskTimer);
          window.liveTaskTimer = window.setInterval(() => showLive(liveIndex + 1), 5000);
        }
      }
      status.hidden = true;
    """)
    script += """
    window.clearInterval(window.workspaceTimer);
    window.workspaceTimer = window.setInterval(() => load(), 4000);
    """
    return _shell("Dashboard", body, script + _workspace_chat_script(), nav=_workspace_nav("Dashboard"), aside=_workspace_chat_panel())


def _section_page(user, page: str, title: str) -> str:
    kind = {
        "projects": "projects",
        "requests": "requests",
        "specifications": "specifications",
        "jobs": "jobs",
        "development": "development",
        "agents": "agents",
        "qa": "qa",
        "approvals": "approvals",
        "reports": "reports",
        "settings": "settings",
    }[page]
    intro = (
        "QA jobs, bugs, and support cases, with the linked specification, Jira issue, merge request, and bug review."
        if page == "qa"
        else "Track, monitor and manage your AI engineering workflow."
        if page == "agents"
        else "Specifications and PRDs, with a linked Jira ID for tracking. Open a specification to see its details, comments, proposed fixes, and every stored version."
        if page == "specifications"
        else "Jobs and tasks, with the linked specification, Jira issue, and merge request."
        if page == "jobs"
        else "Approve a waiting specification or PRD, or send a comment as a change request. The next specification step starts only after a person approves."
        if page == "approvals"
        else "Stored workspace records for the selected filters."
    )
    body = f"""
    <header class="top home-top">
      <div>
        <p class="kicker">FORGE Workspace</p>
        <h1>{html.escape("Agent Orchestration" if page == "agents" else title)}</h1>
        <p class="muted">{html.escape(intro)}</p>
      </div>
    </header>
    {_filters() if page != "agents" else _filters().replace('<form id="filters" class="filters">', '<form id="filters" class="filters" hidden>')}
    {"<section id='health' hidden><h2>Project health</h2></section>" if page == "projects" else ""}
    <section id="results" hidden></section>
    {"<section id='spec-history' class='table-card' hidden></section>" if page == "specifications" else ""}
    {"<aside id='spec-side' class='spec-side' hidden><div class='spec-side-head'><h2>PRD</h2><div class='spec-side-actions'><a id='spec-side-open' href='#' target='_blank' rel='noopener' hidden>Open in new tab</a><button type='button' id='spec-side-close' class='secondary'>Close</button></div></div><div id='spec-side-body'></div></aside>" if page in {"approvals", "agents"} else ""}
    {"<div id='command-confirm' class='modal' hidden><div class='modal-card'><h2>Cancel this run?</h2><p>This stops the queued or running request. This cannot be undone.</p><div class='modal-actions'><button type='button' class='secondary' id='command-confirm-no'>Keep running</button><button type='button' id='command-confirm-yes'>Cancel run</button></div></div></div>" if page == "agents" else ""}
    """
    script = _filter_script(f"""
      if (!window.workspaceReady) {{
        const incoming = new URLSearchParams(window.location.search);
        const form = document.getElementById('filters');
        if (incoming.get('workspace_id')) form.workspace_id.value = incoming.get('workspace_id');
        if (incoming.get('project_id')) form.project_id.value = incoming.get('project_id');
      }}
      const overview = await fetch('/api/workspace/overview?' + queryString());
      if (overview.status === 401) {{ window.location = '/workspace'; return; }}
      const meta = await overview.json();
      if (!overview.ok) {{
        status.hidden = true;
        error.hidden = false;
        error.textContent = meta.error || 'Workspace filters could not be loaded.';
        return;
      }}
      fillFilters(meta);
      if ('{page}' === 'projects') {{
        const health = document.getElementById('health');
        health.hidden = false;
        health.innerHTML = '<h2>Project health</h2><p class="muted">' + escapeHtml(meta.notes.project) + ' ' + escapeHtml(meta.notes.overdue) + '</p>' +
          ((meta.project_health || []).length
            ? '<div class="project-grid">' + meta.project_health.map((row) =>
                `<a class="project-card" href="${{escapeHtml(row.href)}}"><strong>${{escapeHtml(row.name)}}</strong><span>${{escapeHtml(row.status)}}</span><small>Progress ${{row.progress == null ? 'Not recorded' : escapeHtml(row.progress) + '%'}}</small><i class="meter"><b style="width:${{row.progress || 0}}%"></b></i><small>Active ${{escapeHtml(row.in_progress)}} · Blockers ${{escapeHtml(row.blockers)}} · Overdue not recorded</small></a>`
              ).join('') + '</div>'
            : '<p class="muted">No projects are available in this workspace.</p>');
      }}
      if ('{page}' === 'agents') {{
        const results = document.getElementById('results');
        const permissions = meta.permissions || {{}};
        const workflow = meta.workflow || {{label: 'Requirements → Planning → Development → Review → QA → Reporting', stages: [], handover: {{active: false}}}};
        const handover = workflow.handover || {{active: false, current: '', next: '', line: ''}};
        const live = meta.live_execution || {{}};
        const board = meta.request_board || {{status: 'idle', current: null, live: [], queued: [], completed: []}};
        const selected = window.commandSelected || workflow.current_stage || ((meta.agents || [])[0] || {{}}).agent_key || '';
        window.commandSelected = selected;
        const selectedAgent = (meta.agents || []).find((agent) => agent.agent_key === selected) || (meta.agents || [])[0] || {{}};
        const selectedOutput = (meta.agent_outputs || []).find((item) => item.agent_key === selected) || {{}};
        const recorded = (value) => (value == null || value === '' ? 'Not recorded' : value);
        const linkList = (links) => {{
          const items = [];
          if (links && links.prd) items.push(`<a href="${{escapeHtml(links.prd)}}" target="_blank" rel="noopener">PRD</a>`);
          if (links && links.jira_id) items.push(links.jira ? `<a href="${{escapeHtml(links.jira)}}" target="_blank" rel="noopener">${{escapeHtml(links.jira_id)}}</a>` : escapeHtml(links.jira_id));
          (links && links.mr || []).forEach((href, index) => items.push(`<a href="${{escapeHtml(href)}}" target="_blank" rel="noopener">Merge request ${{index + 1}}</a>`));
          if (links && links.report) items.push(`<a href="${{escapeHtml(links.report)}}" target="_blank" rel="noopener">QA report</a>`);
          if (links && links.run) items.push(`<a href="${{escapeHtml(links.run)}}" target="_blank" rel="noopener">Open run</a>`);
          return items.length ? items.join('') : 'Not recorded';
        }};
        const requestRows = (rows, empty) => (rows || []).length
          ? `<div class="request-board-list">${{(rows || []).map((row) => `
              <article class="request-board-row">
                <div>
                  <strong>${{escapeHtml(row.public_id || 'Request')}}</strong>
                  <small>Project ${{escapeHtml(recorded(row.project))}} · ${{escapeHtml(recorded(row.source))}}</small>
                  <small>Progress ${{escapeHtml(recorded(row.progress))}}</small>
                  <small>${{escapeHtml(row.workflow_step || 'Step not recorded')}} · ${{escapeHtml(row.workflow_agent || 'Agent not recorded')}} · ${{escapeHtml(row.workflow_status || row.status || 'Not recorded')}}</small>
                  ${{row.step && row.step !== 'Not recorded' ? `<small>${{escapeHtml(row.step)}}</small>` : ''}}
                </div>
                ${{statusTag(row.status)}}
                ${{row.href ? `<a href="${{escapeHtml(row.href)}}" target="_blank" rel="noopener">Open</a>` : ''}}
              </article>`).join('')}}</div>`
          : `<p class="muted">${{empty}}</p>`;
        const current = board.current;
        const recentRows = [...(board.completed || []), ...(board.queued || [])];
        const recent = recentRows.sort((left, right) => String(right.finished_at || right.started_at || right.created_at || '').localeCompare(String(left.finished_at || left.started_at || left.created_at || '')))[0] || null;
        const focus = current || recent;
        const taskRunning = (board.live || []).some((row) => ['running', 'testing', 'auto', 'tickets', 'code', 'offer_qa'].includes(row.status));
        const waitingRow = (board.queued || []).find((row) => row.open_stage) || null;
        const queuedRow = (board.queued || [])[0] || null;
        const stageLabel = ((workflow.stages || []).find((stage) => stage.current) || {{}}).label || 'Not recorded';
        let railText = 'No request is running';
        if (taskRunning && (board.live || [])[0]) {{
          const liveRow = (board.live || [])[0];
          railText = 'Current stage: ' + (liveRow.workflow_step || stageLabel) + ' · ' + (liveRow.public_id || 'Request') + ' · ' + (liveRow.workflow_status || liveRow.status || 'running');
        }} else if (waitingRow) {{
          railText = 'Waiting: ' + (waitingRow.workflow_step || 'Step not recorded') + ' · ' + (waitingRow.public_id || 'Request') + ' · ' + (waitingRow.workflow_status || waitingRow.status || 'waiting');
        }} else if (queuedRow) {{
          railText = 'Queued: ' + (queuedRow.workflow_step || 'Step not recorded') + ' · ' + (queuedRow.public_id || 'Request') + ' · ' + (queuedRow.workflow_status || queuedRow.status || 'queued');
        }}
        const lanes = workflow.lanes || [];
        const runningLanes = lanes.filter((lane) => lane.running);
        const showLanes = runningLanes.length > 1;
        const laneFlow = (lane) => `<article class="orch-lane${{lane.running ? ' is-running' : ''}}">
          <div class="orch-lane-head">
            <div>
              <strong>${{escapeHtml(lane.title || lane.task_id || 'Request')}}</strong>
              <small>${{escapeHtml(lane.source || 'Source not recorded')}} · ${{escapeHtml(lane.workflow_step || 'Step not recorded')}} · ${{escapeHtml(lane.agent || 'Agent not recorded')}}</small>
            </div>
            ${{statusTag(lane.status)}}
          </div>
          <div class="live-progress${{lane.running ? ' running' : ''}}">
            <i class="meter"><b style="width:${{lane.percent == null ? 0 : lane.percent}}%"></b></i>
            <span>${{lane.percent == null ? 'Progress not recorded' : escapeHtml(lane.progress)}}</span>
          </div>
          <div class="orch-flow${{lane.running ? ' is-running' : ''}}">${{(lane.stages || []).map((stage) => {{
            const liveClass = lane.running && stage.current && stage.status === 'active' ? ' is-live' : '';
            const mark = stage.current && stage.status === 'active' ? '<small class="orch-now">Now</small>' : '';
            return `<button type="button" class="orch-node ${{escapeHtml(stage.status)}}${{stage.current ? ' current' : ''}}${{stage.key === selected ? ' selected' : ''}}${{liveClass}}" data-select-agent="${{escapeHtml(stage.key)}}">
              <i class="orch-planet ${{escapeHtml(stage.key)}}"></i>
              <strong>${{escapeHtml(stage.display_name)}}</strong>
              <small>${{escapeHtml(stage.label)}}</small>
              <span class="orch-state ${{escapeHtml(stage.status)}}">${{escapeHtml(stageWord(stage))}}</span>
              ${{mark}}
            </button>`;
          }}).join('')}}</div>
        </article>`;
        const laneProgress = (lane) => `<article class="orch-lane${{lane.running ? ' is-running' : ''}}">
          <p class="live-board-request"><small>${{lane.kind === 'queued' ? 'Queued' : 'Request'}}</small><strong>${{escapeHtml(lane.title || lane.task_id)}}</strong></p>
          <p class="muted">${{escapeHtml(lane.source || 'Source not recorded')}} · ${{escapeHtml(lane.agent || 'Agent not recorded')}} · ${{escapeHtml(lane.workflow_step || 'Step not recorded')}}</p>
          <div class="live-progress${{lane.running ? ' running' : ''}}">
            <i class="meter"><b style="width:${{lane.percent == null ? 0 : lane.percent}}%"></b></i>
            <span>${{lane.percent == null ? 'Progress not recorded' : escapeHtml(lane.progress)}}</span>
          </div>
          <p class="live-step">${{lane.step && lane.step !== 'Not recorded' ? escapeHtml(lane.step) : 'Current step not recorded'}}</p>
          ${{lane.href ? `<a href="${{escapeHtml(lane.href)}}" target="_blank" rel="noopener">Open</a>` : ''}}
        </article>`;
        const ago = (value) => {{
          if (value == null || value === '') return 'Not recorded';
          const raw = String(value);
          const slack = raw.match(/^(\\d{{10}})(?:\\.\\d+)?$/);
          const date = slack ? new Date(Number(slack[1]) * 1000) : new Date(raw);
          if (Number.isNaN(date.getTime())) return 'Not recorded';
          const mins = Math.max(0, Math.round((Date.now() - date.getTime()) / 60000));
          if (mins < 1) return 'Just now';
          if (mins < 60) return mins + 'm ago';
          const hours = Math.round(mins / 60);
          if (hours < 48) return hours + 'h ago';
          return Math.round(hours / 24) + 'd ago';
        }};
        const stageWord = (stage) => {{
          if (stage.status === 'failed') return 'Failed';
          if (stage.status === 'active') return 'Running';
          if (stage.status === 'waiting') return 'Waiting';
          if (stage.status === 'not_applicable') return 'Not in this request';
          if (stage.status === 'completed' || stage.completed) return 'Completed';
          return 'Pending';
        }};
        const agentWord = (state) => state === 'active' ? 'Running' : (state === 'waiting' ? 'Waiting' : (state === 'failed' ? 'Failed' : 'Idle'));
        const fingerprint = JSON.stringify({{
          selected,
          agents: (meta.agents || []).map((agent) => {{
            const task = Object.assign({{}}, agent.current_task || {{}});
            delete task.duration;
            return Object.assign({{}}, agent, {{duration: undefined, current_task: task}});
          }}),
          workflow: meta.workflow,
          stage_queues: meta.stage_queues,
          board: meta.request_board,
          kpis: meta.kpis,
          approvals: meta.approvals,
          activity: meta.activity,
          health: meta.project_health,
          attention: meta.needs_attention,
          permissions: meta.permissions,
        }});
        if (window.workspaceReady && window.commandFingerprint === fingerprint && results.innerHTML) {{
          (meta.agents || []).forEach((agent) => {{
            const label = results.querySelector(`[data-agent-duration="${{agent.agent_key}}"]`);
            if (label) label.textContent = 'Duration ' + recorded(agent.duration);
          }});
          status.hidden = true;
          return;
        }}
        window.commandFingerprint = fingerprint;
        const scrollY = window.scrollY;
        const comments = {{}};
        results.querySelectorAll('[data-review-comment]').forEach((field) => {{
          comments[field.dataset.reviewComment] = field.value;
        }});
        const active = document.activeElement;
        const activeComment = active && active.dataset ? active.dataset.reviewComment : '';
        results.hidden = false;
        results.className = 'command-centre';
        const kpis = meta.kpis || {{}};
        const kpiLinks = meta.kpi_links || {{}};
        results.innerHTML = `
          <div class="orch-kpis">
            ${{[
              ['Total requests', kpis.total_requests, kpiLinks.total_requests, ''],
              ['Completed', kpis.completed, kpiLinks.completed, 'passed'],
              ['In progress', kpis.in_progress, kpiLinks.in_progress, 'running'],
              ['Failed', kpis.failed, kpiLinks.failed, 'failed'],
              ['Awaiting approval', kpis.awaiting_approval, kpiLinks.awaiting_approval, 'waiting'],
            ].map(([label, value, href, tone]) =>
              `<a class="orch-kpi ${{tone}}" href="${{escapeHtml(href || '/workspace/requests')}}"><span>${{escapeHtml(label)}}</span><strong>${{escapeHtml(value == null ? 0 : value)}}</strong></a>`
            ).join('')}}
          </div>
          <div class="orch-main">
            <section class="command-panel orch-workflow">
              <div class="live-board-head">
                <h3>AI Agent Workflow</h3>
                <div class="orch-legend"><span class="passed">Completed</span><span class="running">Running</span><span class="waiting">Waiting</span><span class="failed">Failed</span></div>
              </div>
              ${{(meta.stage_queues || []).length ? `<div class="orch-queues">${{(meta.stage_queues || []).map((queue) => `<article class="orch-queue"><strong>${{escapeHtml(queue.agent)}} · ${{escapeHtml(queue.label)}}</strong><small>Workers ${{escapeHtml(queue.workers)}} · Queue ${{escapeHtml(queue.queue_depth)}}</small><small>Running ${{escapeHtml((queue.running || []).join(', ') || 'none')}}</small><small>Waiting ${{escapeHtml((queue.waiting || []).join(', ') || 'none')}}</small><small>Queued ${{escapeHtml((queue.queued || []).join(', ') || 'none')}}</small></article>`).join('')}}</div>` : ''}}
              ${{showLanes ? `<p class="orch-handover">${{escapeHtml((meta.agents || []).filter((agent) => agent.occupied).map((agent) => agent.display_name + ' · ' + (agent.state === 'active' ? 'Running' : agent.state === 'waiting' ? 'Waiting' : agent.state) + ' · ' + (agent.occupied_tasks || []).join(', ')).join(' | ') || 'No agent is occupied.')}}</p><div class="orch-lanes">${{runningLanes.map(laneFlow).join('')}}</div>` : `
              <div class="orch-flow${{taskRunning ? ' is-running' : ''}}">${{(workflow.stages || []).map((stage) => {{
                const agent = (meta.agents || []).find((item) => item.agent_key === stage.key) || {{}};
                const liveClass = taskRunning && stage.current && stage.status === 'active' ? ' is-live' : '';
                const nextClass = handover.active && stage.key === handover.next ? ' is-next' : '';
                const mark = stage.current && stage.status === 'active'
                  ? '<small class="orch-now">Now</small>'
                  : (handover.active && stage.key === handover.next ? '<small class="orch-next">Next</small>' : '');
                return `<button type="button" class="orch-node ${{escapeHtml(stage.status)}}${{stage.current ? ' current' : ''}}${{stage.key === selected ? ' selected' : ''}}${{liveClass}}${{nextClass}}" data-select-agent="${{escapeHtml(stage.key)}}">
                  <i class="orch-planet ${{escapeHtml(stage.key)}}"></i>
                  <strong>${{escapeHtml(stage.display_name)}}</strong>
                  <small>${{escapeHtml(stage.label)}}</small>
                  <span class="orch-state ${{escapeHtml(stage.status)}}">${{escapeHtml(stageWord(stage))}}</span>
                  ${{mark}}
                  <small>${{escapeHtml(ago(stage.when))}}</small>
                </button>`;
              }}).join('')}}</div>
              ${{handover.active ? `<p class="orch-handover">${{escapeHtml(handover.line)}}</p>` : ''}}
              <div class="orch-rail">${{(workflow.stages || []).map((stage) =>
                `<i class="${{stage.current ? 'current' : escapeHtml(stage.status)}}"></i>`
              ).join('')}}<em>${{escapeHtml(railText)}}</em></div>`}}
            </section>
            <section class="command-panel live-board${{taskRunning ? ' is-running' : ''}}">
              <div class="live-board-head">
                <h3>Live execution</h3>
                ${{statusTag(focus ? focus.status : 'idle')}}
              </div>
              ${{showLanes ? `<div class="orch-lanes">${{runningLanes.map(laneProgress).join('')}}</div>` : (focus ? `
                <p class="live-board-request"><small>Request</small><strong>${{escapeHtml(focus.public_id)}}</strong></p>
                <p class="muted">Project ${{escapeHtml(recorded(focus.project))}} · ${{escapeHtml(recorded(focus.source))}}</p>
                <p class="muted">Started ${{escapeHtml(ago(focus.started_at || focus.created_at))}}</p>
                <div class="live-progress${{focus.status === 'running' ? ' running' : ''}}">
                  <i class="meter"><b style="width:${{focus.percent == null ? 0 : focus.percent}}%"></b></i>
                  <span>${{focus.percent == null ? 'Progress not recorded' : escapeHtml(focus.progress)}}</span>
                </div>
                <p class="live-step">${{focus.step && focus.step !== 'Not recorded' ? escapeHtml(focus.step) : 'Current step not recorded'}}</p>
                <ol class="live-stages">${{((focus.workflow_stages && focus.workflow_stages.length) ? focus.workflow_stages : (focus.stages || [])).map((stage) => `
                  <li class="${{escapeHtml(stage.status || stage.state || 'pending')}}${{stage.current && (stage.status === 'active' || stage.state === 'current') ? ' current' : ''}}">
                    <strong>${{escapeHtml(stage.label)}}${{stage.detail ? ' · ' + escapeHtml(stage.detail) : ''}}</strong>
                    <small>${{escapeHtml(stageWord(stage))}}</small>
                  </li>`).join('')}}</ol>
                <div class="command-actions">
                  ${{focus.href ? `<a href="${{escapeHtml(focus.href)}}" target="_blank" rel="noopener">View execution logs</a>` : ''}}
                  ${{permissions.can_cancel && current && current.can_cancel && current.public_id ? `<button type="button" id="command-cancel">Cancel run</button>` : ''}}
                </div>
              ` : '<p class="muted">No request is stored for these filters.</p>')}}
            </section>
          </div>
          <div class="orch-requests">
            <section class="command-panel">
              <h3>Live</h3>
              ${{requestRows((board.live || []).slice(0, 4), 'No request is running.')}}
            </section>
            <section class="command-panel">
              <h3>In queue</h3>
              ${{requestRows((board.queued || []).slice(0, 4), 'No request is in the queue.')}}
            </section>
            <section class="command-panel">
              <h3>Completed</h3>
              ${{requestRows((board.completed || []).slice(0, 4), 'No finished request is stored.')}}
            </section>
          </div>
          <div class="orch-mid">
            <section class="command-panel">
              <div class="live-board-head"><h3>Agent Status</h3><a href="/workspace/settings">Agent settings</a></div>
              <div class="orch-status">${{(meta.agents || []).map((agent) => {{
                const done = Number(agent.completed || 0) + Number(agent.failed || 0);
                const rate = done ? Math.round((Number(agent.completed || 0) / done) * 100) + '%' : 'Not recorded';
                return `<button type="button" class="orch-status-card ${{escapeHtml(agent.state)}}${{agent.agent_key === selected ? ' selected' : ''}}" data-select-agent="${{escapeHtml(agent.agent_key)}}">
                  <strong>${{escapeHtml(agent.display_name)}}</strong>
                  <small>${{escapeHtml(agent.responsibility || agent.agent_key)}}</small>
                  <span class="orch-state ${{escapeHtml(agent.state)}}">${{escapeHtml(agentWord(agent.state))}}</span>
                  <small>${{agent.occupied ? 'Occupied by ' + escapeHtml((agent.occupied_tasks || []).join(', ')) : 'No task occupying this agent'}}</small>
                  <small>${{escapeHtml(done)}} runs | ${{escapeHtml(rate)}}</small>
                  <small>${{escapeHtml(agent.model || 'Model not recorded')}}</small>
                  <small data-agent-duration="${{escapeHtml(agent.agent_key)}}">Duration ${{escapeHtml(recorded(agent.duration))}}</small>
                </button>`;
              }}).join('')}}</div>
            </section>
            <section class="command-panel">
              <div class="live-board-head"><h3>Pending Approvals</h3><a href="/workspace/approvals">View All</a></div>
              ${{(meta.approvals || []).length ? (meta.approvals || []).slice(0, 5).map((row) =>
                `<article class="orch-approval"><div><strong>${{escapeHtml(row.title)}}</strong><small>${{escapeHtml(row.status || row.kind || 'Work')}} · ${{escapeHtml(row.source_label || row.source || 'Source not recorded')}} · ${{row.updated_at ? ago(row.updated_at) : 'Not recorded'}}</small></div><a href="/workspace/approvals">Review</a></article>`
              ).join('') : '<p class="muted">No work is waiting for a human decision.</p>'}}
            </section>
          </div>
          <div class="orch-bottom">
            <section class="command-panel">
              <div class="live-board-head"><h3>Project Health</h3><a href="/workspace/projects">View All</a></div>
              ${{(meta.project_health || []).length ? (meta.project_health || []).slice(0, 4).map((row) =>
                `<a class="orch-health" href="${{escapeHtml(row.href || '/workspace/projects')}}"><strong>${{escapeHtml(row.name)}}</strong><i class="meter"><b style="width:${{row.progress || 0}}%"></b></i><span>${{row.progress == null ? 'Not recorded' : escapeHtml(row.progress) + '%'}}</span><small>${{escapeHtml(row.status)}} · Active ${{escapeHtml(row.in_progress || 0)}}</small></a>`
              ).join('') : '<p class="muted">No projects are available in this workspace.</p>'}}
            </section>
            <section class="command-panel">
              <div class="live-board-head"><h3>Needs Attention</h3><a href="/workspace/requests?status=failed">View All</a></div>
              ${{(meta.needs_attention || []).length ? (meta.needs_attention || []).slice(0, 4).map((item) =>
                `<article class="orch-attention"><strong>${{escapeHtml(item.title)}}</strong><small>${{escapeHtml(item.reason || 'Failure reason not recorded.')}}</small>${{item.href ? `<a href="${{escapeHtml(item.href)}}">View</a>` : ''}}</article>`
              ).join('') : '<p class="muted">Nothing needs attention for these filters.</p>'}}
            </section>
          </div>`;
        results.querySelectorAll('[data-select-agent]').forEach((button) => {{
          button.addEventListener('click', () => {{
            window.commandSelected = button.dataset.selectAgent;
            load();
          }});
        }});
        results.querySelectorAll('[data-review-approve], [data-review-change], [data-review-reviewed]').forEach((button) => {{
          button.addEventListener('click', async () => {{
            const specId = button.dataset.reviewApprove || button.dataset.reviewChange || button.dataset.reviewReviewed;
            const comment = (results.querySelector(`[data-review-comment="${{specId}}"]`) || {{}}).value || '';
            const note = results.querySelector(`[data-review-note="${{specId}}"]`);
            const decision = button.dataset.reviewReviewed ? 'reviewed' : (button.dataset.reviewApprove ? 'approve' : 'change');
            const response = await fetch('/api/workspace/specifications/' + specId + '/review', {{
              method: 'POST',
              headers: {{'Content-Type': 'application/json'}},
              body: JSON.stringify({{decision, comment}}),
            }});
            const body = await response.json();
            if (note) {{
              note.hidden = false;
              note.textContent = response.ok
                ? (decision === 'reviewed' ? 'PRD marked as reviewed. Approve can now mark it approved for development.' : (decision === 'approve' ? 'Approved. The next specification step can start.' : 'Change request saved. The PRD was revised and is waiting for approval.'))
                : (body.error || 'The review could not be saved.');
            }}
            if (response.ok) load();
          }});
        }});
        const side = document.getElementById('spec-side');
        const sideBody = document.getElementById('spec-side-body');
        const closeSide = document.getElementById('spec-side-close');
        const openSide = document.getElementById('spec-side-open');
        if (closeSide && side) closeSide.onclick = () => {{ side.hidden = true; }};
        results.querySelectorAll('[data-view-spec]').forEach((button) => {{
          button.addEventListener('click', async () => {{
            if (!side || !sideBody) return;
            side.hidden = false;
            sideBody.innerHTML = '<p class="muted spec-side-note">Loading the PRD.</p>';
            const response = await fetch('/api/workspace/specifications/' + button.dataset.viewSpec);
            const data = await response.json();
            if (!response.ok) {{
              sideBody.innerHTML = '<p class="muted spec-side-note">' + escapeHtml(data.error || 'The PRD could not be loaded.') + '</p>';
              return;
            }}
            const href = String(data.prd_href || '');
            if (!href) {{
              sideBody.innerHTML = '<p class="muted spec-side-note">PRD not recorded.</p>';
              return;
            }}
            if (openSide) {{
              openSide.hidden = false;
              openSide.href = href;
            }}
            sideBody.innerHTML = '<iframe class="spec-prd" title="PRD" src="' + escapeHtml(href) + '"></iframe>';
          }});
        }});
        const cancelButton = document.getElementById('command-cancel');
        const confirmBox = document.getElementById('command-confirm');
        if (cancelButton && confirmBox) {{
          cancelButton.onclick = () => {{ confirmBox.hidden = false; }};
          document.getElementById('command-confirm-no').onclick = () => {{ confirmBox.hidden = true; }};
          document.getElementById('command-confirm-yes').onclick = async () => {{
            confirmBox.hidden = true;
            const response = await fetch('/api/workspace/requests/' + encodeURIComponent((board.current || {{}}).public_id || '') + '/cancel', {{method: 'POST'}});
            const body = await response.json();
            if (!response.ok) {{
              error.hidden = false;
              error.textContent = body.error || 'The run could not be cancelled.';
              return;
            }}
            load();
          }};
        }}
        Object.keys(comments).forEach((specId) => {{
          const field = results.querySelector(`[data-review-comment="${{specId}}"]`);
          if (field) field.value = comments[specId];
        }});
        if (activeComment) {{
          const field = results.querySelector(`[data-review-comment="${{activeComment}}"]`);
          if (field) field.focus();
        }}
        window.scrollTo(0, scrollY);
        status.hidden = true;
        return;
      }}
      const incoming = new URLSearchParams(window.location.search);
      const form = document.getElementById('filters');
      if (incoming.get('workspace_id')) form.workspace_id.value = incoming.get('workspace_id');
      if (incoming.get('project_id')) form.project_id.value = incoming.get('project_id');
      const qualityTabs = [
        ['qa', 'QA & Testing'],
        ['bugs', 'Bugs'],
        ['support', 'Support cases'],
      ];
      let currentKind = '{kind}';
      let currentPage = 1;
      if ('{page}' === 'qa') {{
        const tab = new URLSearchParams(window.location.search).get('tab');
        if (tab === 'bugs' || tab === 'support') currentKind = tab;
      }}
      function pager(data) {{
        const page = data.page || 1;
        const pages = data.pages || 1;
        const total = data.total || 0;
        const size = data.page_size || 15;
        if (total <= size) return '';
        const start = total ? ((page - 1) * size) + 1 : 0;
        const end = Math.min(page * size, total);
        const numbers = Array.from({{length: pages}}, (_, index) => index + 1).map((number) =>
          `<button type="button" data-page="${{number}}" class="${{number === page ? 'active' : ''}}">${{number}}</button>`
        ).join('');
        return `<nav class="pager" aria-label="Pages"><span class="muted">Showing ${{start}}–${{end}} of ${{total}}</span>` +
          `<button type="button" data-page="${{page - 1}}" ${{page <= 1 ? 'disabled' : ''}} aria-label="Previous page">‹</button>` +
          numbers +
          `<button type="button" data-page="${{page + 1}}" ${{page >= pages ? 'disabled' : ''}} aria-label="Next page">›</button>` +
          `<button type="button" data-page="${{pages}}" ${{page >= pages ? 'disabled' : ''}} aria-label="Last page">»</button></nav>`;
      }}
      function recordTable(rows) {{
        return '<table><thead><tr><th>Record</th><th>Status</th><th>Source</th><th>Requester</th><th>Created</th><th>Action</th></tr></thead><tbody>' +
          rows.map((row) => {{
            const title = row.public_id || row.brief || row.ticket || row.problem || row.platform || row.name || ('#' + row.id);
            const href = row.report_url || (row.public_id ? '/r/' + row.public_id : (row.prd_page_id ? '/prd/' + row.prd_page_id : ''));
            const action = href ? `<a href="${{escapeHtml(href)}}">Open</a>` : '';
            return `<tr><td>${{escapeHtml(title)}}</td><td>${{statusTag(row.status)}}</td><td>${{escapeHtml(row.source_label || 'Source not recorded')}}</td><td>${{escapeHtml(row.requester_label || 'Not recorded')}}</td><td>${{formatWhen(row.created_at)}}</td><td>${{action}}</td></tr>`;
          }}).join('') + '</tbody></table>';
      }}
      function specificationTable(rows) {{
        return '<table><thead><tr><th>Record</th><th>Jira ID</th><th>Start</th><th>Completed</th><th>Versions</th><th>Status</th><th>Source</th><th>Requester</th><th>Action</th></tr></thead><tbody>' +
          rows.map((row) => {{
            const title = row.brief || ('Specification ' + row.id);
            const pageId = row.prd_page_id || row.confluence_page_id;
            const href = pageId ? '/prd/' + pageId : '';
            const action = `<button type="button" class="linkish" data-spec-history="${{escapeHtml(row.id)}}">History</button>` +
              (href ? ` <a href="${{escapeHtml(href)}}">Open</a>` : '');
            const jira = row.jira_id
              ? (row.jira_url ? `<a href="${{escapeHtml(row.jira_url)}}">${{escapeHtml(row.jira_id)}}</a>` : escapeHtml(row.jira_id))
              : 'Not linked';
            const versions = row.version_count ? String(row.version_count) : 'Not recorded';
            return `<tr><td><button type="button" class="linkish" data-spec-history="${{escapeHtml(row.id)}}">${{escapeHtml(title)}}</button></td><td><div class="jira-link"><span>${{jira}}</span><input data-jira-id="${{escapeHtml(row.id)}}" maxlength="32" placeholder="SHP-13" value="${{escapeHtml(row.jira_id || '')}}"><button type="button" data-link-jira="${{escapeHtml(row.id)}}" disabled>Link</button></div></td><td>${{formatWhen(row.started_at || row.created_at)}}</td><td>${{row.completed_at ? formatWhen(row.completed_at) : 'Not recorded'}}</td><td>${{escapeHtml(versions)}}</td><td>${{statusTag(row.status)}}</td><td>${{escapeHtml(row.source_label || 'Source not recorded')}}</td><td>${{escapeHtml(row.requester_label || 'Name not recorded')}}</td><td>${{action}}</td></tr>`;
          }}).join('') + '</tbody></table>';
      }}
      function jobTable(rows) {{
        return '<table><thead><tr><th>Record</th><th>Specification</th><th>PRD</th><th>Jira issue</th><th>MR</th><th>Status</th><th>Source</th><th>Requester</th><th>Created</th><th>Action</th></tr></thead><tbody>' +
          rows.map((row) => {{
            const title = row.public_id || ('Job ' + row.id);
            const spec = row.specification
              ? `<a href="/workspace/specifications">${{escapeHtml(row.specification)}}</a>`
              : 'Not linked';
            const prd = row.prd_href ? `<a href="${{escapeHtml(row.prd_href)}}">Open</a>` : 'Not linked';
            const jira = row.jira_id
              ? (row.jira_url ? `<a href="${{escapeHtml(row.jira_url)}}">${{escapeHtml(row.jira_id)}}</a>` : escapeHtml(row.jira_id))
              : 'Not linked';
            const mrs = (row.mr_urls || []).map((url) => {{
              const label = url.split('/').filter(Boolean).pop() || 'MR';
              return `<a href="${{escapeHtml(url)}}">MR ${{escapeHtml(label)}}</a>`;
            }}).join('<br>');
            const action = row.report_url ? `<a href="${{escapeHtml(row.report_url)}}">Open</a>` : (row.public_id ? `<a href="/r/${{escapeHtml(row.public_id)}}">Open</a>` : '');
            return `<tr><td>${{escapeHtml(title)}}</td><td>${{spec}}</td><td>${{prd}}</td><td>${{jira}}</td><td>${{mrs || 'Not linked'}}</td><td>${{statusTag(row.status)}}</td><td>${{escapeHtml(row.source_label || 'Source not recorded')}}</td><td>${{escapeHtml(row.requester_label || 'Not recorded')}}</td><td>${{formatWhen(row.created_at)}}</td><td>${{action}}</td></tr>`;
          }}).join('') + '</tbody></table>';
      }}
      function bugTable(rows) {{
        return '<table><thead><tr><th>Bug</th><th>Specification</th><th>PRD</th><th>Jira issue</th><th>Bug Jira ID</th><th>MR</th><th>Review</th><th>Reviewed by</th><th>Status</th><th>Action</th></tr></thead><tbody>' +
          rows.map((row) => {{
            const title = row.bug_jira_id || row.public_id || ('Bug ' + row.id);
            const spec = row.specification
              ? `<a href="/workspace/specifications">${{escapeHtml(row.specification)}}</a>`
              : 'Not linked';
            const prd = row.prd_href ? `<a href="${{escapeHtml(row.prd_href)}}">Open</a>` : 'Not linked';
            const jira = row.jira_id
              ? (row.jira_url ? `<a href="${{escapeHtml(row.jira_url)}}">${{escapeHtml(row.jira_id)}}</a>` : escapeHtml(row.jira_id))
              : 'Not linked';
            const bugJira = row.bug_jira_id
              ? (row.bug_jira_url ? `<a href="${{escapeHtml(row.bug_jira_url)}}">${{escapeHtml(row.bug_jira_id)}}</a>` : escapeHtml(row.bug_jira_id))
              : 'Not linked';
            const mrs = (row.mr_urls || []).map((url) => {{
              const label = url.split('/').filter(Boolean).pop() || 'MR';
              return `<a href="${{escapeHtml(url)}}">MR ${{escapeHtml(label)}}</a>`;
            }}).join('<br>');
            const review = row.review_decision ? row.review_decision.replaceAll('_', ' ') : 'Not recorded';
            const reviewer = row.reviewed_by || 'Not recorded';
            const action = row.public_id ? `<a href="/r/${{escapeHtml(row.public_id)}}">Open</a>` : '';
            return `<tr><td>${{escapeHtml(title)}}</td><td>${{spec}}</td><td>${{prd}}</td><td>${{jira}}</td><td>${{bugJira}}</td><td>${{mrs || 'Not linked'}}</td><td>${{escapeHtml(review)}}</td><td>${{escapeHtml(reviewer)}}</td><td>${{statusTag(row.status)}}</td><td>${{action}}</td></tr>`;
          }}).join('') + '</tbody></table>';
      }}
      function supportTable(rows) {{
        return '<table><thead><tr><th>Record</th><th>Specification</th><th>PRD</th><th>Jira issue</th><th>MR</th><th>Status</th><th>Source</th><th>Requester</th><th>Created</th><th>Action</th></tr></thead><tbody>' +
          rows.map((row) => {{
            const title = row.public_id || row.problem || ('Support ' + row.id);
            const spec = row.specification
              ? `<a href="/workspace/specifications">${{escapeHtml(row.specification)}}</a>`
              : 'Not linked';
            const prd = row.prd_href ? `<a href="${{escapeHtml(row.prd_href)}}">Open</a>` : 'Not linked';
            const jira = row.jira_id
              ? (row.jira_url ? `<a href="${{escapeHtml(row.jira_url)}}">${{escapeHtml(row.jira_id)}}</a>` : escapeHtml(row.jira_id))
              : 'Not linked';
            const mrs = (row.mr_urls || []).map((url) => {{
              const label = url.split('/').filter(Boolean).pop() || 'MR';
              return `<a href="${{escapeHtml(url)}}">MR ${{escapeHtml(label)}}</a>`;
            }}).join('<br>');
            return `<tr><td>${{escapeHtml(title)}}</td><td>${{spec}}</td><td>${{prd}}</td><td>${{jira}}</td><td>${{mrs || 'Not linked'}}</td><td>${{statusTag(row.status)}}</td><td>${{escapeHtml(row.source_label || 'Source not recorded')}}</td><td>${{escapeHtml(row.requester_label || 'Name not recorded')}}</td><td>${{formatWhen(row.created_at)}}</td><td></td></tr>`;
          }}).join('') + '</tbody></table>';
      }}
      function historyTree(data) {{
        const versions = (data.history || []).map((item) => {{
          const asked = item.asked_for_change
            ? `<li>Comment from ${{escapeHtml(item.requested_by || 'Not recorded')}}: ${{escapeHtml(item.change_note || 'Not recorded')}}</li>` +
              `<li>Proposed fix: ${{escapeHtml(item.proposed_fix || 'Not recorded')}}</li>`
            : `<li>Author ${{escapeHtml(data.author || 'Not recorded')}}</li>`;
          const approved = item.approved_by
            ? `<li>Approved by ${{escapeHtml(item.approved_by)}}</li>`
            : '';
          const issued = item.issued_at ? `<li>Issued ${{formatWhen(item.issued_at)}}</li>` : '';
          const open = item.href ? `<li><a href="${{escapeHtml(item.href)}}">Open v${{escapeHtml(item.version)}}</a></li>` : '';
          return `<li><strong>Version ${{escapeHtml(item.version)}}</strong> · ${{escapeHtml(item.status || 'Status not recorded')}}<ul>${{asked}}${{approved}}${{issued}}${{open}}</ul></li>`;
        }}).join('') || '<li>No stored versions.</li>';
        const differs = data.author_differs
          ? '<li>Author and approver are different.</li>'
          : '';
        const prd = data.prd_href ? `<a href="${{escapeHtml(data.prd_href)}}">View PRD</a>` : 'Not recorded';
        const jira = data.jira_id
          ? (data.jira_url ? `<a href="${{escapeHtml(data.jira_url)}}">${{escapeHtml(data.jira_id)}}</a>` : escapeHtml(data.jira_id))
          : 'Not linked';
        return `<h2>${{escapeHtml(data.brief)}} details and revision history</h2>` +
          '<ul class="history-tree">' +
          `<li>Status ${{escapeHtml(data.status || 'Not recorded')}}</li>` +
          `<li>PRD status ${{escapeHtml(data.prd_status || 'Not recorded')}}</li>` +
          `<li>Source ${{escapeHtml(data.source || 'Source not recorded')}}</li>` +
          `<li>Jira ID ${{jira}}</li>` +
          `<li>PRD ${{prd}}</li>` +
          `<li>Start ${{data.started_at ? formatWhen(data.started_at) : 'Not recorded'}}</li>` +
          `<li>Completed ${{data.completed_at ? formatWhen(data.completed_at) : 'Not recorded'}}</li>` +
          `<li>Versions issued ${{escapeHtml(data.version_count || 0)}}</li>` +
          `<li>Author ${{escapeHtml(data.author || 'Not recorded')}}</li>` +
          `<li>Final approved by ${{escapeHtml(data.approver || 'Not recorded')}}</li>` +
          differs +
          `<li>Revised history<ul>${{versions}}</ul></li>` +
          '</ul>';
      }}
      async function showSpecHistory(specId) {{
        const panel = document.getElementById('spec-history');
        if (!panel) return;
        const response = await fetch('/api/workspace/specifications/' + specId);
        const data = await response.json();
        panel.hidden = false;
        if (!response.ok) {{
          panel.innerHTML = '<p class="muted">' + escapeHtml(data.error || 'Revision history could not be loaded.') + '</p>';
          return;
        }}
        panel.innerHTML = historyTree(data);
        panel.scrollIntoView({{behavior: 'smooth', block: 'nearest'}});
      }}
      async function fillAgentNames() {{
        const panel = document.getElementById('agent-names');
        const note = document.getElementById('agent-name-status');
        if (!panel) return;
        const response = await fetch('/api/workspace/agent-names');
        const data = await response.json();
        if (!response.ok) {{
          if (note) {{
            note.hidden = false;
            note.textContent = data.error || 'Agent settings could not be loaded.';
          }}
          return;
        }}
        const table = '<table><thead><tr><th>Task</th><th>Agent name</th><th>Planet</th><th>Provider</th><th>Model</th></tr></thead><tbody>' +
          (data.names || []).map((row) =>
            `<tr><td>${{escapeHtml(row.responsibility || row.agent_key)}}</td><td>${{escapeHtml(row.display_name || row.planet_name)}}</td><td>${{escapeHtml(row.planet_name)}}</td><td>${{escapeHtml(row.provider_name || 'Not recorded')}}</td><td>${{escapeHtml(row.model_id || 'Not recorded')}}</td></tr>`
          ).join('') + '</tbody></table>';
        panel.innerHTML = '<h2>Agent settings</h2><p class="muted">These are the saved agent names and LLM routes. Change them on the Admin AI providers page.</p>' + table;
      }}
      function renderRows(data) {{
        const results = document.getElementById('results');
        results.hidden = false;
        const rows = data.rows || [];
        const tabs = '{page}' === 'qa'
          ? '<div class="status-tabs">' + qualityTabs.map(([key, label]) =>
              `<button type="button" data-tab="${{key}}" class="${{currentKind === key ? 'active' : ''}}">${{label}}</button>`
            ).join('') + '</div>'
          : '';
        if (!rows.length) {{
          results.innerHTML = tabs + '<p class="muted">No records match these filters.</p>';
        }} else if (currentKind === 'agents') {{
          results.innerHTML = '<p class="muted">These cards count stored work for each route. Default names are planets. Open a card to see the related records and reports.</p><div class="kpi-grid">' + rows.map((agent) =>
            `<a class="kpi-card" href="${{escapeHtml(agent.detail_href || '/workspace/agents')}}"><span>${{escapeHtml(agent.display_name || agent.agent_key)}} · ${{escapeHtml(agent.agent_key)}}</span><strong>${{escapeHtml(agent.state)}}</strong><small>${{escapeHtml((agent.current_task && agent.current_task.title) || 'No current task')}}</small><small>Active ${{escapeHtml(agent.active)}} · Waiting ${{escapeHtml(agent.waiting)}} · Failed ${{escapeHtml(agent.failed)}} · Completed ${{escapeHtml(agent.completed || 0)}}</small></a>`
          ).join('') + '</div>';
        }} else if (currentKind === 'approvals') {{
          results.innerHTML = '<div class="review-list">' + rows.map((row) => {{
            const open = row.kind === 'Specification' && row.reviewable
              ? `<button type="button" class="review-open" data-view-spec="${{escapeHtml(row.id)}}">View</button>`
              : (row.href ? `<a class="review-open" href="${{escapeHtml(row.href)}}" target="_blank" rel="noopener">View</a>` : '');
            const prdLink = row.prd_status === 'APPROVED' && row.prd_href
              ? `<a class="review-open" href="${{escapeHtml(row.prd_href)}}" target="_blank" rel="noopener">PRD</a>`
              : '';
            const prdWaiting = row.kind === 'Specification' && row.reviewable && row.prd_waiting;
            const reviewed = row.prd_status === 'REVIEWED' || row.prd_status === 'APPROVED';
            const reviewedButton = prdWaiting && !reviewed
              ? `<button type="button" class="review-reviewed" data-review-reviewed="${{escapeHtml(row.id)}}">Reviewed</button>`
              : '';
            const approveDisabled = prdWaiting && !reviewed ? ' disabled' : '';
            const review = row.kind === 'Specification' && row.reviewable
              ? `<div class="review-box"><label>Comment<textarea data-review-comment="${{escapeHtml(row.id)}}" rows="3" placeholder="Write the change request"></textarea></label><div class="review-actions">${{reviewedButton}}<button type="button" data-review-approve="${{escapeHtml(row.id)}}"${{approveDisabled}}>Approve</button><button type="button" class="review-change" data-review-change="${{escapeHtml(row.id)}}">Request change</button>${{open}}${{prdLink}}</div><p class="muted" data-review-note="${{escapeHtml(row.id)}}" hidden></p></div>`
              : `<div class="review-actions">${{open}}${{prdLink}}</div>`;
            const prdState = row.prd_status ? `<span>${{escapeHtml(row.prd_status)}}</span>` : '';
            return `<article class="table-card review-card"><div class="review-head"><div><h2>${{escapeHtml(row.title)}}</h2><p class="review-meta"><span>${{escapeHtml(row.kind)}}</span>${{statusTag(row.status)}}<span>${{escapeHtml(row.requester_label || 'Name not recorded')}}</span><span>${{escapeHtml(row.source_label || 'Source not recorded')}}</span><span>${{formatWhen(row.updated_at)}}</span>${{prdState}}</p></div></div>${{review}}</article>`;
          }}).join('') + '</div>' + pager(data);
          results.querySelectorAll('[data-review-approve], [data-review-change], [data-review-reviewed]').forEach((button) => {{
            button.addEventListener('click', async () => {{
              const specId = button.dataset.reviewApprove || button.dataset.reviewChange || button.dataset.reviewReviewed;
              const comment = (results.querySelector(`[data-review-comment="${{specId}}"]`) || {{}}).value || '';
              const note = results.querySelector(`[data-review-note="${{specId}}"]`);
              const decision = button.dataset.reviewReviewed ? 'reviewed' : (button.dataset.reviewApprove ? 'approve' : 'change');
              const response = await fetch('/api/workspace/specifications/' + specId + '/review', {{
                method: 'POST',
                headers: {{'Content-Type': 'application/json'}},
                body: JSON.stringify({{decision, comment}}),
              }});
              const body = await response.json();
              if (note) {{
                note.hidden = false;
                note.textContent = response.ok
                  ? (decision === 'reviewed' ? 'PRD marked as reviewed. Approve can now mark it approved for development.' : (decision === 'approve' ? 'Approved. The next specification step can start.' : 'Change request saved. The PRD was revised and is waiting for approval.'))
                  : (body.error || 'The review could not be saved.');
              }}
              if (response.ok) loadRows();
            }});
          }});
          const side = document.getElementById('spec-side');
          const sideBody = document.getElementById('spec-side-body');
          const closeSide = document.getElementById('spec-side-close');
          const openSide = document.getElementById('spec-side-open');
          const hideOpen = () => {{
            if (!openSide) return;
            openSide.hidden = true;
            openSide.removeAttribute('href');
          }};
          if (closeSide && side) closeSide.onclick = () => {{ side.hidden = true; hideOpen(); }};
          results.querySelectorAll('[data-view-spec]').forEach((button) => {{
            button.addEventListener('click', async () => {{
              if (!side || !sideBody) return;
              side.hidden = false;
              hideOpen();
              sideBody.innerHTML = '<p class="muted spec-side-note">Loading the PRD.</p>';
              const response = await fetch('/api/workspace/specifications/' + button.dataset.viewSpec);
              const data = await response.json();
              if (!response.ok) {{
                sideBody.innerHTML = '<p class="muted spec-side-note">' + escapeHtml(data.error || 'The PRD could not be loaded.') + '</p>';
                return;
              }}
              const href = String(data.prd_href || '');
              if (!href) {{
                sideBody.innerHTML = '<p class="muted spec-side-note">PRD not recorded.</p>';
                return;
              }}
              if (openSide) {{
                openSide.hidden = false;
                openSide.href = href;
              }}
              const versions = (data.history || []).map((item) => {{
                const asked = item.asked_for_change
                  ? '<li>Comment from ' + escapeHtml(item.requested_by || 'Not recorded') + ': ' + escapeHtml(item.change_note || 'Not recorded') + '</li>' +
                    '<li>Proposed fix: ' + escapeHtml(item.proposed_fix || 'Not recorded') + '</li>'
                  : '<li>Author ' + escapeHtml(data.author || 'Not recorded') + '</li>';
                const approved = item.approved_by
                  ? '<li>Approved by ' + escapeHtml(item.approved_by) + '</li>'
                  : '';
                const issued = item.issued_at ? '<li>Issued ' + formatWhen(item.issued_at) + '</li>' : '';
                const open = item.href ? '<li><a href="' + escapeHtml(item.href) + '" target="_blank" rel="noopener">Open v' + escapeHtml(item.version) + '</a></li>' : '';
                return '<li><strong>Version ' + escapeHtml(item.version) + '</strong> · ' + escapeHtml(item.status || 'Status not recorded') + '<ul>' + asked + approved + issued + open + '</ul></li>';
              }}).join('') || '<li>No stored versions.</li>';
              sideBody.innerHTML = '<iframe class="spec-prd" title="PRD" src="' + escapeHtml(href) + '"></iframe>' +
                '<details class="spec-side-history"><summary>Version history</summary><ul class="history-tree">' + versions + '</ul></details>';
              const frame = sideBody.querySelector('.spec-prd');
              if (frame && openSide) {{
                frame.addEventListener('load', () => {{
                  try {{
                    const path = frame.contentWindow.location.pathname + frame.contentWindow.location.search;
                    if (path.indexOf('/prd/') === 0) openSide.href = path;
                  }} catch (err) {{}}
                }});
              }}
            }});
          }});
        }} else if (currentKind === 'projects' || currentKind === 'settings') {{
          const workspaceTable = '<table><thead><tr><th>Name</th><th>Status</th><th>Workspace</th></tr></thead><tbody>' +
            rows.map((row) => `<tr><td>${{escapeHtml(row.name)}}</td><td>${{escapeHtml(row.status)}}</td><td>${{escapeHtml(row.workspace_name || row.slug || '')}}</td></tr>`).join('') +
            '</tbody></table>' + pager(data);
          results.innerHTML = currentKind === 'settings'
            ? workspaceTable + '<section class="table-card" id="agent-names"><h2>Agent settings</h2><p class="muted">Loading agent settings…</p><p id="agent-name-status" class="muted" hidden></p></section>'
            : workspaceTable;
          if (currentKind === 'settings') fillAgentNames();
        }} else if (currentKind === 'specifications') {{
          results.innerHTML = specificationTable(rows) + pager(data);
          results.querySelectorAll('[data-jira-id]').forEach((input) => {{
            const button = results.querySelector(`[data-link-jira="${{input.dataset.jiraId}}"]`);
            const saved = input.value;
            const sync = () => {{ button.disabled = input.value.trim().toUpperCase() === saved; }};
            input.addEventListener('input', sync);
            sync();
          }});
          results.querySelectorAll('[data-link-jira]').forEach((button) => {{
            button.addEventListener('click', async () => {{
              const input = results.querySelector(`[data-jira-id="${{button.dataset.linkJira}}"]`);
              const response = await fetch('/api/workspace/specifications/' + button.dataset.linkJira + '/jira', {{
                method: 'PUT',
                headers: {{'Content-Type': 'application/json'}},
                body: JSON.stringify({{jira_id: input.value}}),
              }});
              const body = await response.json();
              if (!response.ok) {{
                error.hidden = false;
                error.textContent = body.error || 'The Jira ID could not be linked.';
                return;
              }}
              error.hidden = true;
              loadRows();
            }});
          }});
          results.querySelectorAll('[data-spec-history]').forEach((button) => {{
            button.addEventListener('click', () => showSpecHistory(button.dataset.specHistory));
          }});
        }} else if (currentKind === 'jobs' || currentKind === 'qa') {{
          results.innerHTML = tabs + jobTable(rows) + pager(data);
        }} else if (currentKind === 'bugs') {{
          results.innerHTML = tabs + bugTable(rows) + pager(data);
        }} else if (currentKind === 'support') {{
          results.innerHTML = tabs + supportTable(rows) + pager(data);
        }} else {{
          results.innerHTML = tabs + recordTable(rows) + pager(data);
        }}
        results.querySelectorAll('[data-page]').forEach((button) => {{
          button.addEventListener('click', () => {{
            currentPage = Number(button.dataset.page);
            loadRows();
          }});
        }});
        results.querySelectorAll('[data-tab]').forEach((button) => {{
          button.addEventListener('click', () => {{
            currentKind = button.dataset.tab;
            currentPage = 1;
            const url = new URL(window.location.href);
            if (currentKind === 'qa') url.searchParams.delete('tab');
            else url.searchParams.set('tab', currentKind);
            window.history.replaceState({{}}, '', url);
            loadRows();
          }});
        }});
      }}
      async function loadRows() {{
        const params = new URLSearchParams(queryString());
        const statusFilter = new URLSearchParams(window.location.search).get('status');
        if (statusFilter) params.set('status', statusFilter);
        params.set('kind', currentKind);
        params.set('page', String(currentPage));
        params.set('page_size', '15');
        const response = await fetch('/api/workspace/records?' + params.toString());
        const data = await response.json();
        if (!response.ok) {{
          status.hidden = true;
          error.hidden = false;
          error.textContent = data.error || 'Workspace records could not be loaded.';
          return;
        }}
        currentPage = data.page || 1;
        renderRows(data);
        status.hidden = true;
      }}
      window.loadRows = loadRows;
      await loadRows();
    """)
    if page == "agents":
        script += """
        window.clearInterval(window.workspaceTimer);
        window.workspaceTimer = window.setInterval(() => load(), 4000);
        """
    return _shell(title, body, script + _workspace_chat_script(), nav=_workspace_nav(title), aside=_workspace_chat_panel())
