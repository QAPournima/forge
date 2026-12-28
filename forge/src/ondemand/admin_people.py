"""Organisation, workspace, user, invitation, and role management."""

from __future__ import annotations

import hashlib
import html
import re
import secrets
from datetime import datetime, timedelta, timezone

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
INVITE_HOURS = 1
PASSWORD_RULE = "Use a password of at least 10 characters, 1 capital letter, and 1 special character."


def _team_ids_from_body(body: dict) -> list[int]:
    raw = body.get("team_ids")
    if raw is None and body.get("team_id") not in (None, ""):
        raw = [body.get("team_id")]
    ids = []
    for item in raw or []:
        try:
            team_id = int(item)
        except (TypeError, ValueError):
            continue
        if team_id not in ids:
            ids.append(team_id)
    return ids


def _password_meets_rule(password: str) -> bool:
    return (
        len(password) >= 10
        and any(ch.isupper() for ch in password)
        and any(not ch.isalnum() for ch in password)
    )

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from ondemand.access import (
    ADMINISTRATION_PERMISSIONS,
    AI_PERMISSIONS,
    PERMISSIONS,
    PRODUCTION_PERMISSIONS,
    ROLES,
    SUPER_ADMIN_ROLE,
    can_add_users,
    can_administer,
    can_assign_role,
    can_edit_role,
    has_permission,
    permission_keys,
    restricted_permissions_for,
    seed_organisation_roles,
    assignable_roles,
    editable_roles,
)
from ondemand.admin import _audit, _require_user, _session_user, hash_password


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _slug(value: str) -> str:
    cleaned = "".join(ch.lower() if ch.isalnum() else "-" for ch in value).strip("-")
    return cleaned or "item"


def _invite_result(request: Request, email: str, token: str) -> dict:
    accept_path = f"/admin/invite?token={token}"
    public_url = ""
    try:
        from os import environ
        public_url = environ.get("PUBLIC_URL", "").rstrip("/")
    except Exception:
        public_url = ""
    if not public_url:
        public_url = str(request.base_url).rstrip("/")
    accept_url = f"{public_url}{accept_path}"
    emailed = False
    if public_url:
        from ondemand.invite_mail import send_invitation
        emailed = send_invitation(email, accept_url)
    return {
        "ok": True,
        "email": email,
        "accept_path": accept_path,
        "accept_url": accept_url,
        "emailed": emailed,
        "note": (
            "Invitation email sent. This link expires in 1 hour."
            if emailed
            else "Email delivery is not configured. Share this accept link with the invited person. This link expires in 1 hour."
        ),
    }


def _deny(message: str = "You do not have permission to do that.") -> JSONResponse:
    return JSONResponse({"error": message}, status_code=403)


def _need(store, user, permission: str):
    with store._lock:
        allowed = has_permission(store.conn, user["organisation_id"], user["role_key"], permission)
    if not allowed:
        return _deny()
    return None


def _need_users(user):
    if not can_add_users(user["role_key"]):
        return _deny()
    return None


def mount_people(app: FastAPI, store) -> None:
    @app.get("/admin/users", response_class=HTMLResponse)
    def users_page(request: Request):
        return _gated_page(store, request, "Users", _users_body(), _users_script())

    @app.get("/admin/roles", response_class=HTMLResponse)
    def roles_page(request: Request):
        return _gated_page(store, request, "Roles", _roles_body(), _roles_script())

    @app.get("/admin/workspaces", response_class=HTMLResponse)
    def workspaces_page(request: Request):
        return _gated_page(store, request, "Workspaces", _workspaces_body(), _workspaces_script())

    @app.get("/admin/invite", response_class=HTMLResponse)
    def invite_page(token: str = ""):
        return HTMLResponse(_invite_page(token))

    @app.get("/api/admin/users")
    def list_users(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need_users(user)
        if denied:
            return denied
        with store._lock:
            rows = store.conn.execute(
                """SELECT u.id, u.email, u.status, m.role_key, m.workspace_id,
                          (SELECT GROUP_CONCAT(t.name, ', ')
                           FROM team_members tm
                           JOIN teams t ON t.id = tm.team_id
                           WHERE tm.user_id = u.id AND t.organisation_id = m.organisation_id
                             AND COALESCE(t.status, 'active') = 'active') AS teams
                   FROM memberships m
                   JOIN users u ON u.id = m.user_id
                   WHERE m.organisation_id = ?
                   ORDER BY u.email""",
                (user["organisation_id"],),
            ).fetchall()
            invites = store.conn.execute(
                """SELECT i.id, i.email, i.role_key, i.status, i.expires_at, i.created_at,
                          i.team_id,
                          COALESCE(
                            (SELECT GROUP_CONCAT(t.name, ', ')
                             FROM invitation_teams it
                             JOIN teams t ON t.id = it.team_id
                             WHERE it.invitation_id = i.id),
                            t.name
                          ) AS team_name
                   FROM invitations i
                   LEFT JOIN teams t ON t.id = i.team_id
                   WHERE i.organisation_id = ? ORDER BY i.id DESC""",
                (user["organisation_id"],),
            ).fetchall()
        return {
            "users": [dict(row) for row in rows],
            "invitations": [dict(row) for row in invites],
            "actor_role": user["role_key"],
            "assignable_roles": list(assignable_roles(user["role_key"])),
            "can_change_roles": user["role_key"] != "developer",
        }

    @app.post("/api/admin/invitations")
    async def create_invitation(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need_users(user)
        if denied:
            return denied
        body = await request.json()
        email = str(body.get("email") or "").strip().lower()
        role_key = str(body.get("role_key") or "viewer")
        if not can_assign_role(user["role_key"], role_key):
            return JSONResponse({"error": "You cannot assign that role."}, status_code=403)
        workspace_id = body.get("workspace_id")
        if not EMAIL_PATTERN.match(email):
            return JSONResponse({"error": "Enter a valid email address."}, status_code=400)
        team_ids = _team_ids_from_body(body)
        if not team_ids:
            return JSONResponse({"error": "Select a team."}, status_code=400)
        team_id = team_ids[0]
        token = secrets.token_urlsafe(24)
        now = _now()
        expires = (now + timedelta(hours=INVITE_HOURS)).isoformat()
        with store._lock:
            role = store.conn.execute(
                "SELECT 1 FROM roles WHERE organisation_id = ? AND role_key = ?",
                (user["organisation_id"], role_key),
            ).fetchone()
            if role is None:
                return JSONResponse({"error": "That role is not available."}, status_code=400)
            for candidate in team_ids:
                team = store.conn.execute(
                    """SELECT id FROM teams
                       WHERE id = ? AND organisation_id = ? AND COALESCE(status, 'active') = 'active'""",
                    (candidate, user["organisation_id"]),
                ).fetchone()
                if team is None:
                    return JSONResponse({"error": "Select a team."}, status_code=400)
            store.conn.execute(
                """UPDATE invitations SET status = 'expired'
                   WHERE organisation_id = ? AND email = ? AND status = 'pending' AND expires_at <= ?""",
                (user["organisation_id"], email, now.isoformat()),
            )
            pending = store.conn.execute(
                """SELECT 1 FROM invitations
                   WHERE organisation_id = ? AND email = ? AND status = 'pending'""",
                (user["organisation_id"], email),
            ).fetchone()
            if pending:
                return JSONResponse({"error": "That email already has a pending invitation."}, status_code=400)
            store.conn.execute(
                """INSERT INTO invitations (
                    organisation_id, workspace_id, email, role_key, team_id, token_hash, status,
                    invited_by, expires_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)""",
                (
                    user["organisation_id"], workspace_id, email, role_key, team_id, _token_hash(token),
                    user["user_id"], expires, _now().isoformat(),
                ),
            )
            invitation_id = store.conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
            for candidate in team_ids:
                store.conn.execute(
                    "INSERT OR IGNORE INTO invitation_teams (invitation_id, team_id) VALUES (?, ?)",
                    (invitation_id, candidate),
                )
            _audit(store, user["organisation_id"], user["user_id"], "invitation_created", email, role_key)
            store.conn.commit()
        return _invite_result(request, email, token)

    @app.post("/api/admin/invitations/{invitation_id}/revoke")
    def revoke_invitation(invitation_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need_users(user)
        if denied:
            return denied
        with store._lock:
            row = store.conn.execute(
                "SELECT id, email, status FROM invitations WHERE id = ? AND organisation_id = ?",
                (invitation_id, user["organisation_id"]),
            ).fetchone()
            if row is None:
                return JSONResponse({"error": "No such invitation."}, status_code=404)
            store.conn.execute(
                "UPDATE invitations SET status = 'revoked' WHERE id = ?", (invitation_id,)
            )
            _audit(store, user["organisation_id"], user["user_id"], "invitation_revoked", row["email"])
            store.conn.commit()
        return {"ok": True}

    @app.post("/api/admin/invitations/{invitation_id}/resend")
    async def resend_invitation(invitation_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need_users(user)
        if denied:
            return denied
        try:
            body = await request.json()
        except Exception:
            body = {}
        token = secrets.token_urlsafe(24)
        now = _now()
        expires = (now + timedelta(hours=INVITE_HOURS)).isoformat()
        with store._lock:
            row = store.conn.execute(
                """SELECT id, email, role_key, status, team_id, expires_at FROM invitations
                   WHERE id = ? AND organisation_id = ?""",
                (invitation_id, user["organisation_id"]),
            ).fetchone()
            if row is None:
                return JSONResponse({"error": "No such invitation."}, status_code=404)
            expired = row["status"] == "expired" or (row["status"] == "pending" and row["expires_at"] <= now.isoformat())
            if row["status"] != "revoked" and not expired:
                return JSONResponse({"error": "Only a revoked or expired invitation can be resent."}, status_code=400)
            if not can_assign_role(user["role_key"], row["role_key"]):
                return JSONResponse({"error": "You cannot assign that role."}, status_code=403)
            try:
                team_id = int(body.get("team_id") or row["team_id"])
            except (TypeError, ValueError):
                return JSONResponse({"error": "Select a team to resend this invitation."}, status_code=400)
            team = store.conn.execute(
                """SELECT id FROM teams
                   WHERE id = ? AND organisation_id = ? AND COALESCE(status, 'active') = 'active'""",
                (team_id, user["organisation_id"]),
            ).fetchone()
            if team is None:
                return JSONResponse({"error": "Select a team to resend this invitation."}, status_code=400)
            pending = store.conn.execute(
                """SELECT 1 FROM invitations
                   WHERE organisation_id = ? AND email = ? AND status = 'pending' AND id != ?""",
                (user["organisation_id"], row["email"], invitation_id),
            ).fetchone()
            if pending:
                return JSONResponse({"error": "That email already has a pending invitation."}, status_code=400)
            store.conn.execute(
                """UPDATE invitations
                   SET status = 'pending', token_hash = ?, expires_at = ?, invited_by = ?, team_id = ?
                   WHERE id = ?""",
                (_token_hash(token), expires, user["user_id"], team_id, invitation_id),
            )
            store.conn.execute(
                "INSERT OR IGNORE INTO invitation_teams (invitation_id, team_id) VALUES (?, ?)",
                (invitation_id, team_id),
            )
            _audit(store, user["organisation_id"], user["user_id"], "invitation_resent", row["email"], row["role_key"])
            store.conn.commit()
        return _invite_result(request, row["email"], token)

    @app.post("/api/admin/invitations/accept")
    async def accept_invitation(request: Request):
        body = await request.json()
        token = str(body.get("token") or "")
        password = str(body.get("password") or "")
        if not token or not _password_meets_rule(password):
            return JSONResponse({"error": PASSWORD_RULE}, status_code=400)
        now = _now().isoformat()
        with store._lock:
            invite = store.conn.execute(
                "SELECT * FROM invitations WHERE token_hash = ?", (_token_hash(token),)
            ).fetchone()
            if invite is None or invite["status"] not in {"pending", "expired"}:
                return JSONResponse({"error": "This invitation is not valid."}, status_code=400)
            if invite["status"] == "expired" or invite["expires_at"] <= now:
                if invite["status"] == "pending":
                    store.conn.execute("UPDATE invitations SET status = 'expired' WHERE id = ?", (invite["id"],))
                    store.conn.commit()
                return JSONResponse({"error": "This invitation link has expired."}, status_code=400)
            existing = store.conn.execute("SELECT id FROM users WHERE email = ?", (invite["email"],)).fetchone()
            if existing:
                user_id = existing["id"]
                store.conn.execute(
                    "UPDATE users SET password_hash = ?, status = 'active' WHERE id = ?",
                    (hash_password(password), user_id),
                )
            else:
                store.conn.execute(
                    "INSERT INTO users (email, password_hash, status, created_at) VALUES (?, ?, 'active', ?)",
                    (invite["email"], hash_password(password), now),
                )
                user_id = store.conn.execute("SELECT id FROM users WHERE email = ?", (invite["email"],)).fetchone()["id"]
            membership = store.conn.execute(
                """SELECT id FROM memberships
                   WHERE user_id = ? AND organisation_id = ?""",
                (user_id, invite["organisation_id"]),
            ).fetchone()
            if membership is None:
                store.conn.execute(
                    """INSERT INTO memberships (user_id, organisation_id, workspace_id, role_key, created_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (user_id, invite["organisation_id"], invite["workspace_id"], invite["role_key"], now),
                )
            team_ids = [
                row["team_id"]
                for row in store.conn.execute(
                    "SELECT team_id FROM invitation_teams WHERE invitation_id = ?",
                    (invite["id"],),
                ).fetchall()
            ]
            if not team_ids and invite["team_id"]:
                team_ids = [invite["team_id"]]
            for candidate in team_ids:
                team = store.conn.execute(
                    "SELECT id FROM teams WHERE id = ? AND organisation_id = ?",
                    (candidate, invite["organisation_id"]),
                ).fetchone()
                if team is not None:
                    store.conn.execute(
                        "INSERT OR IGNORE INTO team_members (team_id, user_id) VALUES (?, ?)",
                        (candidate, user_id),
                    )
            store.conn.execute("UPDATE invitations SET status = 'accepted' WHERE id = ?", (invite["id"],))
            _audit(store, invite["organisation_id"], user_id, "invitation_accepted", invite["email"])
            store.conn.commit()
        return {"ok": True, "email": invite["email"]}

    @app.post("/api/admin/users/{user_id}/suspend")
    def suspend_user(user_id: int, request: Request):
        return _set_user_status(store, request, user_id, "suspended")

    @app.post("/api/admin/users/{user_id}/activate")
    def activate_user(user_id: int, request: Request):
        return _set_user_status(store, request, user_id, "active")

    @app.post("/api/admin/users/{user_id}/enable")
    def enable_user(user_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_users")
        if denied:
            return denied
        with store._lock:
            member = store.conn.execute(
                """SELECT u.status FROM memberships m
                   JOIN users u ON u.id = m.user_id
                   WHERE m.user_id = ? AND m.organisation_id = ?""",
                (user_id, user["organisation_id"]),
            ).fetchone()
            if member is None:
                return JSONResponse({"error": "That user is not in this organisation."}, status_code=404)
            if member["status"] != "removed":
                return JSONResponse({"error": "Only a removed user can be enabled."}, status_code=400)
            store.conn.execute("UPDATE users SET status = 'active' WHERE id = ?", (user_id,))
            _audit(store, user["organisation_id"], user["user_id"], "user_enabled", str(user_id))
            store.conn.commit()
        return {"ok": True}

    @app.post("/api/admin/users/{user_id}/role")
    async def assign_role(user_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need_users(user)
        if denied:
            return denied
        body = await request.json()
        role_key = str(body.get("role_key") or "")
        with store._lock:
            role = store.conn.execute(
                "SELECT 1 FROM roles WHERE organisation_id = ? AND role_key = ?",
                (user["organisation_id"], role_key),
            ).fetchone()
            membership = store.conn.execute(
                "SELECT id, role_key FROM memberships WHERE user_id = ? AND organisation_id = ?",
                (user_id, user["organisation_id"]),
            ).fetchone()
            if role is None or membership is None:
                return JSONResponse({"error": "That user or role is not in this organisation."}, status_code=404)
            if not can_assign_role(user["role_key"], role_key, membership["role_key"]):
                return JSONResponse({"error": "You cannot assign that role."}, status_code=403)
            store.conn.execute(
                "UPDATE memberships SET role_key = ? WHERE user_id = ? AND organisation_id = ?",
                (role_key, user_id, user["organisation_id"]),
            )
            _audit(store, user["organisation_id"], user["user_id"], "role_assigned", str(user_id), role_key)
            store.conn.commit()
        return {"ok": True}

    @app.post("/api/admin/users/{user_id}/workspaces")
    async def assign_workspace(user_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_users")
        if denied:
            return denied
        body = await request.json()
        workspace_id = body.get("workspace_id")
        role_key = str(body.get("role_key") or "viewer")
        with store._lock:
            workspace = store.conn.execute(
                "SELECT id FROM workspaces WHERE id = ? AND organisation_id = ?",
                (workspace_id, user["organisation_id"]),
            ).fetchone()
            if workspace is None:
                return JSONResponse({"error": "That workspace is not in this organisation."}, status_code=404)
            store.conn.execute(
                """INSERT INTO memberships (user_id, organisation_id, workspace_id, role_key, created_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(user_id, organisation_id, workspace_id)
                   DO UPDATE SET role_key = excluded.role_key""",
                (user_id, user["organisation_id"], workspace_id, role_key, _now().isoformat()),
            )
            _audit(store, user["organisation_id"], user["user_id"], "workspace_assigned", str(user_id), str(workspace_id))
            store.conn.commit()
        return {"ok": True}

    @app.delete("/api/admin/users/{user_id}")
    def remove_user(user_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_users")
        if denied:
            return denied
        if user_id == user["user_id"]:
            return JSONResponse({"error": "You cannot remove your own access."}, status_code=400)
        with store._lock:
            member = store.conn.execute(
                """SELECT u.status FROM memberships m
                   JOIN users u ON u.id = m.user_id
                   WHERE m.user_id = ? AND m.organisation_id = ?""",
                (user_id, user["organisation_id"]),
            ).fetchone()
            if member is None:
                return JSONResponse({"error": "That user is not in this organisation."}, status_code=404)
            if member["status"] != "active":
                return JSONResponse({"error": "Only an active user can be removed."}, status_code=400)
            store.conn.execute("UPDATE users SET status = 'removed' WHERE id = ?", (user_id,))
            store.conn.execute(
                "DELETE FROM sessions WHERE user_id = ? AND organisation_id = ?",
                (user_id, user["organisation_id"]),
            )
            _audit(store, user["organisation_id"], user["user_id"], "user_removed", str(user_id))
            store.conn.commit()
        return {"ok": True}

    @app.get("/api/admin/users/{user_id}/activity")
    def user_activity(user_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_users")
        if denied:
            return denied
        with store._lock:
            member = store.conn.execute(
                "SELECT 1 FROM memberships WHERE user_id = ? AND organisation_id = ?",
                (user_id, user["organisation_id"]),
            ).fetchone()
            if member is None:
                return JSONResponse({"error": "That user is not in this organisation."}, status_code=404)
            rows = store.conn.execute(
                """SELECT action, target, created_at FROM audit_events
                   WHERE organisation_id = ? AND actor_user_id = ?
                   ORDER BY id DESC LIMIT 20""",
                (user["organisation_id"], user_id),
            ).fetchall()
        return {"activity": [dict(row) for row in rows]}

    @app.get("/api/admin/roles")
    def list_roles(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "access_forge")
        if denied:
            return denied
        with store._lock:
            roles = store.conn.execute(
                "SELECT id, role_key, name FROM roles WHERE organisation_id = ?",
                (user["organisation_id"],),
            ).fetchall()
            by_key = {role["role_key"]: role for role in roles}
            payload = []
            for role_key, _name in ROLES:
                role = by_key.get(role_key)
                if role is None:
                    continue
                payload.append({
                    **dict(role),
                    "permissions": permission_keys(store.conn, user["organisation_id"], role["role_key"]),
                })
            permissions = store.conn.execute(
                "SELECT permission_key, label, sensitive FROM permissions ORDER BY permission_key"
            ).fetchall()
        return {
            "roles": payload,
            "permissions": [dict(row) for row in permissions],
            "actor_role": user["role_key"],
            "editable_roles": list(editable_roles(user["role_key"])),
            "assignable_roles": list(assignable_roles(user["role_key"])),
        }

    @app.put("/api/admin/roles/{role_key}/permissions")
    async def update_role_permissions(role_key: str, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_permissions")
        if denied:
            return denied
        if not can_edit_role(user["role_key"], role_key):
            return JSONResponse({"error": "You cannot change that role."}, status_code=403)
        body = await request.json()
        keys = [str(item) for item in body.get("permissions") or []]
        known = {key for key, _label, _sensitive in PERMISSIONS}
        if any(key not in known for key in keys):
            return JSONResponse({"error": "One or more permissions are not recognised."}, status_code=400)
        blocked = restricted_permissions_for(role_key)
        if any(key in blocked for key in keys):
            if any(key in AI_PERMISSIONS for key in keys):
                return JSONResponse(
                    {"error": "AI and integrations are only available to Owner and Super Admin."},
                    status_code=400,
                )
            if any(key in ADMINISTRATION_PERMISSIONS for key in keys):
                return JSONResponse(
                    {"error": "Administration is only available to Owner and Super Admin."},
                    status_code=400,
                )
            if any(key in PRODUCTION_PERMISSIONS for key in keys):
                return JSONResponse(
                    {"error": "Production is only available to Owner, Super Admin, and Admin."},
                    status_code=400,
                )
        with store._lock:
            role = store.conn.execute(
                "SELECT id FROM roles WHERE organisation_id = ? AND role_key = ?",
                (user["organisation_id"], role_key),
            ).fetchone()
            if role is None:
                return JSONResponse({"error": "No such role."}, status_code=404)
            store.conn.execute("DELETE FROM role_permissions WHERE role_id = ?", (role["id"],))
            for key in keys:
                store.conn.execute(
                    "INSERT INTO role_permissions (role_id, permission_key) VALUES (?, ?)",
                    (role["id"], key),
                )
            _audit(store, user["organisation_id"], user["user_id"], "permissions_updated", role_key)
            store.conn.commit()
        return {"ok": True, "permissions": keys}

    @app.post("/api/admin/organisations")
    async def create_organisation(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        if user["role_key"] != SUPER_ADMIN_ROLE:
            return _deny("Only a Super Admin can create an organisation.")
        body = await request.json()
        name = str(body.get("name") or "").strip()
        if not name:
            return JSONResponse({"error": "An organisation name is required."}, status_code=400)
        slug = _slug(str(body.get("slug") or name))
        now = _now().isoformat()
        with store._lock:
            try:
                store.conn.execute(
                    """INSERT INTO organisations (slug, name, status, retention_days, created_at)
                       VALUES (?, ?, 'active', 365, ?)""",
                    (slug, name, now),
                )
            except Exception:
                return JSONResponse({"error": "That organisation slug is already used."}, status_code=400)
            org_id = store.conn.execute("SELECT id FROM organisations WHERE slug = ?", (slug,)).fetchone()["id"]
            store.conn.execute(
                """INSERT INTO workspaces (organisation_id, slug, name, status, created_at)
                   VALUES (?, 'default', 'Default workspace', 'active', ?)""",
                (org_id, now),
            )
            seed_organisation_roles(store.conn, org_id)
            _audit(store, org_id, user["user_id"], "organisation_created", slug)
            store.conn.commit()
        return {"ok": True, "id": org_id, "slug": slug}

    @app.post("/api/admin/workspaces")
    async def create_workspace(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_workspaces")
        if denied:
            return denied
        body = await request.json()
        name = str(body.get("name") or "").strip()
        if not name:
            return JSONResponse({"error": "A workspace name is required."}, status_code=400)
        slug = _slug(str(body.get("slug") or name))
        with store._lock:
            try:
                store.conn.execute(
                    """INSERT INTO workspaces (organisation_id, slug, name, status, created_at)
                       VALUES (?, ?, ?, 'active', ?)""",
                    (user["organisation_id"], slug, name, _now().isoformat()),
                )
            except Exception:
                return JSONResponse({"error": "That workspace slug is already used."}, status_code=400)
            workspace_id = store.conn.execute(
                "SELECT id FROM workspaces WHERE organisation_id = ? AND slug = ?",
                (user["organisation_id"], slug),
            ).fetchone()["id"]
            _audit(store, user["organisation_id"], user["user_id"], "workspace_created", slug)
            store.conn.commit()
        return {"ok": True, "id": workspace_id, "slug": slug}

    @app.post("/api/admin/projects")
    async def create_project(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_projects")
        if denied:
            return denied
        body = await request.json()
        name = str(body.get("name") or "").strip()
        workspace_id = body.get("workspace_id")
        if not name or not workspace_id:
            return JSONResponse({"error": "A project name and workspace are required."}, status_code=400)
        slug = _slug(str(body.get("slug") or name))
        with store._lock:
            workspace = store.conn.execute(
                "SELECT id, status FROM workspaces WHERE id = ? AND organisation_id = ?",
                (workspace_id, user["organisation_id"]),
            ).fetchone()
            if workspace is None:
                return JSONResponse({"error": "That workspace is not in this organisation."}, status_code=404)
            if workspace["status"] != "active":
                return JSONResponse({"error": "Enable this workspace first."}, status_code=400)
            try:
                store.conn.execute(
                    """INSERT INTO projects (organisation_id, workspace_id, slug, name, status, created_at)
                       VALUES (?, ?, ?, ?, 'active', ?)""",
                    (user["organisation_id"], workspace_id, slug, name, _now().isoformat()),
                )
            except Exception:
                return JSONResponse({"error": "That project slug is already used."}, status_code=400)
            project_id = store.conn.execute(
                "SELECT id FROM projects WHERE workspace_id = ? AND slug = ?",
                (workspace_id, slug),
            ).fetchone()["id"]
            _audit(store, user["organisation_id"], user["user_id"], "project_created", slug)
            store.conn.commit()
        return {"ok": True, "id": project_id, "slug": slug}

    @app.post("/api/admin/projects/{project_id}/access")
    async def set_project_access(project_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_projects")
        if denied:
            return denied
        body = await request.json()
        target_user = body.get("user_id")
        access_key = str(body.get("access_key") or "read")
        with store._lock:
            project = store.conn.execute(
                "SELECT id FROM projects WHERE id = ? AND organisation_id = ?",
                (project_id, user["organisation_id"]),
            ).fetchone()
            member = store.conn.execute(
                "SELECT 1 FROM memberships WHERE user_id = ? AND organisation_id = ?",
                (target_user, user["organisation_id"]),
            ).fetchone()
            if project is None or member is None:
                return JSONResponse({"error": "That project or user is not in this organisation."}, status_code=404)
            store.conn.execute(
                """INSERT INTO project_access (project_id, user_id, access_key)
                   VALUES (?, ?, ?)
                   ON CONFLICT(project_id, user_id) DO UPDATE SET access_key = excluded.access_key""",
                (project_id, target_user, access_key),
            )
            _audit(store, user["organisation_id"], user["user_id"], "project_access_set", str(project_id), str(target_user))
            store.conn.commit()
        return {"ok": True}

    @app.get("/api/admin/projects")
    def list_projects(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        with store._lock:
            rows = store.conn.execute(
                """SELECT p.id, p.workspace_id, p.slug, p.name, COALESCE(p.status, 'active') AS status,
                          w.name AS workspace_name
                   FROM projects p
                   JOIN workspaces w ON w.id = p.workspace_id
                   WHERE p.organisation_id = ? AND COALESCE(p.status, 'active') != 'removed'
                     AND w.status != 'removed'
                   ORDER BY p.id""",
                (user["organisation_id"],),
            ).fetchall()
        return {"projects": [dict(row) for row in rows]}

    @app.put("/api/admin/workspaces/{workspace_id}")
    async def edit_workspace(workspace_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_workspaces")
        if denied:
            return denied
        body = await request.json()
        name = str(body.get("name") or "").strip()
        if not name:
            return JSONResponse({"error": "A workspace name is required."}, status_code=400)
        with store._lock:
            workspace = store.conn.execute(
                """SELECT id, slug, status FROM workspaces
                   WHERE id = ? AND organisation_id = ? AND status != 'removed'""",
                (workspace_id, user["organisation_id"]),
            ).fetchone()
            if workspace is None:
                return JSONResponse({"error": "That workspace is not in this organisation."}, status_code=404)
            slug = workspace["slug"] if workspace["slug"] == "default" else _slug(name)
            try:
                store.conn.execute(
                    "UPDATE workspaces SET name = ?, slug = ? WHERE id = ?",
                    (name, slug, workspace_id),
                )
            except Exception:
                return JSONResponse({"error": "That workspace slug is already used."}, status_code=400)
            _audit(store, user["organisation_id"], user["user_id"], "workspace_edited", slug, name)
            store.conn.commit()
        return {"ok": True, "id": workspace_id, "name": name, "slug": slug}

    @app.post("/api/admin/workspaces/{workspace_id}/disable")
    def disable_workspace(workspace_id: int, request: Request):
        return _set_workspace_status(store, request, workspace_id, "disabled")

    @app.post("/api/admin/workspaces/{workspace_id}/enable")
    def enable_workspace(workspace_id: int, request: Request):
        return _set_workspace_status(store, request, workspace_id, "active")

    @app.post("/api/admin/workspaces/{workspace_id}/remove")
    def remove_workspace(workspace_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_workspaces")
        if denied:
            return denied
        with store._lock:
            workspace = store.conn.execute(
                """SELECT id, slug, status FROM workspaces
                   WHERE id = ? AND organisation_id = ? AND status != 'removed'""",
                (workspace_id, user["organisation_id"]),
            ).fetchone()
            if workspace is None:
                return JSONResponse({"error": "That workspace is not in this organisation."}, status_code=404)
            if workspace["slug"] == "default":
                return JSONResponse({"error": "The Default workspace cannot be removed."}, status_code=400)
            store.conn.execute("UPDATE workspaces SET status = 'removed' WHERE id = ?", (workspace_id,))
            store.conn.execute(
                "UPDATE projects SET status = 'removed' WHERE workspace_id = ? AND organisation_id = ?",
                (workspace_id, user["organisation_id"]),
            )
            _audit(store, user["organisation_id"], user["user_id"], "workspace_removed", workspace["slug"])
            store.conn.commit()
        return {"ok": True}

    @app.put("/api/admin/projects/{project_id}")
    async def edit_project(project_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_projects")
        if denied:
            return denied
        body = await request.json()
        name = str(body.get("name") or "").strip()
        if not name:
            return JSONResponse({"error": "A project name is required."}, status_code=400)
        with store._lock:
            project = store.conn.execute(
                """SELECT id, workspace_id, status FROM projects
                   WHERE id = ? AND organisation_id = ? AND COALESCE(status, 'active') != 'removed'""",
                (project_id, user["organisation_id"]),
            ).fetchone()
            if project is None:
                return JSONResponse({"error": "That project is not in this organisation."}, status_code=404)
            slug = _slug(name)
            try:
                store.conn.execute(
                    "UPDATE projects SET name = ?, slug = ? WHERE id = ?",
                    (name, slug, project_id),
                )
            except Exception:
                return JSONResponse({"error": "That project slug is already used."}, status_code=400)
            _audit(store, user["organisation_id"], user["user_id"], "project_edited", slug, name)
            store.conn.commit()
        return {"ok": True, "id": project_id, "name": name, "slug": slug}

    @app.post("/api/admin/projects/{project_id}/disable")
    def disable_project(project_id: int, request: Request):
        return _set_project_status(store, request, project_id, "disabled")

    @app.post("/api/admin/projects/{project_id}/enable")
    def enable_project(project_id: int, request: Request):
        return _set_project_status(store, request, project_id, "active")

    @app.post("/api/admin/projects/{project_id}/remove")
    def remove_project(project_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_projects")
        if denied:
            return denied
        with store._lock:
            project = store.conn.execute(
                """SELECT id, slug FROM projects
                   WHERE id = ? AND organisation_id = ? AND COALESCE(status, 'active') != 'removed'""",
                (project_id, user["organisation_id"]),
            ).fetchone()
            if project is None:
                return JSONResponse({"error": "That project is not in this organisation."}, status_code=404)
            store.conn.execute("UPDATE projects SET status = 'removed' WHERE id = ?", (project_id,))
            _audit(store, user["organisation_id"], user["user_id"], "project_removed", project["slug"])
            store.conn.commit()
        return {"ok": True}

    @app.post("/api/admin/teams")
    async def create_team(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need_users(user)
        if denied:
            return denied
        body = await request.json()
        name = str(body.get("name") or "").strip()
        if not name:
            return JSONResponse({"error": "A team name is required."}, status_code=400)
        with store._lock:
            store.conn.execute(
                """INSERT INTO teams (organisation_id, workspace_id, name, status, created_at)
                   VALUES (?, ?, ?, 'active', ?)""",
                (user["organisation_id"], body.get("workspace_id"), name, _now().isoformat()),
            )
            team_id = store.conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
            _audit(store, user["organisation_id"], user["user_id"], "team_created", name)
            store.conn.commit()
        return {"ok": True, "id": team_id}

    @app.put("/api/admin/teams/{team_id}")
    async def rename_team(team_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need_users(user)
        if denied:
            return denied
        body = await request.json()
        name = str(body.get("name") or "").strip()
        if not name:
            return JSONResponse({"error": "A team name is required."}, status_code=400)
        with store._lock:
            team = store.conn.execute(
                """SELECT id FROM teams
                   WHERE id = ? AND organisation_id = ? AND COALESCE(status, 'active') = 'active'""",
                (team_id, user["organisation_id"]),
            ).fetchone()
            if team is None:
                return JSONResponse({"error": "That team is not in this organisation."}, status_code=404)
            store.conn.execute("UPDATE teams SET name = ? WHERE id = ?", (name, team_id))
            _audit(store, user["organisation_id"], user["user_id"], "team_renamed", name)
            store.conn.commit()
        return {"ok": True}

    @app.post("/api/admin/teams/{team_id}/members")
    async def add_team_member(team_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need_users(user)
        if denied:
            return denied
        body = await request.json()
        target_user = body.get("user_id")
        email = str(body.get("email") or "").strip().lower()
        with store._lock:
            team = store.conn.execute(
                """SELECT id FROM teams
                   WHERE id = ? AND organisation_id = ? AND COALESCE(status, 'active') = 'active'""",
                (team_id, user["organisation_id"]),
            ).fetchone()
            if target_user is None and email:
                found = store.conn.execute(
                    """SELECT u.id FROM users u
                       JOIN memberships m ON m.user_id = u.id
                       WHERE u.email = ? AND m.organisation_id = ? AND u.status = 'active'""",
                    (email, user["organisation_id"]),
                ).fetchone()
                target_user = found["id"] if found else None
            member = None
            if target_user is not None:
                member = store.conn.execute(
                    "SELECT 1 FROM memberships WHERE user_id = ? AND organisation_id = ?",
                    (target_user, user["organisation_id"]),
                ).fetchone()
            if team is None or member is None:
                return JSONResponse({"error": "That team or user is not in this organisation."}, status_code=404)
            store.conn.execute(
                "INSERT OR IGNORE INTO team_members (team_id, user_id) VALUES (?, ?)",
                (team_id, target_user),
            )
            _audit(store, user["organisation_id"], user["user_id"], "team_member_added", str(team_id), str(target_user))
            store.conn.commit()
        return {"ok": True}

    @app.delete("/api/admin/teams/{team_id}")
    def remove_team(team_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        if not can_administer(user["role_key"]):
            return _deny("Only Owner and Super Admin can remove a team.")
        with store._lock:
            team = store.conn.execute(
                """SELECT id, name FROM teams
                   WHERE id = ? AND organisation_id = ? AND COALESCE(status, 'active') = 'active'""",
                (team_id, user["organisation_id"]),
            ).fetchone()
            if team is None:
                return JSONResponse({"error": "That team is not in this organisation."}, status_code=404)
            store.conn.execute("UPDATE teams SET status = 'deleted' WHERE id = ?", (team_id,))
            _audit(store, user["organisation_id"], user["user_id"], "team_removed", team["name"])
            store.conn.commit()
        return {"ok": True}

    @app.post("/api/admin/teams/{team_id}/restore")
    def restore_team(team_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        if not can_administer(user["role_key"]):
            return _deny("Only Owner and Super Admin can enable a team.")
        with store._lock:
            team = store.conn.execute(
                """SELECT id, name FROM teams
                   WHERE id = ? AND organisation_id = ? AND COALESCE(status, 'active') = 'deleted'""",
                (team_id, user["organisation_id"]),
            ).fetchone()
            if team is None:
                return JSONResponse({"error": "That deleted team is not in this organisation."}, status_code=404)
            store.conn.execute("UPDATE teams SET status = 'active' WHERE id = ?", (team_id,))
            _audit(store, user["organisation_id"], user["user_id"], "team_restored", team["name"])
            store.conn.commit()
        return {"ok": True}

    @app.get("/api/admin/teams")
    def list_teams(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need_users(user)
        if denied:
            return denied
        with store._lock:
            rows = store.conn.execute(
                """SELECT id, name, workspace_id, COALESCE(status, 'active') AS status
                   FROM teams WHERE organisation_id = ? ORDER BY id""",
                (user["organisation_id"],),
            ).fetchall()
        return {"teams": [dict(row) for row in rows]}


def _set_user_status(store, request: Request, user_id: int, status: str):
    user, error = _require_user(store, request)
    if error:
        return error
    denied = _need(store, user, "manage_users")
    if denied:
        return denied
    if user_id == user["user_id"] and status == "suspended":
        return JSONResponse({"error": "You cannot suspend your own account."}, status_code=400)
    with store._lock:
        member = store.conn.execute(
            """SELECT u.status FROM memberships m
               JOIN users u ON u.id = m.user_id
               WHERE m.user_id = ? AND m.organisation_id = ?""",
            (user_id, user["organisation_id"]),
        ).fetchone()
        if member is None:
            return JSONResponse({"error": "That user is not in this organisation."}, status_code=404)
        if status == "suspended" and member["status"] != "active":
            return JSONResponse({"error": "Only an active user can be suspended."}, status_code=400)
        if status == "active" and member["status"] != "suspended":
            return JSONResponse({"error": "Only a suspended user can be activated."}, status_code=400)
        store.conn.execute("UPDATE users SET status = ? WHERE id = ?", (status, user_id))
        if status == "suspended":
            store.conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        _audit(store, user["organisation_id"], user["user_id"], f"user_{status}", str(user_id))
        store.conn.commit()
    return {"ok": True}


def _set_workspace_status(store, request: Request, workspace_id: int, status: str):
    user, error = _require_user(store, request)
    if error:
        return error
    denied = _need(store, user, "manage_workspaces")
    if denied:
        return denied
    with store._lock:
        workspace = store.conn.execute(
            """SELECT id, slug, status FROM workspaces
               WHERE id = ? AND organisation_id = ? AND status != 'removed'""",
            (workspace_id, user["organisation_id"]),
        ).fetchone()
        if workspace is None:
            return JSONResponse({"error": "That workspace is not in this organisation."}, status_code=404)
        if workspace["slug"] == "default" and status != "active":
            return JSONResponse({"error": "The Default workspace cannot be disabled."}, status_code=400)
        store.conn.execute("UPDATE workspaces SET status = ? WHERE id = ?", (status, workspace_id))
        action = "workspace_enabled" if status == "active" else "workspace_disabled"
        _audit(store, user["organisation_id"], user["user_id"], action, workspace["slug"])
        store.conn.commit()
    return {"ok": True, "status": status}


def _set_project_status(store, request: Request, project_id: int, status: str):
    user, error = _require_user(store, request)
    if error:
        return error
    denied = _need(store, user, "manage_projects")
    if denied:
        return denied
    with store._lock:
        project = store.conn.execute(
            """SELECT p.id, p.slug, p.status, w.status AS workspace_status
               FROM projects p
               JOIN workspaces w ON w.id = p.workspace_id
               WHERE p.id = ? AND p.organisation_id = ? AND COALESCE(p.status, 'active') != 'removed'""",
            (project_id, user["organisation_id"]),
        ).fetchone()
        if project is None:
            return JSONResponse({"error": "That project is not in this organisation."}, status_code=404)
        if status == "active" and project["workspace_status"] != "active":
            return JSONResponse({"error": "Enable this workspace first."}, status_code=400)
        store.conn.execute("UPDATE projects SET status = ? WHERE id = ?", (status, project_id))
        action = "project_enabled" if status == "active" else "project_disabled"
        _audit(store, user["organisation_id"], user["user_id"], action, project["slug"])
        store.conn.commit()
    return {"ok": True, "status": status}


def _gated_page(store, request: Request, title: str, body: str, script: str):
    from ondemand.admin import _login_page, _shell

    user = _session_user(store, request)
    if user is None:
        return HTMLResponse(_login_page(True))
    if title == "Users" and not can_add_users(user["role_key"]):
        return HTMLResponse("This role cannot add users.", status_code=403)
    if title in {"Roles", "Workspaces"} and not can_administer(user["role_key"]):
        return HTMLResponse("Administration is only available to Owner and Super Admin.", status_code=403)
    from ondemand.admin import _admin_nav
    page_title = "User and team management" if title == "Users" else title
    return HTMLResponse(_shell(page_title, body.replace("{NAV}", ""), script, nav=_admin_nav(title, user["role_key"])))


def _users_body() -> str:
    return f"""
    <header class="top"><div><p class="kicker">FORGE Admin control centre</p><h1>User and team management</h1></div>
    </header>
    <p id="user-status" class="muted" hidden></p>
    <p id="status" class="muted">Loading users…</p>
    <section class="panel">
      <h2>Teams</h2>
      <form id="team" class="filters" novalidate>
        <label>Team name <input name="name" required></label>
        <span class="tip" data-tip="Enter a team name"><button type="submit" disabled>Create team</button></span>
      </form>
      <div class="status-tabs" id="team-status-tabs">
        <button type="button" class="active" data-team-status="active">Active Team</button>
        <button type="button" data-team-status="deleted">Deleted Team</button>
      </div>
      <table><thead id="teams-head"><tr><th>Team</th><th>Add member</th><th></th></tr></thead><tbody id="teams"></tbody></table>
    </section>
    <section class="panel">
      <h2>Members</h2>
      <form id="invite" class="filters" novalidate>
        <label>Email <input name="email" type="email" required></label>
        <label>Role <select name="role_key"></select></label>
        <label>Teams <div id="invite-teams" class="team-picks"></div></label>
        <span class="tip" data-tip="Enter an email address and select a team"><button type="submit" disabled>Create user</button></span>
      </form>
      <p id="invite-error" class="error" hidden></p>
      <p id="invite-result" class="muted"></p>
      <div class="members-toolbar">
        <div class="status-tabs" id="member-status-tabs">
          <button type="button" class="active" data-member-status="active">Active users</button>
          <button type="button" data-member-status="deactive">Deactive users</button>
        </div>
        <form id="user-search">
          <input name="q" type="search" placeholder="Search users" aria-label="Search users">
        </form>
      </div>
      <table><thead><tr><th>Email</th><th>Role</th><th>Team</th><th>Status</th><th>Actions</th></tr></thead><tbody id="members"></tbody></table>
    </section>
    <div id="confirm-modal" class="modal" hidden>
      <div class="modal-card" role="dialog" aria-modal="true" aria-labelledby="confirm-title">
        <h2 id="confirm-title">Confirm</h2>
        <p id="confirm-message"></p>
        <label id="confirm-team-wrap" hidden>Team <select id="confirm-team"></select></label>
        <div class="modal-actions">
          <button type="button" id="confirm-cancel" class="secondary">Cancel</button>
          <button type="button" id="confirm-ok">Confirm</button>
        </div>
      </div>
    </div>
    """


def _users_script() -> str:
    return """
    const status = document.getElementById('status');
    let pageState = null;
    let memberStatusTab = 'active';
    let teamStatusTab = 'active';
    const pencilIcon = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M4 20h4l10.5-10.5-4-4L4 16v4z"/><path d="m13.5 6.5 4 4"/></svg>';
    const trashIcon = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M9 3h6l1 2h4v2H4V5h4l1-2zm1 6h2v9h-2V9zm4 0h2v9h-2V9zM7 9h2v9H7V9zM6 21h12a1 1 0 0 0 1-1V8H5v12a1 1 0 0 0 1 1z"/></svg>';
    function escapeHtml(value) {
      return String(value || '').replace(/[&<>"']/g, (ch) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
    }
    function matchesQuery(values, query) {
      if (!query) return true;
      return values.some((value) => String(value || '').toLowerCase().includes(query));
    }
    function renderUsers() {
      if (!pageState) return;
      const {data, names, assignable} = pageState;
      const query = (document.querySelector('#user-search input[name=q]').value || '').trim().toLowerCase();
      const canManage = data.actor_role === 'organisation_admin' || data.actor_role === 'super_admin';
      const users = data.users.filter((user) => {
        const inTab = memberStatusTab === 'active' ? user.status === 'active' : user.status !== 'active';
        return inTab && matchesQuery([user.email, names[user.role_key], user.role_key, user.teams, user.status, user.status === 'removed' ? 'removed' : ''], query);
      });
      const invitations = data.invitations.filter((invite) => {
        if (invite.status === 'accepted') return false;
        const expired = invite.status === 'expired' || (invite.status === 'pending' && invite.expires_at <= new Date().toISOString());
        const inTab = memberStatusTab === 'active' ? invite.status === 'pending' && !expired : invite.status === 'revoked' || expired;
        return inTab && matchesQuery([invite.email, names[invite.role_key], invite.role_key, invite.team_name, invite.status, 'pending invitation', 'revoked the invitation', 'invitation expired'], query);
      });
      const memberRows = users.map((user) => {
        const options = assignable.includes(user.role_key) || data.can_change_roles
          ? assignable.map((key) => `<option value="${key}" ${key === user.role_key ? 'selected' : ''}>${names[key] || key}</option>`).join('')
          : '';
        const roleCell = user.status === 'active' && data.can_change_roles && (assignable.includes(user.role_key) || data.actor_role === 'organisation_admin')
          ? `<select data-user="${user.id}" class="role">${options || `<option value="${user.role_key}">${names[user.role_key] || user.role_key}</option>`}</select>
             <span class="tip" data-tip="Change the role first"><button type="button" data-save-role="${user.id}" disabled>Update role</button></span>`
          : (names[user.role_key] || user.role_key);
        const statusCell = user.status === 'removed'
          ? '<span class="tag removed">removed</span>'
          : user.status;
        let actions = '';
        if (canManage && user.status === 'removed') {
          actions = `<button type="button" class="text-action" data-act="enable" data-id="${user.id}">Enable</button>`;
        } else if (canManage && user.status === 'suspended') {
          actions = `<div class="row-actions">
              <button type="button" class="text-action" data-act="activate" data-id="${user.id}">Activate</button>
            </div>`;
        } else if (canManage) {
          actions = `<div class="row-actions">
              <button type="button" class="text-action" data-act="suspend" data-id="${user.id}">Suspend</button>
              <button type="button" class="icon-action" data-act="remove" data-id="${user.id}" aria-label="Remove ${user.email}" title="Remove ${user.email}">${trashIcon}</button>
            </div>`;
        }
        return `<tr>
          <td>${user.email}</td>
          <td>${roleCell}</td>
          <td>${user.teams || '—'}</td>
          <td>${statusCell}</td>
          <td>${actions}</td>
        </tr>`;
      });
      const inviteRows = invitations.map((invite) => {
        const pending = invite.status === 'pending' && invite.expires_at > new Date().toISOString();
        const expired = invite.status === 'expired' || (invite.status === 'pending' && !pending);
        const statusTag = pending
          ? '<span class="tag pending">pending invitation</span>'
          : expired
            ? '<span class="tag expired">invitation expired</span>'
            : '<span class="tag revoked">revoked the invitation</span>';
        const actions = pending
          ? `<button type="button" class="text-action" data-revoke="${invite.id}">Revoke</button>`
          : `<button type="button" class="text-action" data-resend="${invite.id}">Resend invitation</button>`;
        return `<tr>
          <td>${invite.email}</td>
          <td>${names[invite.role_key] || invite.role_key}</td>
          <td>${invite.team_name || '—'}</td>
          <td>${statusTag}</td>
          <td>${actions}</td>
        </tr>`;
      });
      document.getElementById('members').innerHTML = [...memberRows, ...inviteRows].join('')
        || `<tr><td colspan="5">${query ? `No ${memberStatusTab} users match that search.` : `No ${memberStatusTab} users.`}</td></tr>`;
    }
    function renderTeams() {
      if (!pageState) return;
      const allTeams = pageState.teams || [];
      const activeTeams = allTeams.filter((team) => (team.status || 'active') === 'active');
      const visibleTeams = allTeams.filter((team) => (team.status || 'active') === teamStatusTab);
      const selectedTeams = new Set([...document.querySelectorAll('#invite-teams input:checked')].map((item) => item.value));
      document.getElementById('invite-teams').innerHTML = activeTeams.length
        ? activeTeams.map((team) => `<label><input type="checkbox" name="team_ids" value="${team.id}" ${selectedTeams.has(String(team.id)) ? 'checked' : ''}>${escapeHtml(team.name)}</label>`).join('')
        : '<span class="muted">Create a team first</span>';
      const canManageTeam = pageState.data.actor_role === 'organisation_admin' || pageState.data.actor_role === 'super_admin';
      const deletedTab = teamStatusTab === 'deleted';
      document.getElementById('teams-head').innerHTML = deletedTab
        ? '<tr><th>Team</th><th></th></tr>'
        : '<tr><th>Team</th><th>Add member</th><th></th></tr>';
      document.getElementById('teams').innerHTML = visibleTeams.map((team) => deletedTab ? `
        <tr>
          <td>${escapeHtml(team.name)}</td>
          <td>
            <div class="row-actions">
              ${canManageTeam ? `<button type="button" class="text-action" data-restore-team="${team.id}">Enable</button>` : ''}
            </div>
          </td>
        </tr>` : `
        <tr>
          <td>${escapeHtml(team.name)}</td>
          <td><input type="text" data-team="${team.id}" placeholder="Email">
              <span class="tip" data-tip="Enter an email address"><button type="button" data-add-team="${team.id}" disabled>Add</button></span></td>
          <td>
            <div class="row-actions">
              <button type="button" class="icon-action edit" data-edit-team="${team.id}" aria-label="Edit ${escapeHtml(team.name)}" title="Edit ${escapeHtml(team.name)}">${pencilIcon}</button>
              ${canManageTeam ? `<button type="button" class="icon-action" data-remove-team="${team.id}" aria-label="Delete ${escapeHtml(team.name)}" title="Delete ${escapeHtml(team.name)}">${trashIcon}</button>` : ''}
            </div>
          </td>
        </tr>`).join('') || `<tr><td colspan="${deletedTab ? 2 : 3}">${deletedTab ? 'No deleted teams.' : 'No teams yet.'}</td></tr>`;
      syncCreateButtons();
    }
    async function load() {
      const roles = await (await fetch('/api/admin/roles')).json();
      const names = Object.fromEntries((roles.roles || []).map((role) => [role.role_key, role.name]));
      const assignable = roles.assignable_roles || [];
      const roleSelect = document.querySelector('#invite select[name=role_key]');
      roleSelect.innerHTML = assignable.map((key) => `<option value="${key}">${names[key] || key}</option>`).join('');
      const response = await fetch('/api/admin/users');
      if (response.status === 401) { window.location = '/admin'; return; }
      const data = await response.json();
      if (!response.ok) { status.textContent = data.error || 'Users could not be loaded.'; return; }
      const teams = await (await fetch('/api/admin/teams')).json();
      pageState = {data, names, assignable, teams: teams.teams || []};
      renderUsers();
      renderTeams();
      status.hidden = true;
    }
    function setTip(target, text) {
      const tip = target && (target.classList.contains('tip') ? target : target.closest('.tip'));
      if (!tip) return;
      if (text) tip.setAttribute('data-tip', text);
      else tip.removeAttribute('data-tip');
    }
    function joinMissing(parts) {
      if (parts.length === 1) return parts[0];
      if (parts.length === 2) return `${parts[0]} and ${parts[1]}`;
      return `${parts.slice(0, -1).join(', ')}, and ${parts[parts.length - 1]}`;
    }
    function syncCreateButtons() {
      const teamForm = document.getElementById('team');
      const teamReady = !!(teamForm.name.value || '').trim();
      const teamButton = teamForm.querySelector('button[type=submit]');
      teamButton.disabled = !teamReady;
      setTip(teamButton, teamReady ? '' : 'Enter a team name');
      const invite = document.getElementById('invite');
      const missing = [];
      if (!(invite.email.value || '').trim()) missing.push('enter an email address');
      if (!invite.role_key.value) missing.push('select a role');
      if (![...document.querySelectorAll('#invite-teams input:checked')].length) missing.push('select a team');
      const userButton = invite.querySelector('button[type=submit]');
      userButton.disabled = missing.length > 0;
      const tip = missing.length ? joinMissing(missing) : '';
      setTip(userButton, tip ? tip[0].toUpperCase() + tip.slice(1) : '');
    }
    document.getElementById('user-search').addEventListener('submit', (event) => event.preventDefault());
    document.querySelector('#user-search input[name=q]').addEventListener('input', renderUsers);
    document.getElementById('teams').addEventListener('input', (event) => {
      const teamName = event.target.closest('.team-name-input');
      if (teamName) {
        const save = teamName.closest('tr').querySelector('[data-save-team]');
        const current = (teamName.value || '').trim();
        if (save) save.disabled = !current || current === (teamName.dataset.original || '').trim();
        return;
      }
      const input = event.target.closest('input[data-team]');
      if (!input) return;
      const button = document.querySelector(`button[data-add-team="${input.dataset.team}"]`);
      if (!button) return;
      const ready = !!(input.value || '').trim();
      button.disabled = !ready;
      setTip(button, ready ? '' : 'Enter an email address');
    });
    document.getElementById('team').addEventListener('input', syncCreateButtons);
    document.getElementById('invite').addEventListener('input', syncCreateButtons);
    document.getElementById('invite').addEventListener('change', syncCreateButtons);
    document.getElementById('team-status-tabs').addEventListener('click', (event) => {
      const tab = event.target.closest('button[data-team-status]');
      if (!tab) return;
      teamStatusTab = tab.dataset.teamStatus;
      document.querySelectorAll('#team-status-tabs button').forEach((button) => {
        button.classList.toggle('active', button === tab);
      });
      renderTeams();
    });
    document.getElementById('member-status-tabs').addEventListener('click', (event) => {
      const tab = event.target.closest('button[data-member-status]');
      if (!tab) return;
      memberStatusTab = tab.dataset.memberStatus;
      document.querySelectorAll('#member-status-tabs button').forEach((button) => {
        button.classList.toggle('active', button === tab);
      });
      renderUsers();
    });
    document.getElementById('members').addEventListener('change', (event) => {
      const select = event.target.closest('select.role');
      if (!select || !pageState) return;
      const button = document.querySelector(`button[data-save-role="${select.dataset.user}"]`);
      const user = pageState.data.users.find((item) => String(item.id) === select.dataset.user);
      if (button && user) {
        button.disabled = select.value === user.role_key;
        setTip(button, button.disabled ? 'Change the role first' : '');
      }
    });
    document.getElementById('team').addEventListener('submit', async (event) => {
      event.preventDefault();
      if (event.target.querySelector('button[type=submit]').disabled) return;
      const response = await fetch('/api/admin/teams', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({name: event.target.name.value}),
      });
      const data = await response.json();
      if (!response.ok) {
        showUserStatus(data.error || 'Team could not be created.', true);
        return;
      }
      event.target.reset();
      syncCreateButtons();
      showUserStatus('Team created.', false);
      load();
    });
    function showUserStatus(message, isError) {
      const note = document.getElementById('user-status');
      note.hidden = false;
      note.className = isError ? 'error' : 'muted';
      note.textContent = message;
    }
    function askConfirm(title, message, actionLabel) {
      return new Promise((resolve) => {
        const modal = document.getElementById('confirm-modal');
        const ok = document.getElementById('confirm-ok');
        const cancel = document.getElementById('confirm-cancel');
        document.getElementById('confirm-title').textContent = title;
        document.getElementById('confirm-message').textContent = message;
        document.getElementById('confirm-team-wrap').hidden = true;
        ok.textContent = actionLabel;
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
    }
    function askResendTeam(email) {
      return new Promise((resolve) => {
        const modal = document.getElementById('confirm-modal');
        const ok = document.getElementById('confirm-ok');
        const cancel = document.getElementById('confirm-cancel');
        const wrap = document.getElementById('confirm-team-wrap');
        const select = document.getElementById('confirm-team');
        const teams = ((pageState && pageState.teams) || []).filter((team) => (team.status || 'active') === 'active');
        document.getElementById('confirm-title').textContent = 'Resend invitation';
        document.getElementById('confirm-message').textContent = `Select a team to resend the invitation for ${email}.`;
        select.innerHTML = `<option value="">Select team</option>${teams.map((team) => `<option value="${team.id}">${escapeHtml(team.name)}</option>`).join('')}`;
        wrap.hidden = false;
        ok.textContent = 'Resend';
        modal.hidden = false;
        const finish = (value) => {
          modal.hidden = true;
          wrap.hidden = true;
          ok.onclick = null;
          cancel.onclick = null;
          document.removeEventListener('keydown', onKey);
          resolve(value);
        };
        const onKey = (event) => { if (event.key === 'Escape') finish(null); };
        ok.onclick = () => finish(select.value ? Number(select.value) : null);
        cancel.onclick = () => finish(null);
        document.addEventListener('keydown', onKey);
      });
    }
    document.getElementById('invite').addEventListener('submit', async (event) => {
      event.preventDefault();
      if (event.target.querySelector('button[type=submit]').disabled) return;
      const form = event.target;
      const error = document.getElementById('invite-error');
      const result = document.getElementById('invite-result');
      error.hidden = true;
      result.textContent = '';
      const email = form.email.value.trim();
      if (!/^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$/.test(email)) {
        error.hidden = false;
        error.textContent = 'Enter a valid email address.';
        return;
      }
      const teamIds = [...document.querySelectorAll('#invite-teams input:checked')].map((item) => Number(item.value));
      if (!teamIds.length) {
        error.hidden = false;
        error.textContent = document.querySelector('#invite-teams input') ? 'Select a team.' : 'Create a team first.';
        return;
      }
      const response = await fetch('/api/admin/invitations', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({email, role_key: form.role_key.value, team_ids: teamIds}),
      });
      const data = await response.json();
      if (!response.ok) {
        error.hidden = false;
        error.textContent = data.error || 'User could not be created.';
        return;
      }
      const link = data.accept_url || `${window.location.origin}${data.accept_path}`;
      result.innerHTML = `${data.note} <a href="${link}">${link}</a>`;
      load();
    });
    document.body.addEventListener('click', async (event) => {
      const button = event.target.closest('button');
      if (!button || button.closest('#confirm-modal')) return;
      if (button.dataset.saveRole) {
        if (button.disabled) return;
        const select = document.querySelector(`select.role[data-user="${button.dataset.saveRole}"]`);
        const user = pageState && pageState.data.users.find((item) => String(item.id) === button.dataset.saveRole);
        if (!select || !user || select.value === user.role_key) return;
        const response = await fetch(`/api/admin/users/${button.dataset.saveRole}/role`, {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({role_key: select.value}),
        });
        const data = await response.json();
        if (!response.ok) {
          showUserStatus(data.error || 'Role could not be updated.', true);
          return;
        }
        showUserStatus('Role updated.', false);
        load();
        return;
      }
      if (button.dataset.revoke) {
        const row = button.closest('tr');
        const email = row ? row.children[0].textContent : 'this invitation';
        if (!await askConfirm('Revoke invitation', `Revoke the invitation for ${email}?`, 'Revoke')) return;
        const response = await fetch(`/api/admin/invitations/${button.dataset.revoke}/revoke`, {method: 'POST'});
        const data = await response.json();
        if (!response.ok) { showUserStatus(data.error || 'Invitation could not be revoked.', true); return; }
        showUserStatus('Invitation revoked.', false);
        memberStatusTab = 'deactive';
        document.querySelectorAll('#member-status-tabs button').forEach((tab) => {
          tab.classList.toggle('active', tab.dataset.memberStatus === 'deactive');
        });
        load();
      }
      if (button.dataset.resend) {
        const row = button.closest('tr');
        const email = row ? row.children[0].textContent : 'this invitation';
        const invite = pageState && pageState.data.invitations.find((item) => String(item.id) === button.dataset.resend);
        const activeTeams = ((pageState && pageState.teams) || []).filter((team) => (team.status || 'active') === 'active');
        let teamId = invite && activeTeams.some((team) => team.id === invite.team_id) ? invite.team_id : null;
        if (!teamId) {
          if (!activeTeams.length) {
            showUserStatus('Create a team first.', true);
            return;
          }
          teamId = await askResendTeam(email);
          if (!teamId) return;
        } else if (!await askConfirm('Resend invitation', `Resend the invitation for ${email}?`, 'Resend')) {
          return;
        }
        const response = await fetch(`/api/admin/invitations/${button.dataset.resend}/resend`, {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({team_id: teamId}),
        });
        const data = await response.json();
        if (!response.ok) { showUserStatus(data.error || 'Invitation could not be resent.', true); return; }
        const result = document.getElementById('invite-result');
        const link = data.accept_url || `${window.location.origin}${data.accept_path}`;
        result.innerHTML = `${data.note} <a href="${link}">${link}</a>`;
        showUserStatus('Invitation resent.', false);
        memberStatusTab = 'active';
        document.querySelectorAll('#member-status-tabs button').forEach((tab) => {
          tab.classList.toggle('active', tab.dataset.memberStatus === 'active');
        });
        load();
      }
      if (button.dataset.act === 'suspend' || button.dataset.act === 'activate') {
        const action = button.dataset.act;
        if (!await askConfirm(`${action[0].toUpperCase()}${action.slice(1)} user`, `${action[0].toUpperCase()}${action.slice(1)} this user?`, action[0].toUpperCase() + action.slice(1))) return;
        const response = await fetch(`/api/admin/users/${button.dataset.id}/${button.dataset.act}`, {method: 'POST'});
        const data = await response.json();
        if (!response.ok) { showUserStatus(data.error || 'User could not be updated.', true); return; }
        showUserStatus('User updated.', false);
        load();
      }
      if (button.dataset.act === 'remove') {
        if (!await askConfirm('Remove user', 'Remove this user from the organisation?', 'Remove')) return;
        const response = await fetch(`/api/admin/users/${button.dataset.id}`, {method: 'DELETE'});
        const data = await response.json();
        if (!response.ok) { showUserStatus(data.error || 'User could not be removed.', true); return; }
        showUserStatus('User removed.', false);
        memberStatusTab = 'deactive';
        document.querySelectorAll('#member-status-tabs button').forEach((tab) => {
          tab.classList.toggle('active', tab.dataset.memberStatus === 'deactive');
        });
        load();
      }
      if (button.dataset.act === 'enable') {
        if (!await askConfirm('Enable user', 'Enable this user?', 'Enable')) return;
        const response = await fetch(`/api/admin/users/${button.dataset.id}/enable`, {method: 'POST'});
        const data = await response.json();
        if (!response.ok) { showUserStatus(data.error || 'User could not be enabled.', true); return; }
        showUserStatus('User enabled.', false);
        memberStatusTab = 'active';
        document.querySelectorAll('#member-status-tabs button').forEach((tab) => {
          tab.classList.toggle('active', tab.dataset.memberStatus === 'active');
        });
        load();
      }
      if (button.dataset.editTeam) {
        const row = button.closest('tr');
        const cell = row.children[0];
        const current = cell.textContent.trim();
        cell.innerHTML = `<input type="text" class="team-name-input" data-original="${escapeHtml(current)}" value="${escapeHtml(current)}">`;
        row.querySelector('.row-actions').innerHTML = `
          <button type="button" class="text-action" data-save-team="${button.dataset.editTeam}" disabled>Save</button>
          <button type="button" class="text-action" data-cancel-team="${button.dataset.editTeam}">Cancel</button>`;
        cell.querySelector('input').focus();
        return;
      }
      if (button.dataset.cancelTeam) {
        load();
        return;
      }
      if (button.dataset.saveTeam) {
        if (button.disabled) return;
        const row = button.closest('tr');
        const name = (row.querySelector('.team-name-input').value || '').trim();
        if (!name) {
          showUserStatus('A team name is required.', true);
          return;
        }
        const response = await fetch(`/api/admin/teams/${button.dataset.saveTeam}`, {
          method: 'PUT', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({name}),
        });
        const data = await response.json();
        if (!response.ok) {
          showUserStatus(data.error || 'Team could not be updated.', true);
          return;
        }
        showUserStatus('Team updated.', false);
        load();
        return;
      }
      if (button.dataset.addTeam) {
        if (button.disabled) return;
        const email = (document.querySelector(`input[data-team="${button.dataset.addTeam}"]`).value || '').trim();
        if (!email) {
          showUserStatus('Enter an email address.', true);
          return;
        }
        const response = await fetch(`/api/admin/teams/${button.dataset.addTeam}/members`, {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({email}),
        });
        const data = await response.json();
        if (!response.ok) {
          showUserStatus(data.error || 'Member could not be added.', true);
          return;
        }
        showUserStatus('Member added.', false);
        load();
      }
      if (button.dataset.removeTeam) {
        const row = button.closest('tr');
        const name = row ? row.children[0].textContent : 'this team';
        if (!await askConfirm('Remove team', `Remove the ${name} team?`, 'Remove')) return;
        const response = await fetch(`/api/admin/teams/${button.dataset.removeTeam}`, {method: 'DELETE'});
        const data = await response.json();
        if (!response.ok) {
          showUserStatus(data.error || 'Team could not be removed.', true);
          return;
        }
        showUserStatus('Team removed.', false);
        teamStatusTab = 'deleted';
        document.querySelectorAll('#team-status-tabs button').forEach((tab) => {
          tab.classList.toggle('active', tab.dataset.teamStatus === 'deleted');
        });
        load();
      }
      if (button.dataset.restoreTeam) {
        const row = button.closest('tr');
        const name = row ? row.children[0].textContent : 'this team';
        if (!await askConfirm('Enable team', `Enable the ${name} team?`, 'Enable')) return;
        const response = await fetch(`/api/admin/teams/${button.dataset.restoreTeam}/restore`, {method: 'POST'});
        const data = await response.json();
        if (!response.ok) {
          showUserStatus(data.error || 'Team could not be enabled.', true);
          return;
        }
        showUserStatus('Team enabled.', false);
        teamStatusTab = 'active';
        document.querySelectorAll('#team-status-tabs button').forEach((tab) => {
          tab.classList.toggle('active', tab.dataset.teamStatus === 'active');
        });
        load();
      }
    });
    load();
    """


def _roles_body() -> str:
    return f"""
    <header class="top"><div><p class="kicker">FORGE Admin control centre</p><h1>Roles and permissions</h1></div>
    </header>
    <p class="muted">Each column is a role. A checked permission is granted by that role record, not by the role name.</p>
    <p id="status" class="muted">Loading roles…</p>
    <p id="save-status" class="muted" hidden></p>
    <div id="roles" class="matrix-wrap" hidden></div>
    """


def _roles_script() -> str:
    return """
    const GROUPS = [
      {name: 'Access', keys: ['access_forge']},
      {name: 'Engineering work', keys: ['run_agents', 'run_workflows', 'run_tests', 'access_repositories', 'create_pull_requests', 'approve_changes', 'manage_projects']},
      {name: 'AI and integrations', keys: ['connect_integrations', 'manage_ai_providers', 'view_ai_usage']},
      {name: 'Administration', keys: ['manage_users', 'manage_permissions', 'manage_workspaces']},
      {name: 'Production', keys: ['trigger_deployments', 'production_operations']},
    ];
    const DETAILS = {
      access_forge: 'Sign in and open FORGE.',
      run_agents: 'Start an agent run.',
      run_workflows: 'Start a workflow.',
      run_tests: 'Queue and run tests.',
      access_repositories: 'Read connected repositories.',
      create_pull_requests: 'Open a pull request or merge request.',
      approve_changes: 'Approve a change before it proceeds.',
      manage_projects: 'Create and edit projects.',
      connect_integrations: 'Connect Slack, Git, or other tools.',
      manage_ai_providers: 'Add providers and store customer keys.',
      view_ai_usage: 'See token usage and estimated cost.',
      manage_users: 'Invite, suspend, and assign people.',
      manage_permissions: 'Change what each role can do.',
      manage_workspaces: 'Create and edit workspaces.',
      trigger_deployments: 'Start a deployment.',
      production_operations: 'Run production-related actions.',
    };
    let roleState = [];
    let editableRoles = [];
    let savedRolePermissions = {};
    function roleSnapshot(roleKey) {
      return [...document.querySelectorAll(`input[data-role="${roleKey}"]:checked`)].map((item) => item.value).sort().join(',');
    }
    function syncRoleSave(roleKey) {
      const button = document.querySelector(`button[data-save="${roleKey}"]`);
      if (!button) return;
      button.disabled = roleSnapshot(roleKey) === savedRolePermissions[roleKey];
    }
    function permissionByKey(permissions, key) {
      return permissions.find((item) => item.permission_key === key);
    }
    function render(data) {
      roleState = data.roles;
      editableRoles = data.editable_roles || [];
      const head = data.roles.map((role) => `
        <th>
          <div class="role-head">
            <strong>${role.name}</strong>
            <span>${role.permissions.length} granted</span>
            ${editableRoles.includes(role.role_key)
              ? `<button type="button" data-save="${role.role_key}" disabled>Save</button>`
              : '<em>Locked</em>'}
          </div>
        </th>`).join('');
      const body = GROUPS.map((group) => {
        const rows = group.keys.map((key) => {
          const permission = permissionByKey(data.permissions, key);
          if (!permission) return '';
          const cells = data.roles.map((role) => {
            const checked = role.permissions.includes(key) ? 'checked' : '';
            const privileged = role.role_key === 'organisation_admin' || role.role_key === 'super_admin';
            const productionRole = privileged || role.role_key === 'admin';
            const aiLocked = ['connect_integrations', 'manage_ai_providers', 'view_ai_usage'].includes(key) && !privileged;
            const adminLocked = ['manage_users', 'manage_permissions', 'manage_workspaces'].includes(key) && !privileged;
            const productionLocked = ['trigger_deployments', 'production_operations'].includes(key) && !productionRole;
            const disabled = !editableRoles.includes(role.role_key) || aiLocked || adminLocked || productionLocked ? 'disabled' : '';
            return `<td><label class="switch"><input type="checkbox" data-role="${role.role_key}" value="${key}" ${checked} ${disabled}><span></span></label></td>`;
          }).join('');
          return `<tr>
            <th>
              <div class="perm">
                <strong>${permission.label}</strong>
                <span>${DETAILS[key] || ''}</span>
                ${permission.sensitive ? '<em>Sensitive</em>' : ''}
              </div>
            </th>
            ${cells}
          </tr>`;
        }).join('');
        return `<tr class="group"><th colspan="${data.roles.length + 1}">${group.name}</th></tr>${rows}`;
      }).join('');
      document.getElementById('roles').innerHTML = `
        <table class="matrix">
          <thead><tr><th>Permission</th>${head}</tr></thead>
          <tbody>${body}</tbody>
        </table>`;
      document.getElementById('roles').hidden = false;
      savedRolePermissions = {};
      editableRoles.forEach((roleKey) => {
        savedRolePermissions[roleKey] = roleSnapshot(roleKey);
        syncRoleSave(roleKey);
      });
    }
    async function load() {
      const response = await fetch('/api/admin/roles');
      if (response.status === 401) { window.location = '/admin'; return; }
      const data = await response.json();
      const status = document.getElementById('status');
      if (!response.ok) { status.textContent = data.error || 'Roles could not be loaded.'; return; }
      render(data);
      status.hidden = true;
    }
    document.getElementById('roles').addEventListener('change', (event) => {
      const input = event.target.closest('input[data-role]');
      if (input) syncRoleSave(input.dataset.role);
    });
    document.body.addEventListener('click', async (event) => {
      const button = event.target.closest('button[data-save]');
      if (!button || button.disabled) return;
      const roleKey = button.dataset.save;
      const permissions = [...document.querySelectorAll(`input[data-role="${roleKey}"]:checked`)].map((item) => item.value);
      const response = await fetch(`/api/admin/roles/${roleKey}/permissions`, {
        method: 'PUT', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({permissions}),
      });
      const data = await response.json();
      const note = document.getElementById('save-status');
      note.hidden = false;
      const role = roleState.find((item) => item.role_key === roleKey);
      note.textContent = response.ok ? `Saved ${role ? role.name : roleKey}.` : (data.error || 'Permissions could not be saved.');
      if (response.ok) load();
    });
    load();
    """


def _workspaces_body() -> str:
    return f"""
    <header class="top"><div><p class="kicker">FORGE Admin control centre</p><h1>Organisations and workspaces</h1></div>
    </header>
    <form id="workspace" class="filters" novalidate>
      <label>Workspace name <input name="name" required></label>
      <button type="submit" id="create-workspace" disabled>Create workspace</button>
    </form>
    <form id="project" class="filters" novalidate>
      <label>Project name <input name="name" required></label>
      <label>Workspace <select name="workspace_id"></select></label>
      <button type="submit" id="create-project" disabled>Create project</button>
    </form>
    <p id="status" class="muted">Loading workspaces…</p>
    <section><h2>Workspaces</h2><ul id="workspaces" class="workspace-list"></ul></section>
    <section><h2>Projects</h2><ul id="projects" class="workspace-list"></ul></section>
    """


def _workspaces_script() -> str:
    return """
    const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[char]));
    const pencilIcon = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M4 20h4l10.5-10.5-4-4L4 16v4z"/><path d="m13.5 6.5 4 4"/></svg>';
    const trashIcon = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M9 3h6l1 2h4v2H4V5h4l1-2zm1 6h2v9h-2V9zm4 0h2v9h-2V9zM7 9h2v9H7V9zM6 21h12a1 1 0 0 0 1-1V8H5v12a1 1 0 0 0 1 1z"/></svg>';
    let editing = null;
    function statusLabel(status) {
      return status === 'active' ? 'Active' : 'Disabled';
    }
    function actionRow(kind, item, extra) {
      const enabled = item.status === 'active';
      const locked = item.slug === 'default' && kind === 'workspace';
      if (editing && editing.kind === kind && editing.id === item.id) {
        return `<li>
          <input data-edit-name="${kind}-${item.id}" data-original="${escapeHtml(item.name)}" value="${escapeHtml(item.name)}">
          <div class="row-actions">
            <button type="button" class="text-action" data-save-${kind}="${item.id}" disabled>Save</button>
            <button type="button" class="text-action" data-cancel-edit="1">Cancel</button>
          </div>
        </li>`;
      }
      return `<li>
        <div>${escapeHtml(item.name)}${extra} · ${statusLabel(item.status)}</div>
        <div class="row-actions">
          ${locked ? '' : (enabled
            ? `<button type="button" class="text-action" data-disable-${kind}="${item.id}">Disable</button>`
            : `<button type="button" class="text-action" data-enable-${kind}="${item.id}">Enable</button>`)}
          <button type="button" class="icon-action edit" data-edit-${kind}="${item.id}" aria-label="Edit ${escapeHtml(item.name)}" title="Edit ${escapeHtml(item.name)}">${pencilIcon}</button>
          ${locked ? '' : `<button type="button" class="icon-action" data-remove-${kind}="${item.id}" aria-label="Delete ${escapeHtml(item.name)}" title="Delete ${escapeHtml(item.name)}">${trashIcon}</button>`}
        </div>
      </li>`;
    }
    async function load() {
      const workspaces = await (await fetch('/api/admin/workspaces')).json();
      const projects = await (await fetch('/api/admin/projects')).json();
      const activeWorkspaces = (workspaces.workspaces || []).filter((item) => item.status === 'active');
      document.querySelector('#project select').innerHTML = activeWorkspaces.map(
        (item) => `<option value="${item.id}">${escapeHtml(item.name)}</option>`).join('');
      document.getElementById('workspaces').innerHTML = (workspaces.workspaces || []).map(
        (item) => actionRow('workspace', item, '')
      ).join('') || '<li>No workspaces yet.</li>';
      document.getElementById('projects').innerHTML = (projects.projects || []).map(
        (item) => actionRow('project', item, item.workspace_name ? ` · ${escapeHtml(item.workspace_name)}` : '')
      ).join('') || '<li>No projects yet.</li>';
      document.getElementById('status').hidden = true;
      syncCreateForms();
    }
    function syncCreateForms() {
      const workspace = document.getElementById('workspace');
      const project = document.getElementById('project');
      document.getElementById('create-workspace').disabled = !(workspace.name.value || '').trim();
      document.getElementById('create-project').disabled = !(project.name.value || '').trim() || !project.workspace_id.value;
    }
    function syncInlineSave(input) {
      const button = input.closest('li') && input.closest('li').querySelector('button[data-save-workspace], button[data-save-project]');
      if (!button) return;
      const current = (input.value || '').trim();
      button.disabled = !current || current === (input.dataset.original || '').trim();
    }
    async function saveEdit(kind, id) {
      const input = document.querySelector(`[data-edit-name="${kind}-${id}"]`);
      const name = input ? input.value.trim() : '';
      if (!name) {
        await showPageNotice(kind === 'workspace' ? 'Workspace' : 'Project', `Enter a ${kind} name.`);
        return;
      }
      const response = await fetch(`/api/admin/${kind}s/${id}`, {
        method: 'PUT', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({name}),
      });
      const data = await response.json();
      if (!response.ok) {
        await showPageNotice(kind === 'workspace' ? 'Workspace' : 'Project', data.error || `${kind === 'workspace' ? 'Workspace' : 'Project'} could not be saved.`);
        return;
      }
      editing = null;
      load();
    }
    document.getElementById('workspace').addEventListener('input', syncCreateForms);
    document.getElementById('project').addEventListener('input', syncCreateForms);
    document.getElementById('project').addEventListener('change', syncCreateForms);
    document.body.addEventListener('input', (event) => {
      const input = event.target.closest('[data-edit-name]');
      if (input) syncInlineSave(input);
    });
    document.getElementById('workspace').addEventListener('submit', async (event) => {
      event.preventDefault();
      if (document.getElementById('create-workspace').disabled) return;
      const response = await fetch('/api/admin/workspaces', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({name: event.target.name.value}),
      });
      const data = await response.json();
      if (!response.ok) await showPageNotice('Workspace', data.error || 'Workspace could not be created.');
      load();
    });
    document.getElementById('project').addEventListener('submit', async (event) => {
      event.preventDefault();
      if (document.getElementById('create-project').disabled) return;
      const response = await fetch('/api/admin/projects', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({name: event.target.name.value, workspace_id: Number(event.target.workspace_id.value)}),
      });
      const data = await response.json();
      if (!response.ok) await showPageNotice('Project', data.error || 'Project could not be created.');
      load();
    });
    document.body.addEventListener('click', async (event) => {
      const editWorkspace = event.target.closest('[data-edit-workspace]');
      const editProject = event.target.closest('[data-edit-project]');
      const saveWorkspace = event.target.closest('[data-save-workspace]');
      const saveProject = event.target.closest('[data-save-project]');
      const cancel = event.target.closest('[data-cancel-edit]');
      const removeWorkspace = event.target.closest('[data-remove-workspace]');
      const removeProject = event.target.closest('[data-remove-project]');
      const disableWorkspace = event.target.closest('[data-disable-workspace]');
      const enableWorkspace = event.target.closest('[data-enable-workspace]');
      const disableProject = event.target.closest('[data-disable-project]');
      const enableProject = event.target.closest('[data-enable-project]');
      if (editWorkspace) { editing = {kind: 'workspace', id: Number(editWorkspace.dataset.editWorkspace)}; load(); return; }
      if (editProject) { editing = {kind: 'project', id: Number(editProject.dataset.editProject)}; load(); return; }
      if (saveWorkspace) { if (!saveWorkspace.disabled) await saveEdit('workspace', Number(saveWorkspace.dataset.saveWorkspace)); return; }
      if (saveProject) { if (!saveProject.disabled) await saveEdit('project', Number(saveProject.dataset.saveProject)); return; }
      if (cancel) { editing = null; load(); return; }
      if (removeWorkspace) {
        if (!await askPageConfirm('Delete workspace', 'Delete this workspace?', 'Delete')) return;
        const response = await fetch(`/api/admin/workspaces/${removeWorkspace.dataset.removeWorkspace}/remove`, {method: 'POST'});
        const data = await response.json();
        if (!response.ok) await showPageNotice('Workspace', data.error || 'Workspace could not be removed.');
        load();
        return;
      }
      if (removeProject) {
        if (!await askPageConfirm('Delete project', 'Delete this project?', 'Delete')) return;
        const response = await fetch(`/api/admin/projects/${removeProject.dataset.removeProject}/remove`, {method: 'POST'});
        const data = await response.json();
        if (!response.ok) await showPageNotice('Project', data.error || 'Project could not be removed.');
        load();
        return;
      }
      const workspaceToggle = disableWorkspace || enableWorkspace;
      const projectToggle = disableProject || enableProject;
      if (workspaceToggle) {
        const enable = Boolean(enableWorkspace);
        const confirmed = await askPageConfirm(
          enable ? 'Enable workspace' : 'Disable workspace',
          enable ? 'Enable this workspace?' : 'Disable this workspace?',
          enable ? 'Enable' : 'Disable',
        );
        if (!confirmed) return;
        const id = enable ? enableWorkspace.dataset.enableWorkspace : disableWorkspace.dataset.disableWorkspace;
        const response = await fetch(`/api/admin/workspaces/${id}/${enable ? 'enable' : 'disable'}`, {method: 'POST'});
        const data = await response.json();
        if (!response.ok) await showPageNotice('Workspace', data.error || 'Workspace could not be updated.');
        load();
        return;
      }
      if (projectToggle) {
        const enable = Boolean(enableProject);
        const confirmed = await askPageConfirm(
          enable ? 'Enable project' : 'Disable project',
          enable ? 'Enable this project?' : 'Disable this project?',
          enable ? 'Enable' : 'Disable',
        );
        if (!confirmed) return;
        const id = enable ? enableProject.dataset.enableProject : disableProject.dataset.disableProject;
        const response = await fetch(`/api/admin/projects/${id}/${enable ? 'enable' : 'disable'}`, {method: 'POST'});
        const data = await response.json();
        if (!response.ok) await showPageNotice('Project', data.error || 'Project could not be updated.');
        load();
      }
    });
    load();
    """


def _invite_page(token: str) -> str:
    from ondemand.admin import _shell

    safe = html.escape(token)
    body = f"""
    <p class="kicker">FORGE Admin control centre</p>
    <h1>Accept invitation</h1>
    <form id="accept" novalidate>
      <input type="hidden" name="token" value="{safe}">
      <label>Password <input name="password" type="password" autocomplete="new-password"></label>
      <p class="hint">Use at least 10 characters, 1 capital letter, and 1 special character. This link expires in 1 hour.</p>
      <button type="submit" id="accept-invite" disabled>Accept invitation</button>
      <p id="error" class="form-error" hidden></p>
    </form>
    """
    script = """
    const form = document.getElementById('accept');
    const error = document.getElementById('error');
    function showInviteError(message) {
      error.hidden = false;
      error.textContent = message;
      form.password.classList.add('invalid');
      form.password.focus();
    }
    form.password.addEventListener('input', () => {
      form.password.classList.remove('invalid');
      error.hidden = true;
      document.getElementById('accept-invite').disabled = !(form.password.value || '');
    });
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (document.getElementById('accept-invite').disabled) return;
      error.hidden = true;
      form.password.classList.remove('invalid');
      const password = form.password.value || '';
      if (!password) {
        showInviteError('Enter a password.');
        return;
      }
      if (password.length < 10 || !/[A-Z]/.test(password) || !/[^A-Za-z0-9]/.test(password)) {
        showInviteError('Use a password of at least 10 characters, 1 capital letter, and 1 special character.');
        return;
      }
      const response = await fetch('/api/admin/invitations/accept', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({token: form.token.value, password}),
      });
      const data = await response.json();
      if (!response.ok) {
        showInviteError(data.error || 'Invitation could not be accepted.');
        return;
      }
      window.location = '/admin';
    });
    """
    return _shell("Accept invitation", body, script)
