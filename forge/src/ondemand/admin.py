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


def _display_name(name: str | None, email: str) -> str:
    cleaned = (name or "").strip()
    if cleaned:
        return cleaned
    return (email.split("@", 1)[0] or email).strip() or email


def _password_meets_rule(password: str) -> bool:
    return (
        len(password) >= 10
        and any(ch.isupper() for ch in password)
        and any(not ch.isalnum() for ch in password)
    )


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
            """SELECT s.user_id, s.organisation_id, s.expires_at, u.email, u.name, u.status, m.role_key
               FROM sessions s
               JOIN users u ON u.id = s.user_id
               JOIN memberships m ON m.user_id = s.user_id AND m.organisation_id = s.organisation_id
               WHERE s.token_hash = ?""",
            (token_hash(token),),
        ).fetchone()
        if row is None or row["expires_at"] <= now or row["status"] != "active":
            return None
        from ondemand.access import can_access_dashboard
        if not can_access_dashboard(row["role_key"]):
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
                return _empty_overview(org, workspace_id, project_id, date_from, date_to, role_key)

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
            "SELECT COUNT(*) FROM integrations WHERE organisation_id = ? AND status = 'connected' AND enabled = 1",
            (organisation_id,),
        )
        providers = _count(
            store,
            "SELECT COUNT(*) FROM ai_providers WHERE organisation_id = ? AND enabled = 1",
            (organisation_id,),
        )
        usage = store.conn.execute(
            """SELECT COALESCE(SUM(COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0)), 0) AS tokens,
                      SUM(estimated_cost) AS cost,
                      COUNT(*) AS calls
               FROM usage_events WHERE organisation_id = ?""",
            (organisation_id,),
        ).fetchone()
        request_total = scoped("requests")
        request_passed = scoped("requests", "status IN ('passed', 'partially_passed')")
        request_failed = scoped("requests", "status = 'failed'")
        jobs_total = scoped("jobs")
        jobs_passed = scoped("jobs", "status = 'passed'")
        jobs_failed = scoped("jobs", "status = 'failed'")
        specs = scoped("specifications")
        developments = scoped("developments")
        support = scoped("support_cases")
        teams = _count(
            store,
            """SELECT COUNT(*) FROM teams
               WHERE organisation_id = ? AND COALESCE(status, 'active') = 'active'""",
            (organisation_id,),
        )
        pending_invitations = _count(
            store,
            """SELECT COUNT(*) FROM invitations
               WHERE organisation_id = ? AND status = 'pending' AND expires_at > ?""",
            (organisation_id, _now().isoformat()),
        )
        status_rows = store.conn.execute(
            f"""SELECT status, COUNT(*) AS total FROM requests
                WHERE {clause}{extra}
                GROUP BY status ORDER BY total DESC, status""",
            tuple(extra_params),
        ).fetchall()
        recent = store.conn.execute(
            f"""SELECT public_id, status, requester, team, application, environment, test_type, created_at
                FROM requests
                WHERE {clause}{extra}
                ORDER BY id DESC LIMIT 8""",
            tuple(extra_params),
        ).fetchall()
        audits = store.conn.execute(
            """SELECT a.action, a.target, a.detail, a.created_at, u.email AS actor
               FROM audit_events a
               LEFT JOIN users u ON u.id = a.actor_user_id
               WHERE a.organisation_id = ? OR a.organisation_id IS NULL
               ORDER BY a.id DESC LIMIT 8""",
            (organisation_id,),
        ).fetchall()
        workspaces = store.conn.execute(
            """SELECT id, slug, name, status FROM workspaces
               WHERE organisation_id = ? AND status = 'active' ORDER BY id""",
            (organisation_id,),
        ).fetchall()
        projects = store.conn.execute(
            """SELECT p.id, p.slug, p.name, w.name AS workspace_name
               FROM projects p
               JOIN workspaces w ON w.id = p.workspace_id
               WHERE p.organisation_id = ? AND COALESCE(p.status, 'active') = 'active'
                 AND w.status = 'active'
               ORDER BY p.id""",
            (organisation_id,),
        ).fetchall()

    executions = jobs_total + specs + developments + support
    from ondemand.access import ROLES, can_access_ai
    show_ai = can_access_ai(role_key)
    return {
        "organisation": dict(org),
        "viewer": {
            "role_key": role_key,
            "role_name": dict(ROLES).get(role_key, role_key or "Member"),
        },
        "filters": {
            "workspace_id": workspace_id,
            "project_id": project_id,
            "date_from": date_from,
            "date_to": date_to,
        },
        "filter_note": (
            "Workspace and date filters apply to requests and agent runs. "
            "People, teams, and invitations stay organisation-wide. "
            "The Project filter lists projects in this organisation."
        ),
        "organisations": organisations,
        "users": users,
        "active_users": active_users,
        "teams": teams,
        "pending_invitations": pending_invitations,
        "connected_integrations": integrations if show_ai else None,
        "active_ai_providers": providers if show_ai else None,
        "agent_executions": executions,
        "successful_executions": request_passed + jobs_passed,
        "failed_executions": request_failed + jobs_failed,
        "requests": request_total,
        "jobs": jobs_total,
        "specifications": specs,
        "developments": developments,
        "support_cases": support,
        "request_statuses": [{"status": row["status"], "total": row["total"]} for row in status_rows],
        "token_usage": (usage["tokens"] if usage["calls"] else None) if show_ai else None,
        "estimated_cost": (usage["cost"] if usage["calls"] else None) if show_ai else None,
        "show_ai": show_ai,
        "token_usage_note": "BYOLLM token usage from recorded calls. Empty means none have been recorded.",
        "estimated_cost_note": "Estimated AI cost is not a bill.",
        "workflow_activity": [dict(row) for row in recent],
        "audit_events": [dict(row) for row in audits],
        "workspaces": [dict(row) for row in workspaces],
        "projects": [dict(row) for row in projects],
    }


def _empty_overview(org, workspace_id, project_id, date_from, date_to, role_key: str = "") -> dict:
    from ondemand.access import ROLES, can_access_ai
    show_ai = can_access_ai(role_key)
    return {
        "organisation": dict(org),
        "viewer": {
            "role_key": role_key,
            "role_name": dict(ROLES).get(role_key, role_key or "Member"),
        },
        "filters": {
            "workspace_id": workspace_id,
            "project_id": project_id,
            "date_from": date_from,
            "date_to": date_to,
        },
        "filter_note": (
            "Workspace and date filters apply to requests and agent runs. "
            "People, teams, and invitations stay organisation-wide. "
            "The Project filter lists projects in this organisation."
        ),
        "organisations": 1,
        "users": 0,
        "active_users": 0,
        "teams": 0,
        "pending_invitations": 0,
        "connected_integrations": 0 if show_ai else None,
        "active_ai_providers": 0 if show_ai else None,
        "agent_executions": 0,
        "successful_executions": 0,
        "failed_executions": 0,
        "requests": 0,
        "jobs": 0,
        "specifications": 0,
        "developments": 0,
        "support_cases": 0,
        "request_statuses": [],
        "token_usage": None,
        "estimated_cost": None,
        "show_ai": show_ai,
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
        return HTMLResponse(_dashboard_page(user["email"], user["role_key"], user.get("name")))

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
            from ondemand.access import can_access_dashboard
            if not can_access_dashboard(membership["role_key"]):
                return JSONResponse(
                    {"error": "This role cannot sign in to the dashboard."},
                    status_code=403,
                )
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
            "name": _display_name(user.get("name"), user["email"]),
            "role": user["role_key"],
            "organisation_id": user["organisation_id"],
        }

    @app.get("/admin/records", response_class=HTMLResponse)
    def records_page(request: Request):
        user = _session_user(store, request)
        if user is None:
            return HTMLResponse(_login_page(True))
        return HTMLResponse(_records_page(user["role_key"]))

    @app.get("/admin/settings", response_class=HTMLResponse)
    def settings_page(request: Request):
        user = _session_user(store, request)
        if user is None:
            return HTMLResponse(_login_page(True))
        return HTMLResponse(_settings_page(user["role_key"]))

    @app.get("/api/admin/settings")
    def get_settings(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        with store._lock:
            org = store.conn.execute(
                "SELECT name FROM organisations WHERE id = ?", (user["organisation_id"],)
            ).fetchone()
        from ondemand.access import ROLES
        return {
            "name": _display_name(user.get("name"), user["email"]),
            "email": user["email"],
            "organisation": org["name"] if org else "",
            "role": user["role_key"],
            "role_name": dict(ROLES).get(user["role_key"], user["role_key"]),
        }

    @app.put("/api/admin/settings")
    async def update_settings(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        body = await request.json()
        if "email" in body and str(body.get("email") or "").strip().lower() != user["email"]:
            return JSONResponse({"error": "Email cannot be changed."}, status_code=400)
        name = str(body.get("name") or "").strip()
        if not name:
            return JSONResponse({"error": "A name is required."}, status_code=400)
        if len(name) > 80:
            return JSONResponse({"error": "Use a name of 80 characters or fewer."}, status_code=400)
        with store._lock:
            store.conn.execute("UPDATE users SET name = ? WHERE id = ?", (name, user["user_id"]))
            _audit(store, user["organisation_id"], user["user_id"], "profile_updated", user["email"], name)
            store.conn.commit()
        return {"ok": True, "name": name}

    @app.post("/api/admin/settings/password")
    async def change_password(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        body = await request.json()
        current = str(body.get("current_password") or "")
        new_password = str(body.get("new_password") or "")
        if not current or not new_password:
            return JSONResponse({"error": "Enter the current password and a new password."}, status_code=400)
        if not _password_meets_rule(new_password):
            return JSONResponse(
                {"error": "Use a password of at least 10 characters, 1 capital letter, and 1 special character."},
                status_code=400,
            )
        with store._lock:
            row = store.conn.execute(
                "SELECT password_hash FROM users WHERE id = ?", (user["user_id"],)
            ).fetchone()
            if row is None or not verify_password(current, row["password_hash"]):
                return JSONResponse({"error": "The current password is not valid."}, status_code=400)
            store.conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (hash_password(new_password), user["user_id"]),
            )
            _audit(store, user["organisation_id"], user["user_id"], "password_changed", user["email"])
            store.conn.commit()
        return {"ok": True}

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
                """SELECT id, slug, name, status FROM workspaces
                   WHERE organisation_id = ? AND status != 'removed' ORDER BY id""",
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

    from ondemand.admin_people import mount_people
    from ondemand.admin_providers import mount_providers
    from ondemand.admin_integrations import mount_integrations
    mount_people(app, store)
    mount_providers(app, store)
    mount_integrations(app, store)


def _login_page(configured: bool) -> str:
    if configured:
        body = """
        <form id="login" novalidate>
          <label>Email <input name="email" type="email" autocomplete="username" required></label>
          <label>Password <input name="password" type="password" autocomplete="current-password" required></label>
          <button type="submit" id="sign-in" disabled>Sign in</button>
          <p id="error" class="error" hidden></p>
        </form>
        """
        script = """
        const form = document.getElementById('login');
        function syncSignIn() {
          document.getElementById('sign-in').disabled = !(form.email.value || '').trim() || !(form.password.value || '');
        }
        form.addEventListener('input', syncSignIn);
        form.addEventListener('submit', async (event) => {
          event.preventDefault();
          if (document.getElementById('sign-in').disabled) return;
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


def _dashboard_page(email: str, role_key: str, name: str | None = None) -> str:
    user_name = html.escape(_display_name(name, email))
    body = f"""
    <header class="top home-top">
      <div>
        <p class="kicker">FORGE Admin control centre</p>
        <h1>Home</h1>
        <p class="muted">Ready when you are {user_name}</p>
        <p id="scope" class="muted">People, work, and request status for this organisation.</p>
      </div>
    </header>
    <form id="filters" class="filters">
      <label>Workspace <select name="workspace_id"><option value="">All workspaces</option></select></label>
      <label>Project <select name="project_id"><option value="">All projects</option></select></label>
      <label>From <input name="date_from" type="date"></label>
      <label>To <input name="date_to" type="date"></label>
      <button type="submit" disabled>Apply filters</button>
    </form>
    <p id="filter-context" class="muted" hidden></p>
    <p id="status" class="muted">Loading home…</p>
    <section id="kpis" class="kpi-grid" hidden></section>
    <section id="graphs" class="chart-grid" hidden></section>
    <section id="metrics" hidden></section>
    <section id="organisation" hidden>
      <h2>Organisation and workspace</h2>
      <p class="muted">The organisation, workspaces, and projects this page belongs to.</p>
      <div id="tenant"></div>
    </section>
    """
    script = """
    const status = document.getElementById('status');
    const metrics = document.getElementById('metrics');
    function escapeHtml(value) {
      return String(value ?? '').replace(/[&<>"']/g, (char) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
      }[char]));
    }
    function formatWhen(value) {
      const date = new Date(value);
      return Number.isNaN(date.getTime()) ? escapeHtml(value) : escapeHtml(date.toLocaleString());
    }
    function labelAction(action) {
      return escapeHtml(String(action || '').replaceAll('_', ' '));
    }
    function statusKind(value) {
      const status = String(value || '').toLowerCase().replaceAll('_', ' ');
      if (status === 'failed') return 'failed';
      if (status === 'skipped' || status === 'skip') return 'skipped';
      if (status === 'passed' || status === 'partially passed' || status === 'pass') return 'passed';
      return 'pending';
    }
    function statusColor(value) {
      const kind = statusKind(value);
      if (kind === 'failed') return '#f87171';
      if (kind === 'skipped') return '#3b82f6';
      if (kind === 'passed') return '#22c55e';
      return '#8b95a8';
    }
    function statusTag(value) {
      const status = String(value || '');
      return `<span class="tag ${statusKind(status)}">${escapeHtml(status.replaceAll('_', ' '))}</span>`;
    }
    const chartColors = ['#2ee6a6', '#3b82f6', '#a78bfa', '#f59e0b', '#22c55e', '#f87171'];
    function shownValue(value) {
      return value === null || value === undefined ? 'Not recorded' : String(value);
    }
    function kpiCard(label, value, note, tone) {
      const toneClass = tone ? ` ${tone}` : '';
      return `<article class="kpi-card${toneClass}"><span>${escapeHtml(label)}</span><strong>${escapeHtml(shownValue(value))}</strong>${note ? `<small>${escapeHtml(note)}</small>` : ''}</article>`;
    }
    function shareOf(value, total) {
      const count = Number(value) || 0;
      const all = Number(total) || 0;
      return all ? Math.round((count / all) * 1000) / 10 : 0;
    }
    function barChart(title, intro, rows) {
      const max = Math.max(...rows.map((row) => Number(row.value) || 0), 0);
      const bars = rows.map((row, index) => {
        const value = Number(row.value) || 0;
        const width = max ? Math.round((value / max) * 100) : 0;
        const color = chartColors[index % chartColors.length];
        return `<div class="bar-row">
          <div class="bar-label">${escapeHtml(row.label)}</div>
          <div class="bar-track"><div class="bar-fill" style="width:${width}%;background:${color}"></div></div>
          <div class="bar-value">${escapeHtml(value)}</div>
        </div>`;
      }).join('');
      return `<article class="chart-card"><h2>${escapeHtml(title)}</h2><p class="muted">${escapeHtml(intro)}</p><div class="bar-chart">${bars}</div></article>`;
    }
    function donutChart(title, intro, rows) {
      const items = rows.length ? rows : [{label: 'No requests', value: 0}];
      const total = items.reduce((sum, row) => sum + (Number(row.value) || 0), 0);
      let cursor = 0;
      const stops = items.map((row) => {
        const value = Number(row.value) || 0;
        const start = total ? (cursor / total) * 100 : 0;
        cursor += value;
        const end = total ? (cursor / total) * 100 : 0;
        return `${statusColor(row.label)} ${start}% ${end}%`;
      });
      const ring = total ? `conic-gradient(${stops.join(', ')})` : 'conic-gradient(var(--line) 0 100%)';
      const legend = items.map((row) => {
        const color = statusColor(row.label);
        return `<li><span class="legend-swatch" style="background:${color}"></span>${escapeHtml(row.label)} · ${escapeHtml(row.value)}</li>`;
      }).join('');
      return `<article class="chart-card"><h2>${escapeHtml(title)}</h2><p class="muted">${escapeHtml(intro)}</p>
        <div class="donut-wrap">
          <div class="donut" style="background:${ring}"><div class="donut-hole"><strong>${escapeHtml(total)}</strong><span>Requests</span></div></div>
          <ul class="donut-legend">${legend}</ul>
        </div></article>`;
    }
    function summaryTable(title, intro, rows, showShare) {
      const total = rows.reduce((sum, row) => sum + (Number(row.value) || 0), 0);
      const body = rows.map((row) => {
        const recorded = !(row.value === null || row.value === undefined);
        const value = recorded ? (Number(row.value) || 0) : null;
        const share = shareOf(value || 0, total);
        const shareCell = showShare
          ? `<td><div class="share-cell"><div class="share-track"><div class="share-fill" style="width:${share}%"></div></div><span>${escapeHtml(share)}%</span></div></td>`
          : '';
        return `<tr>
          <td>${escapeHtml(row.label)}</td>
          <td>${escapeHtml(shownValue(value))}</td>
          ${shareCell}
        </tr>`;
      }).join('');
      const shareHead = showShare ? '<th>Share</th>' : '';
      return `<section class="table-card"><h2>${escapeHtml(title)}</h2><p class="muted">${escapeHtml(intro)}</p>
        <table><thead><tr><th>Type</th><th>Count</th>${shareHead}</tr></thead><tbody>${body}</tbody></table></section>`;
    }
    function selectedLabel(select, fallback) {
      const option = select.selectedOptions[0];
      return option && option.value ? option.textContent : fallback;
    }
    async function load() {
      status.hidden = false;
      status.textContent = 'Loading home…';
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
        status.textContent = data.error || 'Home could not be loaded.';
        return;
      }
      const workspace = form.workspace_id;
      const project = form.project_id;
      const selectedWorkspace = workspace.value;
      const selectedProject = project.value;
      workspace.innerHTML = '<option value="">All workspaces</option>' + data.workspaces.map(
        (item) => `<option value="${item.id}">${escapeHtml(item.name)}</option>`).join('');
      project.innerHTML = '<option value="">All projects</option>' + data.projects.map(
        (item) => `<option value="${item.id}">${escapeHtml(item.name)}</option>`).join('');
      workspace.value = selectedWorkspace;
      project.value = selectedProject;
      const orgName = data.organisation && data.organisation.name ? data.organisation.name : 'this organisation';
      document.getElementById('scope').textContent =
        `This page shows people, Slack work, and recorded AI usage for ${orgName}.`;
      const from = form.date_from.value || 'the first recorded date';
      const to = form.date_to.value || 'today';
      const context = document.getElementById('filter-context');
      context.hidden = false;
      context.textContent =
        `Showing ${selectedLabel(workspace, 'all workspaces')}, ${selectedLabel(project, 'all projects')}, from ${from} to ${to}. ${data.filter_note || ''}`;
      const kpis = document.getElementById('kpis');
      kpis.hidden = false;
      kpis.innerHTML = [
        kpiCard('Requests', data.requests, 'Slack validate requests in the selected dates'),
        kpiCard('Agent executions', data.agent_executions, 'Jobs, specifications, developments, and support cases'),
        kpiCard('Users', data.users, 'People with a membership in this organisation'),
        kpiCard('Failed executions', data.failed_executions, 'Requests and jobs that failed', 'failed'),
      ].join('');
      const graphs = document.getElementById('graphs');
      graphs.hidden = false;
      const statusRows = (data.request_statuses || []).map((row) => ({
        label: String(row.status || '').replaceAll('_', ' '),
        value: row.total,
      }));
      const workRows = [
        {label: 'Requests', value: data.requests},
        {label: 'Jobs', value: data.jobs},
        {label: 'Specifications', value: data.specifications},
        {label: 'Developments', value: data.developments},
        {label: 'Support cases', value: data.support_cases},
      ];
      const peopleRows = [
        {label: 'Users', value: data.users},
        {label: 'Active users', value: data.active_users},
        {label: 'Teams', value: data.teams},
        {label: 'Pending invitations', value: data.pending_invitations},
      ];
      graphs.innerHTML = [
        barChart('Work', 'Requests and agent runs stored for the selected filters.', workRows),
        donutChart(
          'Request status',
          'How the matching Slack requests finished.',
          statusRows,
        ),
      ].join('');
      metrics.hidden = false;
      const tables = [
        summaryTable('Work', 'Slack requests and agent runs already stored for this organisation.', workRows, true),
        summaryTable('People', 'Who can sign in, which teams they belong to, and which invites are still open.', peopleRows, false),
      ];
      if (data.show_ai) {
        tables.push(summaryTable(
          'AI and integrations',
          'Connected integrations and enabled providers. Token usage and cost stay empty until a call is recorded.',
          [
            {label: 'Connected integrations', value: data.connected_integrations || 0},
            {label: 'Active AI providers', value: data.active_ai_providers || 0},
            {label: 'AI token usage', value: data.token_usage},
            {label: 'Estimated AI cost', value: data.estimated_cost},
          ],
          false,
        ));
      }
      metrics.innerHTML = tables.join('');
      document.getElementById('organisation').hidden = false;
      const workspaceList = data.workspaces.length
        ? '<ul>' + data.workspaces.map((item) => `<li>${escapeHtml(item.name)} · ${escapeHtml(item.status)}</li>`).join('') + '</ul>'
        : '<p class="muted">No workspaces in this organisation.</p>';
      const projectList = data.projects.length
        ? '<ul>' + data.projects.map((item) => `<li>${escapeHtml(item.name)} · ${escapeHtml(item.workspace_name || 'Workspace')}</li>`).join('') + '</ul>'
        : '<p class="muted">No projects in this organisation.</p>';
      document.getElementById('tenant').innerHTML =
        `<p><strong>${escapeHtml(data.organisation.name)}</strong> · ${escapeHtml(data.organisation.status)}</p>` +
        '<p class="muted">Workspaces</p>' + workspaceList +
        '<p class="muted">Projects</p>' + projectList;
      status.hidden = true;
      if (window.syncFilterButtons) window.syncFilterButtons();
    }
    document.getElementById('filters').addEventListener('submit', (event) => {
      event.preventDefault();
      load();
    });
    load();
    """
    return _shell("Home", body, script, nav=_admin_nav("Home", role_key))


def _records_page(role_key: str) -> str:
    body = """
    <header class="top">
      <div>
        <p class="kicker">FORGE Admin control centre</p>
        <h1>Records</h1>
        <p class="muted">Workflow activity and recent security and audit events for this organisation.</p>
      </div>
    </header>
    <form id="filters" class="filters">
      <label>Workspace <select name="workspace_id"><option value="">All workspaces</option></select></label>
      <label>Project <select name="project_id"><option value="">All projects</option></select></label>
      <label>From <input name="date_from" type="date"></label>
      <label>To <input name="date_to" type="date"></label>
      <button type="submit" disabled>Apply filters</button>
    </form>
    <p id="status" class="muted">Loading records…</p>
    <section id="activity" hidden>
      <h2>Workflow activity</h2>
      <p class="muted">The latest Slack requests that match the workspace and date filters.</p>
      <table><thead><tr><th>Request</th><th>Status</th><th>Team</th><th>Application</th><th>Environment</th><th>Requester</th><th>Created</th></tr></thead><tbody></tbody></table>
    </section>
    <section id="audit" hidden>
      <h2>Recent security and audit events</h2>
      <p class="muted">Sign-in, user, team, and permission changes recorded for this organisation.</p>
      <table><thead><tr><th>Action</th><th>Target</th><th>Actor</th><th>When</th></tr></thead><tbody></tbody></table>
    </section>
    """
    script = """
    const status = document.getElementById('status');
    function escapeHtml(value) {
      return String(value ?? '').replace(/[&<>"']/g, (char) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
      }[char]));
    }
    function formatWhen(value) {
      const date = new Date(value);
      return Number.isNaN(date.getTime()) ? escapeHtml(value) : escapeHtml(date.toLocaleString());
    }
    function labelAction(action) {
      return escapeHtml(String(action || '').replaceAll('_', ' '));
    }
    function statusTag(value) {
      const current = String(value || '');
      const status = current.toLowerCase().replaceAll('_', ' ');
      const kind = status === 'failed' ? 'failed'
        : status === 'skipped' || status === 'skip' ? 'skipped'
        : status === 'passed' || status === 'partially passed' || status === 'pass' ? 'passed'
        : 'pending';
      return `<span class="tag ${kind}">${escapeHtml(current.replaceAll('_', ' '))}</span>`;
    }
    async function load() {
      status.hidden = false;
      status.textContent = 'Loading records…';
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
        status.textContent = data.error || 'Records could not be loaded.';
        return;
      }
      const workspace = form.workspace_id;
      const project = form.project_id;
      const selectedWorkspace = workspace.value;
      const selectedProject = project.value;
      workspace.innerHTML = '<option value="">All workspaces</option>' + data.workspaces.map(
        (item) => `<option value="${item.id}">${escapeHtml(item.name)}</option>`).join('');
      project.innerHTML = '<option value="">All projects</option>' + data.projects.map(
        (item) => `<option value="${item.id}">${escapeHtml(item.name)}</option>`).join('');
      workspace.value = selectedWorkspace;
      project.value = selectedProject;
      const activity = document.getElementById('activity');
      activity.hidden = false;
      activity.querySelector('tbody').innerHTML = data.workflow_activity.length
        ? data.workflow_activity.map((row) =>
            `<tr><td>${escapeHtml(row.public_id)}</td><td>${statusTag(row.status)}</td><td>${escapeHtml(row.team)}</td><td>${escapeHtml(row.application)}</td><td>${escapeHtml(row.environment)}</td><td>${escapeHtml(row.requester)}</td><td>${formatWhen(row.created_at)}</td></tr>`
          ).join('')
        : '<tr><td colspan="7">No workflow rows match these filters.</td></tr>';
      const audit = document.getElementById('audit');
      audit.hidden = false;
      audit.querySelector('tbody').innerHTML = data.audit_events.length
        ? data.audit_events.map((row) =>
            `<tr><td>${labelAction(row.action)}</td><td>${escapeHtml(row.target || row.detail || '')}</td><td>${escapeHtml(row.actor || '')}</td><td>${formatWhen(row.created_at)}</td></tr>`
          ).join('')
        : '<tr><td colspan="4">No audit events yet.</td></tr>';
      status.hidden = true;
      if (window.syncFilterButtons) window.syncFilterButtons();
    }
    document.getElementById('filters').addEventListener('submit', (event) => {
      event.preventDefault();
      load();
    });
    load();
    """
    return _shell("Records", body, script, nav=_admin_nav("Records", role_key))


def _settings_page(role_key: str) -> str:
    body = """
    <header class="top">
      <div>
        <p class="kicker">FORGE Admin control centre</p>
        <h1>Settings</h1>
        <p class="muted">Your name and password can be changed. Email, organisation, and role stay as they are.</p>
      </div>
    </header>
    <form id="profile" class="settings-form" novalidate>
      <label>Name <input name="name" autocomplete="name" required></label>
      <label>Email <input name="email" type="email" readonly></label>
      <label>Organisation <input name="organisation" readonly></label>
      <label>Role <input name="role" readonly></label>
      <div class="theme-row">
        <span>Theme</span>
        <label class="switch" title="Light mode">
          <input type="checkbox" id="theme-toggle" name="theme">
          <span></span>
        </label>
        <span id="theme-label">Dark mode</span>
      </div>
      <button type="submit" id="save-settings" disabled>Save settings</button>
      <p id="profile-status" class="muted" hidden></p>
    </form>
    <form id="password" class="settings-form" novalidate>
      <h2>Change password</h2>
      <label>Current password <input name="current_password" type="password" autocomplete="current-password" required></label>
      <label>New password <input name="new_password" type="password" autocomplete="new-password" required></label>
      <p class="hint">Use at least 10 characters, 1 capital letter, and 1 special character.</p>
      <button type="submit" id="update-password" disabled>Update password</button>
      <p id="password-status" class="muted" hidden></p>
    </form>
    """
    script = """
    let savedName = '';
    function applyTheme(theme) {
      const light = theme === 'light';
      document.documentElement.classList.toggle('theme-light', light);
      localStorage.setItem('forge_theme', light ? 'light' : 'dark');
      const toggle = document.getElementById('theme-toggle');
      const label = document.getElementById('theme-label');
      if (toggle) toggle.checked = light;
      if (label) label.textContent = light ? 'Light mode' : 'Dark mode';
    }
    function syncSettingsSave() {
      const form = document.getElementById('profile');
      document.getElementById('save-settings').disabled = form.name.value.trim() === savedName;
    }
    function syncPasswordSave() {
      const form = document.getElementById('password');
      const changed = Boolean(form.current_password.value || form.new_password.value);
      document.getElementById('update-password').disabled = !changed;
    }
    async function load() {
      const response = await fetch('/api/admin/settings');
      if (response.status === 401) { window.location = '/admin'; return; }
      const data = await response.json();
      const form = document.getElementById('profile');
      savedName = data.name || '';
      form.name.value = savedName;
      form.email.value = data.email || '';
      form.organisation.value = data.organisation || '';
      form.role.value = data.role_name || data.role || '';
      applyTheme(localStorage.getItem('forge_theme') === 'light' ? 'light' : 'dark');
      syncSettingsSave();
      syncPasswordSave();
    }
    document.getElementById('profile').addEventListener('input', syncSettingsSave);
    document.getElementById('profile').addEventListener('submit', async (event) => {
      event.preventDefault();
      const form = event.target;
      const note = document.getElementById('profile-status');
      const response = await fetch('/api/admin/settings', {
        method: 'PUT', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({name: form.name.value}),
      });
      const data = await response.json();
      note.hidden = false;
      note.textContent = response.ok ? 'Settings saved.' : (data.error || 'Settings could not be saved.');
      if (response.ok) {
        savedName = data.name || form.name.value.trim();
        form.name.value = savedName;
        syncSettingsSave();
      }
    });
    document.getElementById('theme-toggle').addEventListener('change', (event) => {
      applyTheme(event.target.checked ? 'light' : 'dark');
    });
    document.getElementById('password').addEventListener('input', syncPasswordSave);
    document.getElementById('password').addEventListener('submit', async (event) => {
      event.preventDefault();
      const form = event.target;
      const note = document.getElementById('password-status');
      const response = await fetch('/api/admin/settings/password', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          current_password: form.current_password.value,
          new_password: form.new_password.value,
        }),
      });
      const data = await response.json();
      note.hidden = false;
      note.textContent = response.ok ? 'Password updated.' : (data.error || 'Password could not be updated.');
      if (response.ok) form.reset();
      syncPasswordSave();
    });
    load();
    """
    return _shell("Settings", body, script, nav=_admin_nav("Settings", role_key))


_NAV_ICONS = {
    "Home": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M4 11.5 12 4l8 7.5"/><path d="M6.5 10.5V20h11V10.5"/></svg>',
    "Workspaces": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><rect x="3.5" y="3.5" width="7" height="7" rx="1.2"/><rect x="13.5" y="3.5" width="7" height="7" rx="1.2"/><rect x="3.5" y="13.5" width="7" height="7" rx="1.2"/><rect x="13.5" y="13.5" width="7" height="7" rx="1.2"/></svg>',
    "Users": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><circle cx="9" cy="8" r="3"/><path d="M3.5 19c.6-3 2.7-4.5 5.5-4.5S14 16 14.5 19"/><circle cx="17" cy="9" r="2.4"/><path d="M16 14.6c2.2.3 3.8 1.6 4.4 4.4"/></svg>',
    "Roles": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M12 3.5 19 6.5v5.2c0 4.2-2.8 7.2-7 8.8-4.2-1.6-7-4.6-7-8.8V6.5L12 3.5z"/><path d="M9.2 12.1 11 14l3.8-4"/></svg>',
    "AI providers": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><rect x="7" y="7" width="10" height="10" rx="2"/><path d="M12 3.5v3.5M12 17v3.5M3.5 12H7M17 12h3.5M6.2 6.2l2.2 2.2M15.6 15.6l2.2 2.2M17.8 6.2l-2.2 2.2M8.4 15.6l-2.2 2.2"/></svg>',
    "Integrations": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M8 8h3v3H8zM13 13h3v3h-3z"/><path d="M11 9.5h3.5V13M9.5 11v3.5H13"/></svg>',
    "Records": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M7 4.5h10v15H7z"/><path d="M9.5 8.5h5M9.5 12h5M9.5 15.5h3.5"/></svg>',
    "Settings": '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M12 3.5v2.2M12 18.3v2.2M4.8 7.2l1.9 1.1M17.3 15.7l1.9 1.1M4.8 16.8l1.9-1.1M17.3 8.3l1.9-1.1"/></svg>',
}


def _admin_nav(active: str, role_key: str = "") -> str:
    from ondemand.access import can_access_ai, can_add_users, can_administer

    links = [("/admin", "Home")]
    if can_administer(role_key):
        links.append(("/admin/workspaces", "Workspaces"))
    if can_add_users(role_key):
        links.append(("/admin/users", "Users"))
    if can_administer(role_key):
        links.append(("/admin/roles", "Roles"))
    if can_access_ai(role_key):
        links.append(("/admin/providers", "AI providers"))
        links.append(("/admin/integrations", "Integrations"))
    links.append(("/admin/records", "Records"))
    items = []
    for href, label in links:
        cls = "active" if label == active else ""
        items.append(
            f'<a href="{href}" class="{cls}" title="{html.escape(label)}" aria-label="{html.escape(label)}">'
            f'<span class="tab-icon">{_NAV_ICONS[label]}</span>'
            f'<span class="tab-label">{html.escape(label)}</span></a>'
        )
    settings_cls = "active" if active == "Settings" else ""
    return (
        '<aside class="sidebar" id="sidebar">'
        '<div class="sidebar-head">'
        '<span class="sidebar-brand">FORGE</span>'
        '<button type="button" id="sidebar-toggle" aria-controls="sidebar" aria-expanded="true" '
        'aria-label="Close sidebar" title="Close sidebar">'
        '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">'
        '<path d="M15 6 9 12l6 6"/></svg>'
        "</button></div>"
        '<nav class="tabs" aria-label="Admin">' + "".join(items) + "</nav>"
        '<div class="sidebar-foot">'
        f'<a href="/admin/settings" class="{settings_cls}" title="Settings" aria-label="Settings">'
        f'<span class="tab-icon">{_NAV_ICONS["Settings"]}</span>'
        '<span class="tab-label">Settings</span></a>'
        '<button type="button" id="logout" title="Sign out" aria-label="Sign out">'
        '<span class="tab-label">Sign out</span></button>'
        "</div></aside>"
    )


def _shell(title: str, body: str, script: str, nav: str = "", aside: str = "") -> str:
    layout = "with-sidebar" if nav else ""
    if aside:
        layout = (layout + " with-chat").strip()
    early = (
        "<script>"
        "if(localStorage.getItem('forge_theme')==='light')"
        "document.documentElement.classList.add('theme-light');"
        + (
            "if(localStorage.getItem('forge_sidebar')==='closed')"
            "document.documentElement.classList.add('sidebar-collapsed');"
            if nav else ""
        )
        + "</script>"
    )
    sidebar_script = """
    (() => {
      const button = document.getElementById('sidebar-toggle');
      if (!button) return;
      const key = 'forge_sidebar';
      function apply(collapsed) {
        document.documentElement.classList.toggle('sidebar-collapsed', collapsed);
        document.body.classList.toggle('sidebar-collapsed', collapsed);
        button.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
        button.setAttribute('aria-label', collapsed ? 'Open sidebar' : 'Close sidebar');
        button.title = collapsed ? 'Open sidebar' : 'Close sidebar';
      }
      apply(localStorage.getItem(key) === 'closed');
      button.addEventListener('click', () => {
        const collapsed = !document.body.classList.contains('sidebar-collapsed');
        localStorage.setItem(key, collapsed ? 'closed' : 'open');
        apply(collapsed);
      });
      const logout = document.getElementById('logout');
      if (logout) logout.addEventListener('click', async () => {
        await fetch('/api/admin/logout', {method: 'POST'});
        window.location = window.location.pathname.startsWith('/workspace') ? '/workspace' : '/admin';
      });
    })();
    window.askPageConfirm = (title, message, actionLabel) => new Promise((resolve) => {
      const modal = document.getElementById('page-modal');
      const ok = document.getElementById('page-modal-ok');
      const cancel = document.getElementById('page-modal-cancel');
      document.getElementById('page-modal-title').textContent = title;
      document.getElementById('page-modal-message').textContent = message;
      const field = document.getElementById('page-modal-field');
      if (field) field.hidden = true;
      ok.textContent = actionLabel || 'Confirm';
      cancel.hidden = false;
      modal.hidden = false;
      const finish = (value) => {
        modal.hidden = true;
        ok.onclick = null;
        cancel.onclick = null;
        document.removeEventListener('keydown', onKey);
        resolve(value);
      };
      const onKey = (event) => { if (event.key === 'Escape') finish(false); };
      ok.onclick = () => finish(true);
      cancel.onclick = () => finish(false);
      document.addEventListener('keydown', onKey);
    });
    window.showPageNotice = (title, message) => new Promise((resolve) => {
      const modal = document.getElementById('page-modal');
      const ok = document.getElementById('page-modal-ok');
      const cancel = document.getElementById('page-modal-cancel');
      document.getElementById('page-modal-title').textContent = title;
      document.getElementById('page-modal-message').textContent = message;
      const field = document.getElementById('page-modal-field');
      if (field) field.hidden = true;
      ok.textContent = 'OK';
      cancel.hidden = true;
      modal.hidden = false;
      const finish = () => {
        modal.hidden = true;
        cancel.hidden = false;
        ok.onclick = null;
        document.removeEventListener('keydown', onKey);
        resolve();
      };
      const onKey = (event) => { if (event.key === 'Escape' || event.key === 'Enter') finish(); };
      ok.onclick = finish;
      document.addEventListener('keydown', onKey);
    });
    window.askPagePrompt = (title, message, placeholder) => new Promise((resolve) => {
      const modal = document.getElementById('page-modal');
      const ok = document.getElementById('page-modal-ok');
      const cancel = document.getElementById('page-modal-cancel');
      const field = document.getElementById('page-modal-field');
      const input = document.getElementById('page-modal-input');
      document.getElementById('page-modal-title').textContent = title;
      document.getElementById('page-modal-message').textContent = message;
      ok.textContent = 'Send';
      cancel.hidden = false;
      if (field) field.hidden = false;
      if (input) {
        input.value = '';
        input.placeholder = placeholder || '';
      }
      modal.hidden = false;
      if (input) input.focus();
      const finish = (value) => {
        modal.hidden = true;
        if (field) field.hidden = true;
        ok.onclick = null;
        cancel.onclick = null;
        if (input) input.onkeydown = null;
        document.removeEventListener('keydown', onKey);
        resolve(value);
      };
      const onKey = (event) => { if (event.key === 'Escape') finish(null); };
      ok.onclick = () => finish(input ? input.value : '');
      cancel.onclick = () => finish(null);
      if (input) input.onkeydown = (event) => {
        if (event.key === 'Enter') {
          event.preventDefault();
          finish(input.value);
        }
      };
      document.addEventListener('keydown', onKey);
    });
    """ if nav else ""
    form_script = """
    (() => {
      function fieldLabel(field) {
        const label = field.closest('label');
        if (!label) return field.getAttribute('aria-label') || field.name || 'this field';
        return (label.childNodes[0] && label.childNodes[0].textContent || label.textContent || 'this field').trim();
      }
      function messageFor(field) {
        const label = fieldLabel(field);
        if (field.type === 'email' && field.value && field.validity && field.validity.typeMismatch) {
          return 'Enter a valid email.';
        }
        const article = /^[aeiou]/i.test(label) ? 'an' : 'a';
        return `Enter ${article} ${label.toLowerCase()}.`;
      }
      function clearFieldError(field) {
        field.classList.remove('invalid');
        const host = field.closest('label') || field.parentElement;
        const note = host && host.querySelector('.field-error');
        if (note) note.remove();
      }
      function showFieldError(field, message) {
        clearFieldError(field);
        field.classList.add('invalid');
        const note = document.createElement('p');
        note.className = 'field-error';
        note.textContent = message;
        const host = field.closest('label') || field.parentElement;
        host.appendChild(note);
      }
      function validateForm(form) {
        let first = null;
        [...form.querySelectorAll('input, select, textarea')].forEach((field) => {
          if (field.disabled || field.readOnly || field.type === 'hidden' || field.type === 'checkbox' || field.type === 'radio') return;
          clearFieldError(field);
          const empty = field.required && !String(field.value || '').trim();
          const mismatch = Boolean(field.value) && typeof field.checkValidity === 'function' && !field.checkValidity();
          if (empty || mismatch) {
            showFieldError(field, messageFor(field));
            if (!first) first = field;
          }
        });
        if (first) first.focus();
        return !first;
      }
      function armForms() {
        document.querySelectorAll('form').forEach((form) => form.setAttribute('novalidate', ''));
      }
      function syncFilterButtons() {
        document.querySelectorAll('form').forEach((form) => {
          const button = [...form.querySelectorAll('button')].find((item) => item.textContent.trim() === 'Apply filters');
          if (!button) return;
          const selected = [...form.querySelectorAll('input, select')].some((field) => String(field.value || '').trim());
          button.disabled = !selected;
        });
      }
      window.syncFilterButtons = syncFilterButtons;
      armForms();
      syncFilterButtons();
      document.addEventListener('submit', (event) => {
        const form = event.target;
        if (!(form instanceof HTMLFormElement)) return;
        armForms();
        if (!validateForm(form)) {
          event.preventDefault();
          event.stopImmediatePropagation();
        }
      }, true);
      document.addEventListener('input', (event) => {
        if (event.target && event.target.classList && event.target.classList.contains('invalid')) {
          clearFieldError(event.target);
        }
        syncFilterButtons();
      });
      document.addEventListener('change', syncFilterButtons);
      new MutationObserver(() => { armForms(); syncFilterButtons(); }).observe(document.documentElement, {childList: true, subtree: true});
    })();
    """
    modal = """
    <div id="page-modal" class="modal" hidden>
      <div class="modal-card" role="dialog" aria-modal="true" aria-labelledby="page-modal-title">
        <h2 id="page-modal-title">Confirm</h2>
        <p id="page-modal-message"></p>
        <label id="page-modal-field" hidden>Details
          <input id="page-modal-input" type="text" />
        </label>
        <div class="modal-actions">
          <button type="button" id="page-modal-cancel" class="secondary">Cancel</button>
          <button type="button" id="page-modal-ok">Confirm</button>
        </div>
      </div>
    </div>
    """ if nav else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>FORGE admin · {html.escape(title)}</title>
  {early}
  <style>
    :root {{ --bg:#070b14; --panel:#101828; --ink:#e8edf5; --muted:#8b95a8; --line:#1c2740; --teal:#2ee6a6; --field:#0b1220; color-scheme:dark; }}
    html.theme-light {{ --bg:#f4f7fb; --panel:#ffffff; --ink:#122033; --muted:#5b677a; --line:#d5deea; --teal:#0f9f74; --field:#f8fafc; color-scheme:light; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; color:var(--ink); font-family:Inter, ui-sans-serif, system-ui, sans-serif; background:var(--bg); }}
    main {{ width:min(1280px, calc(100% - 40px)); margin:32px auto 64px; }}
    h1,h2 {{ margin:0 0 8px; }}
    .kicker {{ margin:0 0 8px; color:var(--teal); font-size:12px; font-weight:700; letter-spacing:.14em; text-transform:uppercase; }}
    .muted, small {{ color:var(--muted); }}
    .top {{ display:flex; justify-content:space-between; gap:16px; align-items:flex-start; }}
    #logout {{ white-space:nowrap; flex-shrink:0; }}
    body.with-sidebar {{ display:flex; min-height:100vh; }}
    .sidebar {{ width:220px; flex-shrink:0; background:var(--panel); border-right:1px solid var(--line);
      padding:20px 12px; position:sticky; top:0; height:100vh; display:flex; flex-direction:column; }}
    .sidebar-foot {{ margin-top:auto; display:grid; gap:8px; padding-top:16px; }}
    .sidebar-foot a, .sidebar-foot button {{
      display:flex; align-items:center; gap:10px; padding:10px 12px; border-radius:10px;
      color:var(--muted); text-decoration:none; background:transparent; font-weight:500;
    }}
    .sidebar-foot a.active {{ background:#1c2740; color:var(--ink); }}
    .sidebar-foot button {{ width:100%; justify-content:flex-start; color:var(--ink); background:#1c2740; }}
    html.sidebar-collapsed .sidebar-foot a, body.sidebar-collapsed .sidebar-foot a,
    html.sidebar-collapsed .sidebar-foot button, body.sidebar-collapsed .sidebar-foot button {{ justify-content:center; padding:10px; }}
    .sidebar-head {{ display:flex; align-items:center; justify-content:space-between; gap:8px; padding:0 6px 8px; }}
    .sidebar-brand {{ color:var(--teal); font-size:12px; font-weight:700; letter-spacing:.14em; }}
    #sidebar-toggle {{ background:#1c2740; color:var(--ink); padding:8px; display:inline-flex; align-items:center; justify-content:center; }}
    html.sidebar-collapsed .sidebar, body.sidebar-collapsed .sidebar {{ width:72px; }}
    html.sidebar-collapsed .sidebar-brand, body.sidebar-collapsed .sidebar-brand,
    html.sidebar-collapsed .tab-label, body.sidebar-collapsed .tab-label {{ display:none; }}
    html.sidebar-collapsed .sidebar-head, body.sidebar-collapsed .sidebar-head {{ justify-content:center; padding:0; }}
    html.sidebar-collapsed #sidebar-toggle svg, body.sidebar-collapsed #sidebar-toggle svg {{ transform:rotate(180deg); }}
    body.with-sidebar main {{ width:auto; max-width:none; margin:32px 24px 64px; flex:1; min-width:0; }}
    body.with-chat main {{ margin-right:16px; }}
    .workspace-chat {{
      width:400px; flex-shrink:0; background:var(--panel); border-left:1px solid var(--line);
      height:100vh; position:sticky; top:0; display:flex; flex-direction:column;
    }}
    .workspace-chat-head {{ display:flex; justify-content:space-between; align-items:center; gap:8px; padding:16px; border-bottom:1px solid var(--line); }}
    .workspace-chat-head h2 {{ margin:0; font-size:16px; }}
    #chat-toggle {{ background:#1c2740; color:var(--ink); padding:8px; display:inline-flex; align-items:center; justify-content:center; }}
    #chat-toggle svg {{ transform:rotate(180deg); }}
    .workspace-chat.chat-collapsed .chat-head-copy {{ display:none; }}
    .workspace-chat.chat-collapsed .workspace-chat-head {{ justify-content:center; padding:16px 8px; border-bottom:0; }}
    .workspace-chat.chat-collapsed #chat-toggle svg {{ transform:none; }}
    .workspace-chat-log {{ flex:1; overflow:auto; padding:8px 0 12px; display:grid; gap:0; align-content:start; background:#1a1d21; }}
    .chat-line {{ display:grid; grid-template-columns:36px minmax(0, 1fr); gap:8px; max-width:100%; padding:8px 16px; border-radius:0; background:transparent; }}
    .chat-line:hover {{ background:#222529; }}
    .chat-line.user {{ background:transparent; }}
    .chat-avatar {{ width:36px; height:36px; border-radius:4px; display:flex; align-items:center; justify-content:center; font-size:13px; font-weight:700; color:#fff; background:#1264a3; }}
    .chat-line.user .chat-avatar {{ background:#611f69; }}
    .chat-body {{ min-width:0; }}
    .chat-meta {{ display:flex; align-items:baseline; gap:8px; margin-bottom:2px; }}
    .chat-line .chat-who {{ display:inline; color:#fff; font-size:15px; font-weight:700; margin:0; }}
    .chat-time {{ color:#ababad; font-size:12px; }}
    .chat-text, .chat-body > div {{ color:#d1d2d3; font-size:15px; line-height:1.46; white-space:pre-wrap; }}
    .chat-text a {{ color:var(--teal); font-weight:700; }}
    .chat-actions, .chat-starters {{ display:flex; flex-wrap:wrap; gap:8px; margin-top:8px; }}
    .chat-actions button, .chat-actions a {{ border-radius:4px; padding:6px 12px; font-weight:700; }}
    .chat-actions a {{ display:inline-flex; align-items:center; background:var(--teal); color:#062016; text-decoration:none; }}
    .chat-actions button.secondary, .chat-actions a.secondary, .chat-starters button, .workspace-chat-head button {{ background:transparent; color:var(--ink); border:1px solid #565856; }}
    .chat-mode button:not(.secondary) {{ background:#007a5a; color:#fff; border-color:#007a5a; }}
    .chat-form {{
      display:grid; gap:10px; margin-top:8px; padding:12px; border:1px solid var(--line);
      border-radius:8px; background:var(--panel);
    }}
    .chat-form .chat-text {{ margin:0; }}
    .chat-form label, .chat-form fieldset {{ display:grid; gap:6px; margin:0; padding:0; border:0; font-size:13px; color:var(--muted); }}
    .chat-form legend {{ padding:0; color:var(--muted); font-size:13px; }}
    .chat-form .chat-check {{ display:flex; align-items:center; gap:8px; color:var(--ink); font-size:14px; }}
    .chat-form .chat-check input {{ width:auto; margin:0; }}
    .chat-form input, .chat-form select, .chat-form textarea, .workspace-chat-compose textarea {{
      width:100%; padding:8px 10px; border-radius:8px; border:1px solid var(--line); background:var(--field); color:var(--ink); font:inherit;
    }}
    .chat-form select {{ appearance:none; background-image:linear-gradient(45deg, transparent 50%, var(--muted) 50%), linear-gradient(135deg, var(--muted) 50%, transparent 50%); background-position:calc(100% - 16px) 50%, calc(100% - 11px) 50%; background-size:5px 5px, 5px 5px; background-repeat:no-repeat; padding-right:28px; }}
    .chat-starters-panel {{ display:grid; gap:8px; }}
    .chat-starters-head {{ display:flex; justify-content:space-between; align-items:center; gap:8px; }}
    .chat-starters-head span {{ color:var(--muted); font-size:13px; font-weight:700; }}
    .chat-starters-head button {{ background:#1c2740; color:var(--ink); border:0; padding:6px; display:inline-flex; align-items:center; justify-content:center; }}
    .chat-starters-panel.starters-minimized .chat-starters {{ display:none; }}
    .chat-starters-panel.starters-minimized #chat-starters-toggle svg {{ transform:rotate(180deg); }}
    .workspace-chat-compose {{ display:grid; gap:8px; padding:12px 16px 16px; border-top:1px solid var(--line); }}
    .workspace-chat-compose textarea {{ min-height:40px; max-height:72px; resize:vertical; }}
    .workspace-chat.chat-collapsed .workspace-chat-log,
    .workspace-chat.chat-collapsed .workspace-chat-compose {{ display:none; }}
    .workspace-chat.chat-collapsed {{ width:72px; }}
    .chat-empty {{ color:var(--muted); }}
    html.theme-light .workspace-chat-log {{ background:#fff; }}
    html.theme-light .chat-line:hover {{ background:#f8f8f8; }}
    html.theme-light .chat-line .chat-who {{ color:#1d1c1d; }}
    html.theme-light .chat-time {{ color:#616061; }}
    html.theme-light .chat-text, html.theme-light .chat-body > div {{ color:#1d1c1d; }}
    html.theme-light .chat-actions button.secondary, html.theme-light .chat-actions a.secondary, html.theme-light .chat-starters button,
    html.theme-light .chat-starters-head button, html.theme-light .workspace-chat-head button, html.theme-light #chat-toggle {{ background:#e8eef6; color:var(--ink); }}
    .tabs {{ display:flex; gap:16px; margin:24px 0; }}
    .tabs a {{ color:var(--muted); text-decoration:none; }}
    .tabs a.active {{ color:var(--ink); }}
    .sidebar .tabs {{ flex-direction:column; gap:6px; margin:12px 0 0; overflow:auto; flex:1; }}
    .sidebar .tabs a {{ display:flex; align-items:center; gap:10px; padding:10px 12px; border-radius:10px; }}
    .sidebar .tabs a.active {{ background:#1c2740; color:var(--ink); }}
    .sidebar .tab-icon {{ display:inline-flex; }}
    html.sidebar-collapsed .sidebar .tabs a, body.sidebar-collapsed .sidebar .tabs a {{ justify-content:center; padding:10px; }}
    .status-tabs {{ display:flex; gap:8px; margin:0 0 12px; }}
    .status-tabs button {{ background:#1c2740; color:var(--ink); }}
    .status-tabs button.active {{ background:var(--teal); color:#062016; }}
    .pager {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-top:16px; }}
    .pager .muted {{ margin:0 8px 0 0; }}
    .pager button {{ background:#1c2740; color:var(--ink); min-width:36px; padding:8px 10px; }}
    .pager button.active {{ background:var(--teal); color:#062016; }}
    .members-toolbar {{ display:flex; justify-content:space-between; align-items:center; gap:16px; margin:0 0 12px; }}
    .members-toolbar .status-tabs {{ margin:0; }}
    .members-toolbar h2 {{ margin:0; }}
    #provider {{ display:grid; grid-template-columns:1fr; gap:12px; max-width:none; }}
    .provider-row {{ margin:0; }}
    .provider-actions, .workspace-actions, .row-actions {{ display:flex; align-items:center; gap:14px; flex-wrap:wrap; }}
    .provider-actions .toggle-label, .workspace-actions .toggle-label {{ color:var(--muted); font-size:13px; }}
    .workspace-list {{ list-style:none; padding:0; margin:0; display:grid; gap:10px; }}
    .workspace-list li {{
      display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap;
      padding:10px 12px; border:1px solid var(--line); border-radius:12px;
    }}
    .workspace-list input {{ width:min(240px, 100%); }}
    #provider h2 {{ margin:0; }}
    #save-providers {{ justify-self:start; }}
    #user-search {{ width:min(280px, 100%); max-width:280px; margin:0; padding:0; background:transparent; border:0; }}
    .panel {{ background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:20px; margin-top:24px; }}
    .panel h2 {{ margin:0 0 16px; }}
    .panel form.filters {{ background:transparent; border:0; padding:0; margin:0 0 16px; }}
    .panel table {{ background:#0b1220; overflow:visible; }}
    form, .metrics article, table, #tenant {{ background:var(--panel); border:1px solid var(--line); border-radius:12px; }}
    form {{ display:grid; gap:12px; padding:16px; max-width:420px; }}
    .filters {{ max-width:none; grid-template-columns:repeat(auto-fit, minmax(160px, 1fr)); align-items:end; }}
    label {{ display:grid; gap:6px; font-size:13px; color:var(--muted); }}
    [hidden] {{ display:none !important; }}
    input, select, button {{ font:inherit; }}
    input, select {{ padding:10px 12px; border-radius:8px; border:1px solid var(--line); background:var(--field); color:var(--ink); }}
    input[readonly] {{ color:var(--muted); }}
    input[type="password"], input[name="base_url"], input[name="api_key"] {{
      background:var(--field); color:var(--ink); -webkit-text-fill-color:var(--ink);
    }}
    .settings-form {{ max-width:480px; margin-top:20px; }}
    .home-top h1 {{ margin:0 0 6px; font-size:32px; }}
    .kpi-grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(180px, 1fr)); gap:16px; margin-top:24px; }}
    .answer-grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(220px, 1fr)); gap:16px; margin-top:24px; }}
    .answer-card, .project-card {{
      background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:18px;
      display:grid; gap:8px; text-decoration:none; color:inherit; box-shadow:0 8px 24px rgba(0,0,0,.12);
    }}
    .answer-card span, .project-card span, .project-card small, .kpi-card small {{ color:var(--muted); font-size:13px; }}
    .answer-card strong, .project-card strong {{ font-size:22px; }}
    .project-grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(220px, 1fr)); gap:16px; }}
    .meter {{ display:block; height:8px; border-radius:999px; background:#1c2740; overflow:hidden; }}
    .meter b {{ display:block; height:100%; background:var(--teal); }}
    .kpi-card.attention, .pipeline-stage.blocked {{ border-color:#7f1d1d; }}
    .pipeline-stage.done {{ border-color:#166534; }}
    .kpi-card {{
      background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:18px 18px 16px;
      display:grid; gap:8px; box-shadow:0 8px 24px rgba(0,0,0,.12);
    }}
    .kpi-card span {{ color:var(--muted); font-size:13px; }}
    .kpi-card strong {{ font-size:32px; letter-spacing:-.03em; }}
    .kpi-card.failed strong {{ color:#f87171; }}
    a.kpi-card {{ text-decoration:none; color:inherit; }}
    .orch-board {{ margin-top:8px; }}
    .orch-head {{ display:flex; align-items:flex-start; justify-content:space-between; gap:16px; margin:0 0 18px; }}
    .orch-head h2 {{ margin:0 0 6px; font-size:28px; }}
    .orch-head p {{ margin:0 0 4px; }}
    .orch-head a {{ color:var(--teal); text-decoration:none; font-weight:600; white-space:nowrap; }}
    .orch-grid {{ display:grid; grid-template-columns:minmax(0, 1.25fr) minmax(260px, .85fr); gap:16px; }}
    .orch-steps {{ list-style:none; margin:0; padding:0 0 0 8px; display:grid; gap:12px; position:relative; }}
    .orch-steps::before {{
      content:""; position:absolute; left:21px; top:18px; bottom:18px; width:2px; background:#1e3a34;
    }}
    .orch-step {{
      display:grid; grid-template-columns:28px minmax(0, 1fr); gap:14px; align-items:center; position:relative;
    }}
    .orch-step a {{
      background:var(--panel); border:1px solid var(--line); border-radius:14px; padding:14px 16px;
      color:inherit; text-decoration:none; display:grid; gap:4px;
    }}
    .orch-step.current a {{ border-color:#3b82f6; box-shadow:0 0 0 1px rgba(59,130,246,.35); }}
    .orch-step.failed a {{ border-color:#7f1d1d; }}
    .orch-step small, .orch-activity-card small {{ color:var(--muted); font-size:13px; }}
    .orch-dot {{
      width:22px; height:22px; border-radius:999px; border:2px solid #334155; background:var(--bg, #0b1220);
      display:grid; place-items:center; font-size:12px; color:#062016; z-index:1;
    }}
    .orch-step.done .orch-dot, .orch-step.current .orch-dot {{ background:#22c55e; border-color:#22c55e; color:#062016; }}
    .orch-step.waiting .orch-dot, .orch-step.active .orch-dot {{ border-color:#3b82f6; color:#3b82f6; background:#0b1220; }}
    .orch-step.failed .orch-dot {{ border-color:#f87171; color:#f87171; background:#0b1220; }}
    .orch-activity {{
      background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:16px;
    }}
    .orch-activity h2 {{ margin:0 0 12px; font-size:18px; }}
    .orch-activity-card {{
      display:grid; grid-template-columns:36px minmax(0, 1fr) auto; gap:10px; align-items:center;
      padding:10px 0; border-bottom:1px solid var(--line); text-decoration:none; color:inherit;
    }}
    .orch-activity-card:last-child {{ border-bottom:0; padding-bottom:0; }}
    .orch-avatar {{
      width:36px; height:36px; border-radius:12px; background:#132033; display:grid; place-items:center;
      color:var(--teal); font-weight:700;
    }}
    .orch-activity-copy {{ display:grid; gap:2px; min-width:0; }}
    .orch-activity-meta {{ display:grid; justify-items:end; gap:6px; }}
    .orch-activity-meta time {{ color:var(--muted); font-size:12px; white-space:nowrap; }}
    .orch-status {{ width:8px; height:8px; border-radius:999px; background:#64748b; }}
    .orch-status.active, .orch-status.waiting {{ background:#22c55e; }}
    .orch-status.failed {{ background:#f87171; }}
    .agent-output {{
      margin-top:16px; background:#071018; border:1px solid var(--line); border-radius:16px; padding:16px 18px;
      font-family:ui-monospace, SFMono-Regular, Menlo, monospace;
    }}
    .agent-output h3 {{ margin:0 0 10px; font-size:16px; font-family:inherit; }}
    .agent-output p {{ margin:0 0 8px; color:#cbd5e1; }}
    .agent-output span {{ color:#60a5fa; }}
    .live-task {{ margin-top:24px; }}
    .live-slide {{ display:grid; grid-template-columns:40px minmax(0, 1fr) 40px; gap:12px; align-items:center; }}
    .live-track {{ min-height:148px; }}
    .live-card {{
      display:none; background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:20px;
      gap:8px;
    }}
    .live-card.active {{ display:grid; }}
    .live-card span, .live-card small {{ color:var(--muted); font-size:13px; }}
    .live-card strong {{ font-size:24px; }}
    .live-card a {{ color:var(--teal); text-decoration:none; font-weight:600; }}
    .live-nav {{ background:#1c2740; color:var(--ink); width:40px; height:40px; padding:0; }}
    .live-dots {{ display:flex; gap:8px; justify-content:center; margin-top:12px; }}
    .live-dots button {{ width:8px; height:8px; padding:0; border-radius:999px; background:#334155; }}
    .live-dots button.active {{ background:var(--teal); }}
    .jira-link {{ display:flex; align-items:center; gap:8px; flex-wrap:wrap; }}
    .jira-link input {{ width:110px; padding:6px 8px; }}
    .jira-link button {{ padding:6px 10px; }}
    .linkish {{ background:none; color:var(--teal); padding:0; font-weight:700; }}
    .history-tree, .history-tree ul {{ margin:8px 0 0 18px; padding:0; }}
    .history-tree li {{ margin:6px 0; }}
    #spec-history {{ margin-top:16px; }}
    #results {{ overflow-x:auto; }}
    .agent-name-form {{ display:grid; gap:12px; max-width:480px; }}
    .agent-name-form label {{ display:grid; gap:6px; }}
    @media (max-width: 900px) {{
      .orch-grid {{ grid-template-columns:1fr; }}
    }}
    .command-centre {{ display:grid; gap:18px; }}
    .command-head {{ display:flex; align-items:flex-start; justify-content:space-between; gap:16px; }}
    .command-head h2 {{ margin:0 0 6px; font-size:26px; }}
    .command-head p {{ margin:0; }}
    .command-head a {{ color:var(--teal); text-decoration:none; font-weight:600; }}
    .agent-overview {{ display:grid; grid-template-columns:repeat(3, minmax(0, 1fr)); gap:12px; }}
    .agent-card {{
      background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:14px 16px;
      display:grid; gap:6px; text-align:left; color:inherit; cursor:pointer;
    }}
    .agent-card.selected, .flow-node.selected {{ border-color:#3b82f6; box-shadow:0 0 0 1px rgba(59,130,246,.35); }}
    .agent-card.failed, .flow-node.failed {{ border-color:#7f1d1d; }}
    .agent-card.waiting, .flow-node.waiting {{ border-color:#b45309; }}
    .agent-card.active, .flow-node.active {{ border-color:#2563eb; }}
    .agent-card strong {{ font-size:18px; }}
    .agent-card small, .flow-node small, .command-panel small {{ color:var(--muted); font-size:12px; line-height:1.4; }}
    .flow-track {{ display:grid; grid-template-columns:repeat(6, minmax(0, 1fr)); gap:10px; position:relative; }}
    .flow-node {{
      background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:12px;
      display:grid; gap:6px; text-align:left; color:inherit; cursor:pointer; position:relative;
    }}
    .flow-node:not(:last-child)::after {{
      content:""; position:absolute; right:-10px; top:28px; width:10px; height:2px; background:#334155;
    }}
    .flow-gate {{ color:#fbbf24; font-size:11px; }}
    .command-split {{ display:grid; grid-template-columns:minmax(0, 1.2fr) minmax(260px, .8fr); gap:16px; }}
    .command-live-split {{ grid-template-columns:minmax(0, 1.15fr) minmax(320px, .85fr); align-items:start; }}
    .command-live-split .flow-track {{ grid-template-columns:repeat(2, minmax(0, 1fr)); }}
    .command-live-split .flow-node:not(:last-child)::after {{ display:none; }}
    .live-board-head {{ display:flex; align-items:center; justify-content:space-between; gap:12px; }}
    .live-board h4 {{ margin:8px 0 0; font-size:14px; }}
    .live-board-request {{ display:grid; gap:2px; margin:0; }}
    .live-progress {{ display:grid; grid-template-columns:minmax(0, 1fr) auto; gap:10px; align-items:center; }}
    .live-progress span {{ color:var(--muted); font-size:12px; }}
    .live-board.is-running {{ border-color:#1d4ed8; box-shadow:0 0 0 1px rgba(59,130,246,.25); }}
    .live-progress.running .meter b {{ background:#3b82f6; }}
    .live-step {{ margin:0; color:var(--ink); font-size:13px; line-height:1.4; }}
    .live-stages {{ list-style:none; margin:0; padding:0; display:grid; gap:8px; }}
    .live-stages li {{ display:grid; gap:2px; padding-left:16px; position:relative; }}
    .live-stages li::before {{
      content:""; position:absolute; left:0; top:6px; width:8px; height:8px; border-radius:999px; background:#64748b;
    }}
    .live-stages li.completed::before {{ background:#22c55e; }}
    .live-stages li.current::before {{ background:#3b82f6; }}
    .request-board-list {{ display:grid; gap:8px; }}
    .request-board-row {{
      display:grid; grid-template-columns:minmax(0, 1fr) auto auto; gap:10px; align-items:center;
      padding:8px 0; border-bottom:1px solid var(--line);
    }}
    .request-board-row:last-child {{ border-bottom:0; padding-bottom:0; }}
    .request-board-row small {{ display:block; }}
    .request-board-row a {{ color:var(--teal); text-decoration:none; font-weight:600; }}
    .command-panel {{ background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:16px; display:flex; flex-direction:column; gap:10px; min-width:0; }}
    .command-panel h3 {{ margin:0; font-size:18px; }}
    .command-meta {{ display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:8px 12px; }}
    .command-meta div {{ display:grid; gap:2px; }}
    .command-links {{ display:flex; flex-wrap:wrap; gap:10px; }}
    .command-links a {{ color:var(--teal); text-decoration:none; font-weight:600; }}
    .command-events {{ list-style:none; margin:0; padding:0; display:grid; gap:8px; }}
    .command-events li {{ display:grid; gap:2px; padding-bottom:8px; border-bottom:1px solid var(--line); }}
    .command-events li:last-child {{ border-bottom:0; padding-bottom:0; }}
    .output-tabs {{ display:flex; flex-wrap:wrap; gap:8px; }}
    .output-tabs button {{ background:#1c2740; color:var(--ink); }}
    .output-tabs button.active {{ background:var(--teal); color:#062016; }}
    .output-body {{ white-space:pre-wrap; color:#cbd5e1; font-family:ui-monospace, SFMono-Regular, Menlo, monospace; font-size:13px; }}
    .history-filters {{ display:flex; flex-wrap:wrap; gap:10px; align-items:end; }}
    .history-filters label {{ display:grid; gap:4px; font-size:13px; }}
    .history-table {{ width:100%; border-collapse:collapse; }}
    .history-table th, .history-table td {{ text-align:left; padding:8px 6px; border-bottom:1px solid var(--line); vertical-align:top; }}
    .command-actions {{ display:flex; flex-wrap:wrap; gap:8px; }}
    .command-actions button, .command-actions a {{ font:inherit; }}
    @media (max-width: 1100px) {{
      .agent-overview, .flow-track {{ grid-template-columns:repeat(2, minmax(0, 1fr)); }}
      .flow-node:not(:last-child)::after {{ display:none; }}
      .command-split, .command-live-split {{ grid-template-columns:1fr; }}
    }}
    @media (max-width: 700px) {{
      .agent-overview, .flow-track, .command-meta {{ grid-template-columns:1fr; }}
    }}
    .orch-kpis {{ display:grid; grid-template-columns:repeat(5, minmax(0, 1fr)); gap:12px; width:100%; }}
    .orch-kpi {{
      background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:14px 16px;
      color:inherit; text-decoration:none; display:grid; gap:6px;
    }}
    .orch-kpi span {{ color:var(--muted); font-size:13px; }}
    .orch-kpi strong {{ font-size:28px; }}
    .orch-kpi.passed {{ border-color:#14532d; }}
    .orch-kpi.running {{ border-color:#1d4ed8; }}
    .orch-kpi.failed {{ border-color:#7f1d1d; }}
    .orch-kpi.waiting {{ border-color:#b45309; }}
    .orch-main {{ display:grid; grid-template-columns:minmax(0, 1.45fr) minmax(280px, .7fr); gap:16px; align-items:start; }}
    .orch-queues {{ display:grid; grid-template-columns:repeat(3, minmax(0, 1fr)); gap:8px; margin:0 0 12px; }}
    .orch-queue {{ border:1px solid var(--line); border-radius:12px; padding:8px 10px; display:grid; gap:2px; background:#0d1522; }}
    .orch-queue small {{ color:var(--muted); }}
    .orch-lanes {{ display:grid; gap:12px; }}
    .orch-lane {{
      border:1px solid var(--line); border-radius:14px; padding:10px; display:grid; gap:8px; background:#0d1522;
    }}
    .orch-lane.is-running {{ border-color:#1d4ed8; }}
    .orch-lane-head {{ display:flex; justify-content:space-between; gap:8px; align-items:start; }}
    .orch-lane-head small, .orch-lane .muted {{ display:block; }}
    .orch-lane a {{ color:var(--teal); text-decoration:none; font-weight:600; }}
    .orch-flow {{ display:grid; grid-template-columns:repeat(6, minmax(0, 1fr)); gap:10px; width:100%; }}
    .orch-node {{
      background:#101827; border:1px solid var(--line); border-radius:16px; padding:12px 10px;
      display:grid; gap:4px; justify-items:center; text-align:center; color:inherit; cursor:pointer;
    }}
    .orch-node.current, .orch-node.selected {{ border-color:#3b82f6; box-shadow:0 0 0 1px rgba(59,130,246,.35); }}
    .orch-node.is-live {{
      border-color:#60a5fa; animation:orch-pulse 1.2s ease-in-out infinite;
    }}
    .orch-node.is-next {{ border-color:#1e3a5f; }}
    .orch-now {{ color:#93c5fd; font-weight:700; }}
    .orch-next {{ color:#fbbf24; font-weight:700; }}
    .orch-handover {{ margin:0; color:#93c5fd; font-size:13px; }}
    @keyframes orch-pulse {{
      0%, 100% {{ box-shadow:0 0 0 1px rgba(59,130,246,.35); }}
      50% {{ box-shadow:0 0 18px rgba(96,165,250,.85); border-color:#93c5fd; }}
    }}
    .orch-flow.is-running .orch-rail i.current, .orch-lane.is-running .orch-rail i.current, .live-board.is-running .live-stages li.current::before {{ animation:orch-pulse 1.2s ease-in-out infinite; }}
    @media (prefers-reduced-motion: reduce) {{
      .orch-node.is-live, .orch-flow.is-running .orch-rail i.current, .live-board.is-running .live-stages li.current::before {{ animation:none; }}
    }}
    .orch-node.failed {{ border-color:#7f1d1d; }}
    .orch-node.waiting {{ border-color:#b45309; }}
    .orch-node.completed {{ border-color:#14532d; }}
    .orch-state.completed, .orch-node.completed .orch-state {{ color:#86efac; }}
    .orch-rail i.completed {{ background:#22c55e; }}
    .orch-planet {{
      width:36px; height:36px; border-radius:999px; display:block;
      background:radial-gradient(circle at 30% 30%, #c4b5fd, #6d28d9);
    }}
    .orch-planet.planning {{ background:radial-gradient(circle at 30% 30%, #fde68a, #d97706); }}
    .orch-planet.development {{ background:radial-gradient(circle at 30% 30%, #93c5fd, #1d4ed8); }}
    .orch-planet.review {{ background:radial-gradient(circle at 30% 30%, #fca5a5, #b91c1c); }}
    .orch-planet.qa {{ background:radial-gradient(circle at 30% 30%, #fdba74, #c2410c); }}
    .orch-planet.reporting {{ background:radial-gradient(circle at 30% 30%, #fcd34d, #a16207); }}
    .orch-state {{ font-size:12px; font-weight:700; }}
    .orch-state.failed, .orch-node.failed .orch-state {{ color:#f87171; }}
    .orch-state.active, .orch-node.active .orch-state {{ color:#60a5fa; }}
    .orch-state.waiting, .orch-node.waiting .orch-state {{ color:#fbbf24; }}
    .orch-state.idle {{ color:#86efac; }}
    .orch-legend {{ display:flex; flex-wrap:wrap; gap:10px; font-size:12px; color:var(--muted); }}
    .orch-legend .passed {{ color:#86efac; }}
    .orch-legend .running {{ color:#60a5fa; }}
    .orch-legend .waiting {{ color:#fbbf24; }}
    .orch-legend .failed {{ color:#f87171; }}
    .orch-rail {{
      display:grid; grid-template-columns:repeat(6, minmax(0, 1fr)); gap:10px; align-items:center; position:relative; margin-top:8px;
    }}
    .orch-rail i {{
      width:10px; height:10px; border-radius:999px; background:#334155; justify-self:center; z-index:1;
    }}
    .orch-rail i.current {{ background:#3b82f6; box-shadow:0 0 0 4px rgba(59,130,246,.2); }}
    .orch-rail i.failed {{ background:#f87171; }}
    .orch-rail i.waiting {{ background:#fbbf24; }}
    .orch-rail i.active {{ background:#60a5fa; }}
    .orch-rail em {{
      grid-column:1 / -1; justify-self:center; font-style:normal; font-size:12px; color:#93c5fd;
      background:#132033; border:1px solid #1d4ed8; border-radius:999px; padding:4px 10px;
    }}
    .orch-mid {{ display:grid; grid-template-columns:minmax(0, 1.2fr) minmax(260px, .8fr); gap:16px; }}
    .orch-requests {{ display:grid; grid-template-columns:repeat(3, minmax(0, 1fr)); gap:16px; }}
    .orch-status {{
      display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:10px;
      width:100%; height:auto; min-height:max-content; border-radius:0; background:transparent;
    }}
    .orch-status-card {{
      background:#101827; border:1px solid var(--line); border-radius:14px; padding:12px;
      display:grid; gap:4px; text-align:left; color:inherit; cursor:pointer;
    }}
    .orch-status-card.selected {{ border-color:#3b82f6; }}
    .orch-status-card.failed {{ border-color:#7f1d1d; }}
    .orch-status-card.waiting {{ border-color:#b45309; }}
    .orch-status-card.active {{ border-color:#2563eb; }}
    .orch-approval, .orch-activity-row, .orch-attention, .orch-health {{
      display:grid; gap:4px; padding:8px 0; border-bottom:1px solid var(--line);
    }}
    .orch-approval {{ grid-template-columns:minmax(0, 1fr) auto; align-items:center; }}
    .orch-activity-row {{ grid-template-columns:12px minmax(0, 1fr); align-items:start; }}
    .orch-health {{ grid-template-columns:minmax(0, 1fr) auto; color:inherit; text-decoration:none; }}
    .orch-health .meter {{ grid-column:1 / -1; }}
    .orch-approval:last-child, .orch-activity-row:last-child, .orch-attention:last-child, .orch-health:last-child {{
      border-bottom:0; padding-bottom:0;
    }}
    .orch-approval small, .orch-activity-row small, .orch-attention small, .orch-health small, .orch-status-card small {{ display:block; }}
    .orch-approval a, .orch-attention a, .live-board-head a {{ color:var(--teal); text-decoration:none; font-weight:600; }}
    .orch-bottom {{ display:grid; grid-template-columns:minmax(0, 1.2fr) minmax(260px, .8fr); gap:16px; }}
    .live-stages li.failed::before {{ background:#f87171; }}
    .tag.running {{ background:#1e3a5f; color:#93c5fd; }}
    @media (max-width: 1500px) {{
      .orch-kpis {{ grid-template-columns:repeat(5, minmax(0, 1fr)); }}
      .orch-status {{ grid-template-columns:repeat(3, minmax(0, 1fr)); min-height:max-content; }}
      .orch-mid, .orch-bottom {{ grid-template-columns:1fr; }}
    }}
    @media (max-width: 1200px) {{
      .orch-requests {{ grid-template-columns:1fr; }}
    }}
    @media (max-width: 980px) {{
      .orch-flow {{ grid-template-columns:repeat(3, minmax(0, 1fr)); }}
      .orch-queues {{ grid-template-columns:repeat(2, minmax(0, 1fr)); }}
      .orch-main {{ grid-template-columns:1fr; }}
      .orch-rail {{ display:none; }}
    }}
    @media (max-width: 700px) {{
      .orch-kpis, .orch-flow, .orch-status, .orch-queues {{ grid-template-columns:1fr; }}
    }}
    .pipeline {{ margin-top:16px; }}
    .pipeline-row {{ display:grid; grid-template-columns:repeat(6, minmax(0, 1fr)); gap:12px; }}
    .pipeline-stage {{
      background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:16px;
      text-decoration:none; color:inherit; display:grid; gap:6px;
    }}
    .pipeline-stage strong {{ font-size:28px; }}
    .pipeline-stage small {{ color:var(--muted); font-size:12px; line-height:1.4; }}
    .timeline {{ margin:0; padding-left:18px; display:grid; gap:8px; }}
    .section-head {{ display:flex; align-items:flex-start; justify-content:space-between; gap:16px; margin:0 0 16px; }}
    .section-head h2 {{ margin:0 0 6px; font-size:18px; }}
    .section-head p {{ margin:0; }}
    .section-head a {{ color:var(--teal); text-decoration:none; font-weight:600; white-space:nowrap; }}
    .activity-feed {{ list-style:none; margin:0; padding:0; display:grid; }}
    .activity-item {{
      display:grid; grid-template-columns:12px minmax(0, 1.6fr) auto minmax(140px, auto) auto;
      gap:12px; align-items:center; padding:12px 0; border-bottom:1px solid var(--line);
    }}
    .activity-item:last-child {{ border-bottom:0; padding-bottom:0; }}
    .activity-dot {{ width:10px; height:10px; border-radius:999px; background:#94a3b8; }}
    .activity-dot.failed {{ background:#f87171; }}
    .activity-dot.passed {{ background:#22c55e; }}
    .activity-dot.skipped {{ background:#3b82f6; }}
    .activity-dot.pending {{ background:#fbbf24; }}
    .activity-copy {{ display:grid; gap:2px; min-width:0; }}
    .activity-copy a {{ color:inherit; text-decoration:none; font-weight:600; }}
    .activity-copy small {{ color:var(--muted); font-size:12px; }}
    .activity-item time {{ color:var(--muted); font-size:13px; white-space:nowrap; }}
    .activity-item > a {{ color:var(--teal); text-decoration:none; font-weight:600; }}
    @media (max-width: 900px) {{
      .pipeline-row {{ grid-template-columns:repeat(2, minmax(0, 1fr)); }}
      .pipeline-stage small {{ font-size:11px; }}
    }}
    .kpi-card small {{ display:block; line-height:1.4; }}
    .sparkline {{ width:100%; height:40px; display:block; }}
    .key-kpi {{ margin-top:24px; }}
    .key-kpi h2 {{ margin:0 0 6px; font-size:22px; }}
    .key-kpi > p {{ margin:0 0 8px; }}
    .kpi-chart {{ position:relative; }}
    .kpi-chart svg {{ width:100%; height:240px; display:block; color:var(--ink); }}
    .chart-legend {{ display:flex; gap:16px; flex-wrap:wrap; margin-top:12px; }}
    .chart-tooltip {{
      position:absolute; z-index:2; background:var(--panel); border:1px solid var(--line);
      border-radius:10px; padding:8px 10px; font-size:12px; pointer-events:none; box-shadow:0 8px 24px rgba(0,0,0,.18);
    }}
    .chart-grid {{ display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:16px; margin-top:16px; }}
    .chart-card, .table-card {{
      background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:20px;
      box-shadow:0 8px 24px rgba(0,0,0,.12);
    }}
    .chart-card h2, .table-card h2 {{ margin:0 0 6px; font-size:18px; }}
    .chart-card > p, .table-card > p {{ margin:0 0 16px; }}
    .bar-chart {{ display:grid; gap:14px; }}
    .bar-row {{ display:grid; grid-template-columns:minmax(110px, 150px) 1fr auto; gap:12px; align-items:center; }}
    .bar-label {{ color:var(--ink); font-size:13px; text-transform:capitalize; }}
    .bar-track {{ height:14px; border-radius:999px; background:#1c2740; overflow:hidden; }}
    .bar-fill {{ height:100%; border-radius:999px; min-width:0; }}
    .bar-value {{ color:var(--muted); font-size:13px; min-width:36px; text-align:right; }}
    .donut-wrap {{ display:flex; align-items:center; gap:24px; flex-wrap:wrap; }}
    .donut {{ width:180px; height:180px; border-radius:50%; display:grid; place-items:center; flex:0 0 auto; }}
    .donut-hole {{
      width:108px; height:108px; border-radius:50%; background:var(--panel);
      display:grid; place-items:center; text-align:center;
    }}
    .donut-hole strong {{ font-size:28px; }}
    .donut-hole span {{ color:var(--muted); font-size:12px; }}
    .donut-legend {{ list-style:none; margin:0; padding:0; display:grid; gap:8px; }}
    .donut-legend li {{ display:flex; align-items:center; gap:8px; color:var(--ink); font-size:13px; text-transform:capitalize; }}
    .legend-swatch {{ width:10px; height:10px; border-radius:999px; display:inline-block; }}
    .table-card {{ margin-top:16px; overflow-x:auto; }}
    .table-card table {{ background:transparent; border:0; border-radius:0; }}
    .review-list {{ display:grid; gap:16px; margin-top:16px; }}
    .review-card {{ margin-top:0; }}
    .review-head h2 {{ margin:0 0 10px; }}
    .review-meta {{ display:flex; flex-wrap:wrap; gap:8px 12px; align-items:center; margin:0 0 16px; color:var(--muted); }}
    .review-box {{ display:grid; gap:12px; }}
    .review-box textarea {{
      width:100%; min-height:88px; resize:vertical; padding:10px 12px; border-radius:8px;
      border:1px solid var(--line); background:var(--field); color:var(--ink); font:inherit;
    }}
    .review-actions {{ display:flex; flex-wrap:wrap; gap:10px; align-items:center; }}
    .review-change, .review-reviewed {{ background:#1c2740; color:var(--ink); }}
    .review-actions button:disabled {{ opacity:.45; cursor:not-allowed; }}
    .review-open {{ color:var(--teal); font-weight:700; text-decoration:none; background:transparent; padding:0; }}
    .spec-side {{
      position:fixed; top:0; right:400px; width:min(720px, calc(100vw - 520px)); height:100vh;
      background:var(--panel); border-left:1px solid var(--line); z-index:15; overflow:hidden;
      padding:0; box-shadow:-12px 0 32px rgba(0,0,0,.28); display:flex; flex-direction:column;
    }}
    .spec-side[hidden] {{ display:none; }}
    body.chat-collapsed .spec-side {{ right:72px; width:min(720px, calc(100vw - 160px)); }}
    .spec-side-head {{ display:flex; justify-content:space-between; align-items:center; gap:12px; margin:0; padding:16px 20px; border-bottom:1px solid var(--line); }}
    .spec-side-head h2 {{ margin:0; font-size:18px; }}
    .spec-side-actions {{ display:flex; align-items:center; gap:8px; }}
    .spec-side-head .secondary, .spec-side-actions a {{ background:#1c2740; color:var(--ink); text-decoration:none; border-radius:8px; padding:8px 12px; font-weight:700; }}
    .spec-side-actions a[hidden] {{ display:none; }}
    .spec-side-body, #spec-side-body {{ flex:1; min-height:0; display:flex; flex-direction:column; overflow:auto; }}
    .spec-side-note {{ margin:16px 20px; }}
    .spec-prd {{ flex:1 1 auto; width:100%; min-height:0; height:auto; border:0; background:#f3f0e8; }}
    .spec-side-history {{ flex:0 0 auto; max-height:28vh; overflow:auto; padding:8px 16px 12px; border-top:1px solid var(--line); background:var(--panel); }}
    .spec-side-history summary {{ cursor:pointer; font-weight:700; }}
    .spec-side-history .history-tree {{ margin-top:8px; }}
    .share-cell {{ display:flex; align-items:center; gap:10px; }}
    .share-track {{ width:88px; height:8px; border-radius:999px; background:#1c2740; overflow:hidden; }}
    .share-fill {{ height:100%; background:var(--teal); }}
    @media (max-width: 900px) {{
      .chart-grid {{ grid-template-columns:1fr; }}
      .sidebar {{ width:72px; }}
      .sidebar-brand, .tab-label {{ display:none; }}
      .sidebar-head {{ justify-content:center; padding:0; }}
      .sidebar .tabs a, .sidebar-foot a, .sidebar-foot button {{ justify-content:center; padding:10px; }}
      body.with-sidebar main {{ margin:20px 12px 48px; }}
      body.with-chat {{ flex-wrap:nowrap; }}
      body.with-chat main {{ margin-right:8px; }}
      .workspace-chat {{ width:min(320px, 42vw); }}
      .workspace-chat.chat-collapsed {{ width:56px; }}
      .spec-side, body.chat-collapsed .spec-side {{ right:0; width:100%; }}
      .filters {{ grid-template-columns:1fr; }}
      .bar-row {{ grid-template-columns:minmax(90px, 120px) 1fr auto; }}
      .kpi-grid {{ grid-template-columns:repeat(2, minmax(0, 1fr)); }}
      .share-track {{ width:48px; }}
      .table-card th, .table-card td {{ padding:8px; }}
      .activity-item {{ grid-template-columns:12px minmax(0, 1fr) auto; }}
      .activity-item time, .activity-item > a {{ grid-column:2 / -1; }}
    }}
    @media (max-width: 640px) {{
      body.with-chat {{ padding-bottom:min(70vh, 560px); }}
      body.with-chat.chat-collapsed {{ padding-bottom:56px; }}
      .workspace-chat {{
        position:fixed; left:72px; right:0; top:auto; bottom:0; width:auto;
        height:min(70vh, 560px); max-height:70vh; z-index:8;
        border-left:0; border-top:1px solid var(--line);
      }}
      .workspace-chat-log {{ min-height:120px; }}
      .workspace-chat.chat-collapsed {{ width:auto; height:56px; max-height:56px; }}
    }}
    input:-webkit-autofill, input:-webkit-autofill:hover, input:-webkit-autofill:focus {{
      -webkit-box-shadow:0 0 0 1000px #0b1220 inset; -webkit-text-fill-color:#e8edf5; caret-color:#e8edf5;
    }}
    button {{ padding:10px 14px; border:0; border-radius:8px; background:var(--teal); color:#062016; font-weight:700; cursor:pointer; }}
    button:disabled {{ opacity:.45; cursor:not-allowed; }}
    #sidebar-toggle {{ background:#1c2740; color:var(--ink); padding:8px; display:inline-flex; align-items:center; justify-content:center; }}
    .tip {{ position:relative; display:inline-flex; align-items:center; }}
    .tip:has(button:disabled) {{ cursor:not-allowed; }}
    .tip button:disabled {{ pointer-events:none; }}
    .tip[data-tip]:hover::after {{
      content:attr(data-tip); position:absolute; left:50%; bottom:calc(100% + 8px);
      transform:translateX(-50%); background:#1c2740; color:var(--ink); border:1px solid var(--line);
      border-radius:8px; padding:6px 10px; font-size:12px; font-weight:500; white-space:nowrap;
      z-index:8; pointer-events:none;
    }}
    .row-actions {{ display:flex; gap:14px; align-items:center; }}
    button.text-action {{ padding:0; background:none; color:var(--teal); font-weight:500; border-radius:0; font-family:inherit; }}
    button.text-action:hover {{ text-decoration:underline; }}
    button.text-action:disabled {{ opacity:.45; cursor:not-allowed; text-decoration:none; }}
    button.text-action.remove {{ color:#f87171; }}
    button.icon-action {{ background:none; color:#f87171; padding:4px; display:inline-flex; align-items:center; }}
    button.icon-action:hover {{ color:#fca5a5; }}
    button.icon-action.edit {{ color:var(--teal); }}
    button.icon-action.edit:hover {{ color:var(--ink); }}
    .team-name-input {{ width:min(220px, 100%); }}
    .team-picks {{ display:flex; flex-wrap:wrap; gap:8px 14px; min-height:42px; align-items:center;
      padding:8px 12px; border-radius:8px; border:1px solid var(--line); background:#0b1220; }}
    .team-picks label {{ display:inline-flex; align-items:center; gap:6px; color:var(--ink); font-size:13px; }}
    .team-picks input {{ width:auto; }}
    table.route-table, table.route-table tbody, table.route-table tr, table.route-table td {{ overflow:visible; }}
    table.route-table td {{ vertical-align:middle; }}
    table.route-table .route-model {{ display:flex; align-items:center; gap:8px; }}
    table.route-table [data-route-model] {{ width:320px; min-width:320px; max-width:320px; flex:0 0 320px; }}
    table.route-table [data-route-name] {{ width:min(180px, 100%); }}
    table.route-table small {{ color:var(--muted); }}
    table.route-table [data-route-model] .muted {{ margin:0; }}
    table.route-table button[data-save-route] {{ flex:0 0 auto; }}
    table.route-table tr {{ position:relative; }}
    .multi-select {{ position:relative; z-index:1; width:320px; min-width:320px; max-width:320px; }}
    .multi-select.open {{ z-index:12; }}
    .multi-select-toggle {{
      width:100%; text-align:left; background:#0b1220; color:var(--ink); border:1px solid var(--line);
      font-weight:500; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;
    }}
    .multi-select-menu {{
      position:fixed; z-index:30; left:0; top:0;
      background:#0b1220; border:1px solid var(--line); border-radius:8px; padding:8px;
      display:grid; gap:6px; max-height:220px; overflow:auto;
    }}
    .multi-select-menu[hidden] {{ display:none; }}
    .multi-select-menu label {{ display:flex; align-items:center; gap:8px; color:var(--ink); font-size:13px; }}
    .multi-select-menu input {{ width:auto; }}
    .usage-graph {{ display:grid; gap:10px; margin-top:12px; }}
    .usage-row {{
      position:relative; display:grid; grid-template-columns:minmax(140px, 220px) 1fr auto;
      gap:12px; align-items:center;
    }}
    .usage-label {{ color:var(--ink); font-size:13px; }}
    .usage-track {{ height:12px; border-radius:999px; background:#1c2740; overflow:hidden; }}
    .usage-fill {{ height:100%; border-radius:999px; min-width:0; }}
    .usage-fill.none {{ width:0; background:transparent; }}
    .usage-fill.low {{ background:#3b82f6; }}
    .usage-fill.mid {{ background:#22c55e; }}
    .usage-fill.high {{ background:#2ee6a6; }}
    .usage-value {{ color:var(--muted); font-size:12px; min-width:72px; text-align:right; }}
    .usage-tip {{
      display:none; position:absolute; left:220px; bottom:calc(100% + 8px);
      background:var(--panel); color:var(--ink); border:1px solid var(--line);
      border-radius:8px; padding:8px 10px; font-size:12px; font-weight:500;
      z-index:8; pointer-events:none; min-width:220px; max-width:min(420px, 70vw);
    }}
    .usage-tip strong, .usage-tip div {{ display:block; }}
    .usage-row:hover .usage-tip {{ display:grid; gap:4px; }}
    .tag {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:600; }}
    .tag.pending {{ background:#1c2740; color:var(--ink); }}
    .tag.revoked {{ background:#3f1d24; color:#f87171; }}
    .tag.removed {{ background:#3f1d24; color:#f87171; }}
    .tag.expired {{ background:#3f1d24; color:#f87171; }}
    #scope {{ max-width:720px; }}
    #filter-context {{ margin:12px 0 0; max-width:920px; }}
    .metric-group {{ margin-top:28px; }}
    .metric-group h2 {{ margin:0 0 6px; }}
    .metric-group > p {{ margin:0 0 12px; }}
    .metrics {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(220px, 1fr)); gap:12px; margin:0; }}
    .metrics article {{ padding:16px; display:grid; gap:6px; }}
    .metrics strong {{ font-size:28px; }}
    .metrics small {{ display:block; line-height:1.4; }}
    .status-line {{ margin:12px 0 0; }}
    .tag.passed {{ background:#123524; color:#86efac; }}
    .tag.failed {{ background:#3f1d24; color:#f87171; }}
    .tag.skipped {{ background:#1e3a5f; color:#93c5fd; }}
    table {{ width:100%; border-collapse:collapse; overflow:hidden; }}
    th, td {{ text-align:left; padding:10px 12px; border-bottom:1px solid var(--line); font-size:14px; vertical-align:middle; }}
    #teams td .row-actions {{ display:flex; align-items:center; justify-content:flex-end; gap:14px; }}
    .error {{ color:#ef4444; }}
    .form-error {{
      margin:0; padding:10px 12px; border-radius:8px; border:1px solid #7f1d1d;
      background:#3f1d24; color:#fecaca; font-size:13px; line-height:1.4;
    }}
    .hint {{ margin:0; color:var(--muted); font-size:12px; }}
    input.invalid {{ border-color:#ef4444; }}
    .field-error {{
      margin:6px 0 0; padding:8px 10px; border-radius:8px; border:1px solid #7f1d1d;
      background:#3f1d24; color:#fecaca; font-size:12px; line-height:1.4;
    }}
    html.theme-light .field-error {{ background:#fde8e8; color:#9b1c1c; border-color:#f5c2c2; }}
    .theme-row {{ display:flex; align-items:center; gap:10px; color:var(--muted); font-size:13px; }}
    .theme-row .switch {{ margin:0; }}
    section {{ margin-top:28px; }}
    #tenant {{ padding:16px; }}
    .matrix-wrap {{ overflow:auto; border:1px solid var(--line); border-radius:16px; background:var(--panel); }}
    table.matrix {{ width:100%; min-width:980px; border:0; border-radius:0; }}
    table.matrix th, table.matrix td {{ vertical-align:middle; }}
    table.matrix thead th {{ position:sticky; top:0; background:#0d1628; z-index:1; }}
    table.matrix tbody th {{ width:280px; font-weight:500; }}
    table.matrix td {{ text-align:center; }}
    table.matrix tr.group th {{ background:#0b1220; color:var(--teal); font-size:12px; letter-spacing:.08em; text-transform:uppercase; }}
    .perm {{ display:grid; gap:4px; }}
    .perm span {{ color:var(--muted); font-size:12px; font-weight:400; }}
    .perm em, .role-head em {{ color:#eab308; font-style:normal; font-size:11px; font-weight:700; letter-spacing:.04em; text-transform:uppercase; }}
    .role-head {{ display:grid; gap:6px; justify-items:center; }}
    .role-head span {{ color:var(--muted); font-size:12px; font-weight:500; }}
    .role-head button {{ padding:6px 10px; font-size:12px; }}
    .switch {{ display:inline-flex; justify-content:center; align-items:center; margin:0; }}
    .switch input {{ position:absolute; opacity:0; width:1px; height:1px; }}
    .switch span {{ width:38px; height:22px; border-radius:999px; background:#243049; position:relative; transition:background .15s ease; }}
    .switch span::after {{ content:""; position:absolute; top:3px; left:3px; width:16px; height:16px; border-radius:50%; background:#d7deea; transition:transform .15s ease; }}
    .switch input:checked + span {{ background:var(--teal); }}
    .switch input:checked + span::after {{ transform:translateX(16px); background:#062016; }}
    .switch input:disabled + span {{ opacity:.55; }}
    .switch input:focus-visible + span {{ outline:2px solid var(--teal); outline-offset:2px; }}
    .modal {{ position:fixed; inset:0; background:rgba(4,8,16,.72); display:grid; place-items:center; z-index:20; padding:16px; }}
    .modal[hidden] {{ display:none; }}
    .modal-card {{ width:min(420px, 100%); background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:20px; }}
    .modal-card h2 {{ margin:0 0 8px; font-size:20px; }}
    .modal-card p {{ margin:0; color:var(--muted); }}
    .modal-card label {{ display:grid; gap:6px; margin-top:14px; }}
    .modal-card input {{ width:100%; padding:8px 10px; border-radius:8px; border:1px solid var(--line); background:var(--field); color:var(--ink); font:inherit; }}
    .modal-actions {{ display:flex; justify-content:flex-end; gap:8px; margin-top:20px; }}
    .modal-actions .secondary {{ background:#1c2740; color:var(--ink); }}
    html.theme-light .sidebar .tabs a.active, html.theme-light .sidebar-foot a.active,
    html.theme-light .sidebar-foot button, html.theme-light #sidebar-toggle,
    html.theme-light .status-tabs button, html.theme-light .pager button, html.theme-light .usage-track,
    html.theme-light .bar-track, html.theme-light .share-track,
    html.theme-light .modal-actions .secondary {{ background:#e8eef6; color:var(--ink); }}
    html.theme-light .kpi-card, html.theme-light .chart-card, html.theme-light .table-card {{
      box-shadow:0 8px 24px rgba(18,32,51,.06);
    }}
    html.theme-light .panel table, html.theme-light table.matrix thead th,
    html.theme-light table.matrix tr.group th, html.theme-light .multi-select-toggle,
    html.theme-light .multi-select-menu, html.theme-light .team-picks {{ background:var(--field); }}
    html.theme-light .tag.pending {{ background:#e8eef6; color:var(--ink); }}
    html.theme-light .tag.passed {{ background:#dcfce7; color:#166534; }}
    html.theme-light .tag.failed {{ background:#fee2e2; color:#b91c1c; }}
    html.theme-light .tag.skipped {{ background:#dbeafe; color:#1d4ed8; }}
    html.theme-light .kpi-card.failed strong {{ color:#dc2626; }}
    html.theme-light .chart-tooltip {{ background:#fff; }}
  </style>
</head>
<body class="{layout}">
  {nav}
  <main>
    {body}
  </main>
  {aside}
  {modal}
  <script>{form_script}{sidebar_script}{script}</script>
</body>
</html>"""
