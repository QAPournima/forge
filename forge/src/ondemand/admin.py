"""Admin sign-in, session checks, and the Milestone 1 overview API."""

from __future__ import annotations

import hashlib
import hmac
import html
import os
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from ondemand.migrate import DEFAULT_ORG_SLUG, DEFAULT_WORKSPACE_SLUG

COOKIE = "forge_admin_session"
SESSION_HOURS = 12
MAX_FAILURES = 5
FAILURE_WINDOW = 15 * 60
_failures: dict[str, list[float]] = {}
_failure_lock = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return f"{salt.hex()}:{digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, digest_hex = stored.split(":", 1)
    except ValueError:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), 200_000)
    return hmac.compare_digest(digest.hex(), digest_hex)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def bootstrap_admin(store, email: str | None = None, password: str | None = None) -> None:
    """Create or refresh the bootstrap administrator from the environment."""
    email = (email if email is not None else os.environ.get("FORGE_ADMIN_EMAIL", "")).strip().lower()
    password = password if password is not None else os.environ.get("FORGE_ADMIN_PASSWORD", "")
    if not email or not password:
        return
    now = _now().isoformat()
    with store._lock:
        org = store.conn.execute(
            "SELECT id FROM organisations WHERE slug = ?", (DEFAULT_ORG_SLUG,)
        ).fetchone()
        workspace = store.conn.execute(
            "SELECT id FROM workspaces WHERE organisation_id = ? AND slug = ?",
            (org["id"], DEFAULT_WORKSPACE_SLUG),
        ).fetchone()
        user = store.conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        password_hash = hash_password(password)
        if user is None:
            store.conn.execute(
                "INSERT INTO users (email, password_hash, status, created_at) VALUES (?, ?, 'active', ?)",
                (email, password_hash, now),
            )
            user = store.conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        else:
            store.conn.execute(
                "UPDATE users SET password_hash = ?, status = 'active' WHERE id = ?",
                (password_hash, user["id"]),
            )
        membership = store.conn.execute(
            """SELECT id FROM memberships
               WHERE user_id = ? AND organisation_id = ? AND workspace_id = ?""",
            (user["id"], org["id"], workspace["id"]),
        ).fetchone()
        if membership is None:
            store.conn.execute(
                """INSERT INTO memberships (user_id, organisation_id, workspace_id, role_key, created_at)
                   VALUES (?, ?, ?, 'super_admin', ?)""",
                (user["id"], org["id"], workspace["id"], now),
            )
        store.conn.commit()


def _too_many_failures(email: str) -> bool:
    now = time.time()
    with _failure_lock:
        stamps = [stamp for stamp in _failures.get(email, []) if now - stamp < FAILURE_WINDOW]
        _failures[email] = stamps
        return len(stamps) >= MAX_FAILURES


def _record_failure(email: str) -> None:
    with _failure_lock:
        _failures.setdefault(email, []).append(time.time())


def _clear_failures(email: str) -> None:
    with _failure_lock:
        _failures.pop(email, None)


def _audit(store, organisation_id, actor_user_id, action: str, target: str = "", detail: str = "") -> None:
    store.conn.execute(
        """INSERT INTO audit_events (organisation_id, actor_user_id, action, target, detail, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (organisation_id, actor_user_id, action, target, detail, _now().isoformat()),
    )


def _session_user(store, request: Request):
    token = request.cookies.get(COOKIE, "")
    if not token:
        return None
    now = _now().isoformat()
    with store._lock:
        row = store.conn.execute(
            """SELECT s.user_id, s.organisation_id, s.expires_at, u.email, u.status, m.role_key
               FROM sessions s
               JOIN users u ON u.id = s.user_id
               JOIN memberships m ON m.user_id = s.user_id AND m.organisation_id = s.organisation_id
               WHERE s.token_hash = ?""",
            (token_hash(token),),
        ).fetchone()
        if row is None or row["expires_at"] <= now or row["status"] != "active":
            return None
        return dict(row)


def _require_user(store, request: Request):
    user = _session_user(store, request)
    if user is None:
        return None, JSONResponse({"error": "Sign in required."}, status_code=401)
    return user, None


def _scope_clause(organisation_id: int, default_org_id: int) -> tuple[str, tuple]:
    if organisation_id == default_org_id:
        return "(organisation_id = ? OR organisation_id IS NULL)", (organisation_id,)
    return "organisation_id = ?", (organisation_id,)


def _count(store, sql: str, params: tuple) -> int:
    row = store.conn.execute(sql, params).fetchone()
    return int(row[0] if row else 0)


def overview_payload(store, organisation_id: int, workspace_id: int | None, project_id: int | None,
                     date_from: str, date_to: str, user_id: int | None = None,
                     role_key: str = "") -> dict:
    with store._lock:
        default_org = store.conn.execute(
            "SELECT id FROM organisations WHERE slug = ?", (DEFAULT_ORG_SLUG,)
        ).fetchone()["id"]
        org = store.conn.execute(
            "SELECT id, slug, name, status FROM organisations WHERE id = ?", (organisation_id,)
        ).fetchone()
        if org is None:
            raise KeyError("organisation")
        if workspace_id:
            workspace = store.conn.execute(
                "SELECT id FROM workspaces WHERE id = ? AND organisation_id = ?",
                (workspace_id, organisation_id),
            ).fetchone()
            if workspace is None:
                raise KeyError("workspace")
        if project_id:
            project = store.conn.execute(
                "SELECT id FROM projects WHERE id = ? AND organisation_id = ?",
                (project_id, organisation_id),
            ).fetchone()
            if project is None:
                return _empty_overview(org, workspace_id, project_id, date_from, date_to)

        clause, params = _scope_clause(organisation_id, default_org)
        extra = ""
        extra_params: list = list(params)
        if workspace_id:
            extra += " AND (workspace_id = ? OR workspace_id IS NULL)"
            extra_params.append(workspace_id)
        if date_from:
            extra += " AND created_at >= ?"
            extra_params.append(date_from)
        if date_to:
            extra += " AND created_at <= ?"
            extra_params.append(date_to + "T23:59:59")

        def scoped(table: str, where: str = "1=1") -> int:
            return _count(
                store,
                f"SELECT COUNT(*) FROM {table} WHERE {clause} AND {where}{extra}",
                tuple(extra_params),
            )

        users = _count(
            store,
            """SELECT COUNT(DISTINCT m.user_id) FROM memberships m
               WHERE m.organisation_id = ?""",
            (organisation_id,),
        )
        active_users = _count(
            store,
            """SELECT COUNT(DISTINCT m.user_id) FROM memberships m
               JOIN users u ON u.id = m.user_id
               WHERE m.organisation_id = ? AND u.status = 'active'""",
            (organisation_id,),
        )
        if role_key == "super_admin":
            organisations = _count(store, "SELECT COUNT(*) FROM organisations", ())
        elif user_id:
            organisations = _count(
                store,
                "SELECT COUNT(DISTINCT organisation_id) FROM memberships WHERE user_id = ?",
                (user_id,),
            )
        else:
            organisations = 1
        integrations = _count(
            store,
            "SELECT COUNT(*) FROM integrations WHERE organisation_id = ? AND status = 'connected'",
            (organisation_id,),
        )
        providers = _count(
            store,
            """SELECT COUNT(*) FROM integrations
               WHERE organisation_id = ? AND category = 'ai_provider' AND status = 'connected'""",
            (organisation_id,),
        )
        request_total = scoped("requests")
        request_passed = scoped("requests", "status IN ('passed', 'partially_passed')")
        request_failed = scoped("requests", "status = 'failed'")
        jobs_total = scoped("jobs")
        jobs_passed = scoped("jobs", "status = 'passed'")
        jobs_failed = scoped("jobs", "status = 'failed'")
        specs = scoped("specifications")
        developments = scoped("developments")
        support = scoped("support_cases")
        recent = store.conn.execute(
            f"""SELECT public_id, status, requester, created_at FROM requests
                WHERE {clause}{extra}
                ORDER BY id DESC LIMIT 8""",
            tuple(extra_params),
        ).fetchall()
        audits = store.conn.execute(
            """SELECT action, target, created_at FROM audit_events
               WHERE organisation_id = ? OR organisation_id IS NULL
               ORDER BY id DESC LIMIT 8""",
            (organisation_id,),
        ).fetchall()
        workspaces = store.conn.execute(
            "SELECT id, slug, name, status FROM workspaces WHERE organisation_id = ? ORDER BY id",
            (organisation_id,),
        ).fetchall()
        projects = store.conn.execute(
            "SELECT id, slug, name FROM projects WHERE organisation_id = ? ORDER BY id",
            (organisation_id,),
        ).fetchall()

    executions = jobs_total + specs + developments + support
    return {
        "organisation": dict(org),
        "filters": {
            "workspace_id": workspace_id,
            "project_id": project_id,
            "date_from": date_from,
            "date_to": date_to,
        },
        "organisations": organisations,
        "users": users,
        "active_users": active_users,
        "connected_integrations": integrations,
        "active_ai_providers": providers,
        "agent_executions": executions,
        "successful_executions": request_passed + jobs_passed,
        "failed_executions": request_failed + jobs_failed,
        "requests": request_total,
        "token_usage": None,
        "estimated_cost": None,
        "token_usage_note": "Token usage is not recorded yet.",
        "estimated_cost_note": "Estimated AI cost is not recorded yet. A later figure will be an estimate, not a bill.",
        "workflow_activity": [dict(row) for row in recent],
        "audit_events": [dict(row) for row in audits],
        "workspaces": [dict(row) for row in workspaces],
        "projects": [dict(row) for row in projects],
    }


def _empty_overview(org, workspace_id, project_id, date_from, date_to) -> dict:
    return {
        "organisation": dict(org),
        "filters": {
            "workspace_id": workspace_id,
            "project_id": project_id,
            "date_from": date_from,
            "date_to": date_to,
        },
        "organisations": 1,
        "users": 0,
        "active_users": 0,
        "connected_integrations": 0,
        "active_ai_providers": 0,
        "agent_executions": 0,
        "successful_executions": 0,
        "failed_executions": 0,
        "requests": 0,
        "token_usage": None,
        "estimated_cost": None,
        "token_usage_note": "Token usage is not recorded yet.",
        "estimated_cost_note": "Estimated AI cost is not recorded yet. A later figure will be an estimate, not a bill.",
        "workflow_activity": [],
        "audit_events": [],
        "workspaces": [],
        "projects": [],
    }


def mount_admin(app: FastAPI, service) -> None:
    store = getattr(service, "store", None)
    if store is None:
        return

    @app.get("/admin", response_class=HTMLResponse)
    def admin_page(request: Request):
        user = _session_user(store, request)
        if user is None:
            configured = bool(os.environ.get("FORGE_ADMIN_EMAIL") and os.environ.get("FORGE_ADMIN_PASSWORD"))
            with store._lock:
                has_user = store.conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None
            return HTMLResponse(_login_page(configured or has_user))
        return HTMLResponse(_dashboard_page(user["email"]))

    @app.post("/api/admin/session")
    async def create_session(request: Request):
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Send email and password as JSON."}, status_code=400)
        email = str(body.get("email") or "").strip().lower()
        password = str(body.get("password") or "")
        if not email or not password:
            return JSONResponse({"error": "Email and password are required."}, status_code=400)
        if _too_many_failures(email):
            return JSONResponse({"error": "Too many sign-in attempts. Try again later."}, status_code=429)
        with store._lock:
            user = store.conn.execute(
                "SELECT id, email, password_hash, status FROM users WHERE email = ?", (email,)
            ).fetchone()
            if user is None or user["status"] != "active" or not verify_password(password, user["password_hash"]):
                _record_failure(email)
                _audit(store, None, None, "login_failed", email)
                store.conn.commit()
                return JSONResponse({"error": "Email or password is not valid."}, status_code=401)
            membership = store.conn.execute(
                "SELECT organisation_id, role_key FROM memberships WHERE user_id = ? ORDER BY id LIMIT 1",
                (user["id"],),
            ).fetchone()
            if membership is None:
                return JSONResponse({"error": "This user has no organisation membership."}, status_code=403)
            token = secrets.token_urlsafe(32)
            expires = (_now() + timedelta(hours=SESSION_HOURS)).isoformat()
            store.conn.execute(
                """INSERT INTO sessions (token_hash, user_id, organisation_id, created_at, expires_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (token_hash(token), user["id"], membership["organisation_id"], _now().isoformat(), expires),
            )
            _audit(store, membership["organisation_id"], user["id"], "login", user["email"])
            store.conn.commit()
        _clear_failures(email)
        response = JSONResponse({"ok": True, "email": user["email"], "role": membership["role_key"]})
        response.set_cookie(
            COOKIE, token, httponly=True, samesite="lax", max_age=SESSION_HOURS * 3600, path="/",
        )
        return response

    @app.post("/api/admin/logout")
    def logout(request: Request):
        token = request.cookies.get(COOKIE, "")
        user = _session_user(store, request)
        if token:
            with store._lock:
                store.conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(token),))
                if user:
                    _audit(store, user["organisation_id"], user["user_id"], "logout", user["email"])
                store.conn.commit()
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE, path="/")
        return response

    @app.get("/api/admin/me")
    def me(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        return {
            "email": user["email"],
            "role": user["role_key"],
            "organisation_id": user["organisation_id"],
        }

    @app.get("/api/admin/organisations")
    def organisations(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        with store._lock:
            rows = store.conn.execute(
                """SELECT o.id, o.slug, o.name, o.status
                   FROM organisations o
                   JOIN memberships m ON m.organisation_id = o.id
                   WHERE m.user_id = ?
                   ORDER BY o.id""",
                (user["user_id"],),
            ).fetchall()
        return {"organisations": [dict(row) for row in rows]}

    @app.get("/api/admin/workspaces")
    def workspaces(request: Request, organisation_id: int | None = None):
        user, error = _require_user(store, request)
        if error:
            return error
        org_id = organisation_id or user["organisation_id"]
        if org_id != user["organisation_id"] and user["role_key"] != "super_admin":
            return JSONResponse({"error": "That organisation is not available."}, status_code=403)
        with store._lock:
            allowed = store.conn.execute(
                "SELECT 1 FROM memberships WHERE user_id = ? AND organisation_id = ?",
                (user["user_id"], org_id),
            ).fetchone()
            if allowed is None and user["role_key"] != "super_admin":
                return JSONResponse({"error": "That organisation is not available."}, status_code=403)
            rows = store.conn.execute(
                "SELECT id, slug, name, status FROM workspaces WHERE organisation_id = ? ORDER BY id",
                (org_id,),
            ).fetchall()
        return {"workspaces": [dict(row) for row in rows]}

    @app.get("/api/admin/overview")
    def overview(request: Request, organisation_id: int | None = None, workspace_id: int | None = None,
                 project_id: int | None = None, date_from: str = "", date_to: str = ""):
        user, error = _require_user(store, request)
        if error:
            return error
        org_id = organisation_id or user["organisation_id"]
        if org_id != user["organisation_id"] and user["role_key"] != "super_admin":
            return JSONResponse({"error": "That organisation is not available."}, status_code=403)
        with store._lock:
            allowed = store.conn.execute(
                "SELECT 1 FROM memberships WHERE user_id = ? AND organisation_id = ?",
                (user["user_id"], org_id),
            ).fetchone()
        if allowed is None and user["role_key"] != "super_admin":
            return JSONResponse({"error": "That organisation is not available."}, status_code=403)
        try:
            return overview_payload(
                store, org_id, workspace_id, project_id, date_from, date_to,
                user_id=user["user_id"], role_key=user["role_key"],
            )
        except KeyError as missing:
            return JSONResponse({"error": f"No such {missing.args[0]}."}, status_code=404)

    @app.get("/admin/logout")
    def admin_logout_page():
        return RedirectResponse("/admin", status_code=302)


def _login_page(configured: bool) -> str:
    if configured:
        body = """
        <form id="login">
          <label>Email <input name="email" type="email" autocomplete="username" required></label>
          <label>Password <input name="password" type="password" autocomplete="current-password" required></label>
          <button type="submit">Sign in</button>
          <p id="error" class="error" hidden></p>
        </form>
        """
        script = """
        const form = document.getElementById('login');
        form.addEventListener('submit', async (event) => {
          event.preventDefault();
          const error = document.getElementById('error');
          error.hidden = true;
          const response = await fetch('/api/admin/session', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({email: form.email.value, password: form.password.value}),
          });
          const payload = await response.json();
          if (!response.ok) {
            error.hidden = false;
            error.textContent = payload.error || 'Sign-in failed.';
            return;
          }
          window.location = '/admin';
        });
        """
    else:
        body = "<p>Admin sign-in is closed until FORGE_ADMIN_EMAIL and FORGE_ADMIN_PASSWORD are set.</p>"
        script = ""
    return _shell("Sign in", body, script)


def _dashboard_page(email: str) -> str:
    safe_email = html.escape(email)
    body = f"""
    <header class="top">
      <div>
        <p class="kicker">Admin control centre</p>
        <h1>Overview</h1>
        <p class="muted">Signed in as {safe_email}</p>
      </div>
      <button id="logout" type="button">Sign out</button>
    </header>
    <nav class="tabs">
      <a href="/admin" class="active">Overview</a>
      <a href="/admin#organisation">Organisation</a>
    </nav>
    <form id="filters" class="filters">
      <label>Workspace <select name="workspace_id"><option value="">All workspaces</option></select></label>
      <label>Project <select name="project_id"><option value="">All projects</option></select></label>
      <label>From <input name="date_from" type="date"></label>
      <label>To <input name="date_to" type="date"></label>
      <button type="submit">Apply filters</button>
    </form>
    <p id="status" class="muted">Loading overview…</p>
    <section id="metrics" class="metrics" hidden></section>
    <section id="organisation" hidden>
      <h2>Organisation and workspace</h2>
      <div id="tenant"></div>
    </section>
    <section id="activity" hidden>
      <h2>Workflow activity</h2>
      <table><thead><tr><th>Request</th><th>Status</th><th>Requester</th><th>Created</th></tr></thead><tbody></tbody></table>
    </section>
    <section id="audit" hidden>
      <h2>Recent security and audit events</h2>
      <table><thead><tr><th>Action</th><th>Target</th><th>When</th></tr></thead><tbody></tbody></table>
    </section>
    """
    script = """
    const status = document.getElementById('status');
    const metrics = document.getElementById('metrics');
    function metric(label, value, note) {
      const shown = value === null || value === undefined ? 'Not recorded' : String(value);
      return `<article><strong>${shown}</strong><span>${label}</span>${note ? `<small>${note}</small>` : ''}</article>`;
    }
    async function load() {
      status.hidden = false;
      status.textContent = 'Loading overview…';
      const form = document.getElementById('filters');
      const params = new URLSearchParams();
      if (form.workspace_id.value) params.set('workspace_id', form.workspace_id.value);
      if (form.project_id.value) params.set('project_id', form.project_id.value);
      if (form.date_from.value) params.set('date_from', form.date_from.value);
      if (form.date_to.value) params.set('date_to', form.date_to.value);
      const response = await fetch('/api/admin/overview?' + params.toString());
      if (response.status === 401) { window.location = '/admin'; return; }
      const data = await response.json();
      if (!response.ok) {
        status.textContent = data.error || 'Overview could not be loaded.';
        return;
      }
      const workspace = form.workspace_id;
      const project = form.project_id;
      const selectedWorkspace = workspace.value;
      const selectedProject = project.value;
      workspace.innerHTML = '<option value="">All workspaces</option>' + data.workspaces.map(
        (item) => `<option value="${item.id}">${item.name}</option>`).join('');
      project.innerHTML = '<option value="">All projects</option>' + data.projects.map(
        (item) => `<option value="${item.id}">${item.name}</option>`).join('');
      workspace.value = selectedWorkspace;
      project.value = selectedProject;
      metrics.hidden = false;
      metrics.innerHTML = [
        metric('Organisations', data.organisations),
        metric('Users', data.users),
        metric('Active users', data.active_users),
        metric('Connected integrations', data.connected_integrations),
        metric('Active AI providers', data.active_ai_providers),
        metric('Agent executions', data.agent_executions),
        metric('Successful executions', data.successful_executions),
        metric('Failed executions', data.failed_executions),
        metric('Requests', data.requests),
        metric('AI token usage', data.token_usage, data.token_usage_note),
        metric('Estimated AI cost', data.estimated_cost, data.estimated_cost_note),
      ].join('');
      document.getElementById('organisation').hidden = false;
      document.getElementById('tenant').innerHTML =
        `<p><strong>${data.organisation.name}</strong> · ${data.organisation.status}</p>` +
        (data.workspaces.length
          ? '<ul>' + data.workspaces.map((item) => `<li>${item.name} · ${item.status}</li>`).join('') + '</ul>'
          : '<p class="muted">No workspaces in this organisation.</p>');
      const activity = document.getElementById('activity');
      const activityBody = activity.querySelector('tbody');
      activity.hidden = false;
      activityBody.innerHTML = data.workflow_activity.length
        ? data.workflow_activity.map((row) =>
            `<tr><td>${row.public_id}</td><td>${row.status}</td><td>${row.requester}</td><td>${row.created_at}</td></tr>`
          ).join('')
        : '<tr><td colspan="4">No workflow rows match these filters.</td></tr>';
      const audit = document.getElementById('audit');
      const auditBody = audit.querySelector('tbody');
      audit.hidden = false;
      auditBody.innerHTML = data.audit_events.length
        ? data.audit_events.map((row) =>
            `<tr><td>${row.action}</td><td>${row.target || ''}</td><td>${row.created_at}</td></tr>`
          ).join('')
        : '<tr><td colspan="3">No audit events yet.</td></tr>';
      status.hidden = true;
    }
    document.getElementById('filters').addEventListener('submit', (event) => {
      event.preventDefault();
      load();
    });
    document.getElementById('logout').addEventListener('click', async () => {
      await fetch('/api/admin/logout', {method: 'POST'});
      window.location = '/admin';
    });
    load();
    """
    return _shell("Overview", body, script)


def _shell(title: str, body: str, script: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>FORGE admin · {html.escape(title)}</title>
  <style>
    :root {{ --bg:#070b14; --panel:#101828; --ink:#e8edf5; --muted:#8b95a8; --line:#1c2740; --teal:#2ee6a6; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; color:var(--ink); font-family:Inter, ui-sans-serif, system-ui, sans-serif; background:var(--bg); }}
    main {{ width:min(1120px, calc(100% - 40px)); margin:32px auto 64px; }}
    h1,h2 {{ margin:0 0 8px; }}
    .kicker {{ margin:0 0 8px; color:var(--teal); font-size:12px; font-weight:700; letter-spacing:.14em; text-transform:uppercase; }}
    .muted, small {{ color:var(--muted); }}
    .top {{ display:flex; justify-content:space-between; gap:16px; align-items:flex-start; }}
    .tabs {{ display:flex; gap:16px; margin:24px 0; }}
    .tabs a {{ color:var(--muted); text-decoration:none; }}
    .tabs a.active {{ color:var(--ink); }}
    form, .metrics article, table, #tenant {{ background:var(--panel); border:1px solid var(--line); border-radius:12px; }}
    form {{ display:grid; gap:12px; padding:16px; max-width:420px; }}
    .filters {{ max-width:none; grid-template-columns:repeat(auto-fit, minmax(160px, 1fr)); align-items:end; }}
    label {{ display:grid; gap:6px; font-size:13px; color:var(--muted); }}
    input, select, button {{ font:inherit; }}
    input, select {{ padding:10px 12px; border-radius:8px; border:1px solid var(--line); background:#0b1220; color:var(--ink); }}
    button {{ padding:10px 14px; border:0; border-radius:8px; background:var(--teal); color:#062016; font-weight:700; cursor:pointer; }}
    .metrics {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(180px, 1fr)); gap:12px; margin:16px 0 28px; }}
    .metrics article {{ padding:16px; display:grid; gap:6px; }}
    .metrics strong {{ font-size:28px; }}
    table {{ width:100%; border-collapse:collapse; overflow:hidden; }}
    th, td {{ text-align:left; padding:10px 12px; border-bottom:1px solid var(--line); font-size:14px; }}
    .error {{ color:#ef4444; }}
    section {{ margin-top:28px; }}
    #tenant {{ padding:16px; }}
  </style>
</head>
<body>
  <main>
    {body}
  </main>
  <script>{script}</script>
</body>
</html>"""
