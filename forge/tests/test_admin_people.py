"""Milestone 2: invitations, roles, permissions, and tenant isolation."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient

from ondemand.admin import bootstrap_admin, hash_password
from ondemand.app import create_app
from ondemand.store import Store


def _client(tmp_path, email="admin@example.com", password="correct-horse"):
    store = Store(tmp_path / "ondemand.sqlite")
    bootstrap_admin(store, email=email, password=password)
    service = SimpleNamespace(store=store, reports_dir=None, runner=None, public_url="http://test")
    client = TestClient(create_app(service, signing_secret="s"))
    client.post("/api/admin/session", json={"email": email, "password": password})
    return client, store


def _team_id(client, name="Platform"):
    created = client.post("/api/admin/teams", json={"name": name})
    assert created.status_code == 200
    return created.json()["id"]


def test_roles_are_seeded_with_least_privilege_defaults(tmp_path):
    client, store = _client(tmp_path)
    roles = {row["role_key"]: row for row in client.get("/api/admin/roles").json()["roles"]}
    assert list(roles) == [
        "organisation_admin", "super_admin", "admin", "developer", "viewer",
    ]
    assert [roles[key]["name"] for key in roles] == [
        "Owner", "Super Admin", "Admin", "Developer", "Viewer",
    ]
    assert "manage_users" not in roles["viewer"]["permissions"]
    assert roles["organisation_admin"]["name"] == "Owner"
    assert "production_operations" in roles["organisation_admin"]["permissions"]
    assert "production_operations" in roles["super_admin"]["permissions"]
    assert "production_operations" in roles["admin"]["permissions"]
    assert "production_operations" not in roles["developer"]["permissions"]
    assert "manage_ai_providers" in roles["organisation_admin"]["permissions"]
    assert "manage_ai_providers" in roles["super_admin"]["permissions"]
    assert "manage_ai_providers" not in roles["admin"]["permissions"]
    assert "manage_users" in roles["organisation_admin"]["permissions"]
    assert "manage_users" not in roles["admin"]["permissions"]
    assert "view_ai_usage" not in roles["developer"]["permissions"]
    assert "run_tests" in roles["developer"]["permissions"]
    blocked_ai = client.put(
        "/api/admin/roles/developer/permissions",
        json={"permissions": ["access_forge", "manage_ai_providers"]},
    )
    assert blocked_ai.status_code == 400
    blocked_admin = client.put(
        "/api/admin/roles/admin/permissions",
        json={"permissions": ["access_forge", "manage_users"]},
    )
    assert blocked_admin.status_code == 400
    blocked_production = client.put(
        "/api/admin/roles/developer/permissions",
        json={"permissions": ["access_forge", "production_operations"]},
    )
    assert blocked_production.status_code == 400
    assert store.conn.execute("SELECT COUNT(*) FROM permissions").fetchone()[0] >= 16


def test_invitation_accept_and_revoke(tmp_path):
    client, store = _client(tmp_path)
    team_id = _team_id(client)
    missing_team = client.post("/api/admin/invitations", json={"email": "dev@example.com", "role_key": "developer"})
    assert missing_team.status_code == 400
    assert missing_team.json()["error"] == "Select a team."
    second_team = _team_id(client, "QA")
    multi = client.post(
        "/api/admin/invitations",
        json={"email": "multi@example.com", "role_key": "developer", "team_ids": [team_id, second_team]},
    )
    assert multi.status_code == 200
    multi_token = multi.json()["accept_path"].split("token=", 1)[1]
    assert client.post("/api/admin/invitations/accept", json={"token": multi_token, "password": "Developer-1!"}).status_code == 200
    multi_user = store.conn.execute("SELECT id FROM users WHERE email = 'multi@example.com'").fetchone()["id"]
    multi_teams = {
        row["team_id"]
        for row in store.conn.execute("SELECT team_id FROM team_members WHERE user_id = ?", (multi_user,))
    }
    assert multi_teams == {team_id, second_team}
    created = client.post("/api/admin/invitations", json={"email": "dev@example.com", "role_key": "developer", "team_id": team_id})
    assert created.status_code == 200
    path = created.json()["accept_path"]
    assert created.json()["accept_url"].endswith(path)
    assert created.json()["accept_url"].startswith("http")
    token = path.split("token=", 1)[1]
    invalid = client.post("/api/admin/invitations", json={"email": "not-an-email", "role_key": "developer", "team_id": team_id})
    assert invalid.status_code == 400
    assert invalid.json()["error"] == "Enter a valid email address."
    assert "dev@example.com" in created.json()["email"]
    weak = client.post("/api/admin/invitations/accept", json={"token": token, "password": "developer-pass"})
    assert weak.status_code == 400
    assert weak.json()["error"] == "Use a password of at least 10 characters, 1 capital letter, and 1 special character."
    accepted = client.post("/api/admin/invitations/accept", json={"token": token, "password": "Developer-1!"})
    assert accepted.status_code == 200
    user = store.conn.execute("SELECT id, status FROM users WHERE email = 'dev@example.com'").fetchone()
    assert user["status"] == "active"
    assigned = store.conn.execute(
        "SELECT 1 FROM team_members WHERE team_id = ? AND user_id = ?",
        (team_id, user["id"]),
    ).fetchone()
    assert assigned is not None
    again_invite = client.post("/api/admin/invitations", json={"email": "dev@example.com", "role_key": "developer", "team_id": team_id})
    again_token = again_invite.json()["accept_path"].split("token=", 1)[1]
    client.post("/api/admin/invitations/accept", json={"token": again_token, "password": "Developer-1!"})
    memberships = store.conn.execute(
        "SELECT COUNT(*) FROM memberships WHERE user_id = (SELECT id FROM users WHERE email = 'dev@example.com')"
    ).fetchone()[0]
    assert memberships == 1
    again = client.post("/api/admin/invitations/accept", json={"token": token, "password": "Developer-1!"})
    assert again.status_code == 400

    pending = client.post("/api/admin/invitations", json={"email": "qa@example.com", "role_key": "developer", "team_id": team_id})
    invitation_id = store.conn.execute(
        "SELECT id FROM invitations WHERE email = 'qa@example.com'"
    ).fetchone()["id"]
    revoked = client.post(f"/api/admin/invitations/{invitation_id}/revoke")
    assert revoked.status_code == 200
    token = pending.json()["accept_path"].split("token=", 1)[1]
    blocked = client.post("/api/admin/invitations/accept", json={"token": token, "password": "Qa-engineer1!"})
    assert blocked.status_code == 400
    invite_page = client.get(pending.json()["accept_path"])
    assert invite_page.status_code == 200
    assert 'id="accept" novalidate' in invite_page.text
    assert "minlength=" not in invite_page.text
    assert "Use a password of at least 10 characters, 1 capital letter, and 1 special character." in invite_page.text
    assert "This link expires in 1 hour." in invite_page.text
    assert "This link expires in 1 hour." in pending.json()["note"]
    assert 'class="form-error"' in invite_page.text
    resent = client.post(f"/api/admin/invitations/{invitation_id}/resend")
    assert resent.status_code == 200
    store.conn.execute(
        """INSERT INTO invitations (
            organisation_id, email, role_key, token_hash, status, expires_at, created_at
        ) VALUES (
            (SELECT id FROM organisations WHERE slug = 'default'),
            'noteam@example.com', 'developer', 'noteam', 'revoked', '2099-01-01', '2026-12-23T00:00:00+00:00'
        )"""
    )
    store.conn.commit()
    missing_team_id = store.conn.execute(
        "SELECT id FROM invitations WHERE email = 'noteam@example.com'"
    ).fetchone()["id"]
    blocked_resend = client.post(f"/api/admin/invitations/{missing_team_id}/resend")
    assert blocked_resend.status_code == 400
    assert blocked_resend.json()["error"] == "Select a team to resend this invitation."
    chosen_resend = client.post(f"/api/admin/invitations/{missing_team_id}/resend", json={"team_id": team_id})
    assert chosen_resend.status_code == 200
    assert store.conn.execute(
        "SELECT team_id, status FROM invitations WHERE id = ?", (missing_team_id,)
    ).fetchone()["team_id"] == team_id
    resent_token = resent.json()["accept_path"].split("token=", 1)[1]
    assert resent_token != token
    still_blocked = client.post("/api/admin/invitations/accept", json={"token": token, "password": "Qa-engineer1!"})
    assert still_blocked.status_code == 400
    accepted_resend = client.post("/api/admin/invitations/accept", json={"token": resent_token, "password": "Qa-engineer1!"})
    assert accepted_resend.status_code == 200
    expires = store.conn.execute(
        "SELECT expires_at, created_at FROM invitations WHERE email = 'qa@example.com'"
    ).fetchone()
    created_at = datetime.fromisoformat(expires["created_at"])
    expires_at = datetime.fromisoformat(expires["expires_at"])
    assert timedelta(minutes=50) <= (expires_at - created_at) <= timedelta(hours=1, minutes=5)

    expired = client.post("/api/admin/invitations", json={"email": "late@example.com", "role_key": "developer", "team_id": team_id})
    expired_token = expired.json()["accept_path"].split("token=", 1)[1]
    store.conn.execute(
        "UPDATE invitations SET expires_at = ? WHERE email = 'late@example.com'",
        ((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),),
    )
    store.conn.commit()
    expired_accept = client.post("/api/admin/invitations/accept", json={"token": expired_token, "password": "Late-password1!"})
    assert expired_accept.status_code == 400
    assert expired_accept.json()["error"] == "This invitation link has expired."
    again_late = client.post("/api/admin/invitations", json={"email": "late@example.com", "role_key": "developer", "team_id": team_id})
    assert again_late.status_code == 200


def test_viewer_cannot_invite_or_change_permissions(tmp_path):
    client, store = _client(tmp_path)
    now = "2026-12-23T00:00:00+00:00"
    org_id = store.conn.execute("SELECT id FROM organisations WHERE slug = 'default'").fetchone()["id"]
    workspace_id = store.conn.execute("SELECT id FROM workspaces WHERE organisation_id = ?", (org_id,)).fetchone()["id"]
    store.conn.execute(
        "INSERT INTO users (email, password_hash, status, created_at) VALUES (?, ?, 'active', ?)",
        ("viewer@example.com", hash_password("viewer-password"), now),
    )
    user_id = store.conn.execute("SELECT id FROM users WHERE email = 'viewer@example.com'").fetchone()["id"]
    store.conn.execute(
        """INSERT INTO memberships (user_id, organisation_id, workspace_id, role_key, created_at)
           VALUES (?, ?, ?, 'viewer', ?)""",
        (user_id, org_id, workspace_id, now),
    )
    store.conn.commit()
    viewer = TestClient(client.app)
    signed = viewer.post("/api/admin/session", json={"email": "viewer@example.com", "password": "viewer-password"})
    assert signed.status_code == 403
    denied = viewer.post("/api/admin/invitations", json={"email": "other@example.com", "role_key": "developer"})
    assert denied.status_code == 401


def test_permission_change_is_enforced_on_the_server(tmp_path):
    client, store = _client(tmp_path)
    updated = client.put(
        "/api/admin/roles/viewer/permissions",
        json={"permissions": ["access_forge", "manage_users"]},
    )
    assert updated.status_code == 400
    updated = client.put(
        "/api/admin/roles/viewer/permissions",
        json={"permissions": ["access_forge", "run_tests"]},
    )
    assert updated.status_code == 200
    now = "2026-12-23T00:00:00+00:00"
    org_id = store.conn.execute("SELECT id FROM organisations WHERE slug = 'default'").fetchone()["id"]
    workspace_id = store.conn.execute("SELECT id FROM workspaces WHERE organisation_id = ?", (org_id,)).fetchone()["id"]
    store.conn.execute(
        "INSERT INTO users (email, password_hash, status, created_at) VALUES (?, ?, 'active', ?)",
        ("dev@example.com", hash_password("developer-pass"), now),
    )
    user_id = store.conn.execute("SELECT id FROM users WHERE email = 'dev@example.com'").fetchone()["id"]
    store.conn.execute(
        """INSERT INTO memberships (user_id, organisation_id, workspace_id, role_key, created_at)
           VALUES (?, ?, ?, 'developer', ?)""",
        (user_id, org_id, workspace_id, now),
    )
    store.conn.commit()
    developer = TestClient(client.app)
    signed = developer.post("/api/admin/session", json={"email": "dev@example.com", "password": "developer-pass"})
    assert signed.status_code == 200
    team_id = _team_id(client)
    allowed = developer.post("/api/admin/invitations", json={"email": "new@example.com", "role_key": "developer", "team_id": team_id})
    assert allowed.status_code == 200
    blocked = developer.post("/api/admin/invitations", json={"email": "boss@example.com", "role_key": "admin"})
    assert blocked.status_code == 403
    roles = {row["role_key"]: row for row in client.get("/api/admin/roles").json()["roles"]}
    assert "run_tests" in roles["viewer"]["permissions"]


def test_suspend_and_workspace_stay_inside_the_organisation(tmp_path):
    client, store = _client(tmp_path)
    team_id = _team_id(client)
    created = client.post("/api/admin/invitations", json={"email": "dev@example.com", "role_key": "developer", "team_id": team_id})
    token = created.json()["accept_path"].split("token=", 1)[1]
    client.post("/api/admin/invitations/accept", json={"token": token, "password": "Developer-1!"})
    user_id = store.conn.execute("SELECT id FROM users WHERE email = 'dev@example.com'").fetchone()["id"]
    suspended = client.post(f"/api/admin/users/{user_id}/suspend")
    assert suspended.status_code == 200
    login = TestClient(client.app).post(
        "/api/admin/session", json={"email": "dev@example.com", "password": "developer-pass"}
    )
    assert login.status_code == 401

    workspace = client.post("/api/admin/workspaces", json={"name": "Platform"})
    assert workspace.status_code == 200
    project = client.post(
        "/api/admin/projects",
        json={"name": "Checkout", "workspace_id": workspace.json()["id"]},
    )
    assert project.status_code == 200

    now = "2026-12-23T00:00:00+00:00"
    store.conn.execute(
        "INSERT INTO organisations (slug, name, status, retention_days, created_at) VALUES ('other', 'Other', 'active', 365, ?)",
        (now,),
    )
    other_id = store.conn.execute("SELECT id FROM organisations WHERE slug = 'other'").fetchone()["id"]
    store.conn.execute(
        """INSERT INTO invitations (
            organisation_id, email, role_key, token_hash, status, expires_at, created_at
        ) VALUES (?, 'secret@example.com', 'viewer', 'abc', 'pending', '2099-01-01', ?)""",
        (other_id, now),
    )
    store.conn.commit()
    listing = client.get("/api/admin/users").json()
    assert all(item["email"] != "secret@example.com" for item in listing["invitations"])


def _add_member(store, email, password, role_key):
    now = "2026-12-23T00:00:00+00:00"
    org_id = store.conn.execute("SELECT id FROM organisations WHERE slug = 'default'").fetchone()["id"]
    workspace_id = store.conn.execute("SELECT id FROM workspaces WHERE organisation_id = ?", (org_id,)).fetchone()["id"]
    store.conn.execute(
        "INSERT INTO users (email, password_hash, status, created_at) VALUES (?, ?, 'active', ?)",
        (email, hash_password(password), now),
    )
    user_id = store.conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()["id"]
    store.conn.execute(
        """INSERT INTO memberships (user_id, organisation_id, workspace_id, role_key, created_at)
           VALUES (?, ?, ?, ?, ?)""",
        (user_id, org_id, workspace_id, role_key, now),
    )
    store.conn.commit()
    return user_id


def test_owner_and_super_admin_role_edit_limits(tmp_path):
    client, store = _client(tmp_path)
    blocked_owner = client.put(
        "/api/admin/roles/organisation_admin/permissions",
        json={"permissions": ["access_forge", "manage_users"]},
    )
    assert blocked_owner.status_code == 403
    blocked_super = client.put(
        "/api/admin/roles/super_admin/permissions",
        json={"permissions": ["access_forge"]},
    )
    assert blocked_super.status_code == 403
    allowed = client.put(
        "/api/admin/roles/developer/permissions",
        json={"permissions": ["access_forge", "run_tests"]},
    )
    assert allowed.status_code == 200
    invite_owner = client.post("/api/admin/invitations", json={"email": "owner@example.com", "role_key": "organisation_admin", "team_id": _team_id(client)})
    assert invite_owner.status_code == 403

    _add_member(store, "owner@example.com", "owner-password", "organisation_admin")
    owner = TestClient(client.app)
    signed = owner.post("/api/admin/session", json={"email": "owner@example.com", "password": "owner-password"})
    assert signed.status_code == 200
    changed = owner.put(
        "/api/admin/roles/super_admin/permissions",
        json={"permissions": ["access_forge", "manage_users", "manage_permissions"]},
    )
    assert changed.status_code == 200
    roles = {row["role_key"]: row for row in owner.get("/api/admin/roles").json()["roles"]}
    assert "manage_permissions" in roles["super_admin"]["permissions"]
    assert "run_agents" not in roles["super_admin"]["permissions"]


def test_developer_and_admin_can_invite_only_allowed_roles(tmp_path):
    client, store = _client(tmp_path)
    _add_member(store, "dev@example.com", "developer-pass", "developer")
    _add_member(store, "lead@example.com", "admin-password", "admin")
    developer = TestClient(client.app)
    assert developer.post("/api/admin/session", json={"email": "dev@example.com", "password": "developer-pass"}).status_code == 200
    team_id = _team_id(client)
    assert developer.post("/api/admin/invitations", json={"email": "newdev@example.com", "role_key": "developer", "team_id": team_id}).status_code == 200
    assert developer.post("/api/admin/invitations", json={"email": "newview@example.com", "role_key": "viewer", "team_id": team_id}).status_code == 200
    assert developer.post("/api/admin/invitations", json={"email": "newadmin@example.com", "role_key": "admin", "team_id": team_id}).status_code == 403
    admin = TestClient(client.app)
    assert admin.post("/api/admin/session", json={"email": "lead@example.com", "password": "admin-password"}).status_code == 200
    assert admin.post("/api/admin/invitations", json={"email": "peer@example.com", "role_key": "admin", "team_id": team_id}).status_code == 200
    assert admin.post("/api/admin/invitations", json={"email": "boss@example.com", "role_key": "organisation_admin", "team_id": team_id}).status_code == 403
    assert admin.get("/admin/roles").status_code == 403
    assert developer.get("/admin/users").status_code == 200
    page = client.get("/admin/users")
    assert page.status_code == 200
    assert "<h1>User and team management</h1>" in page.text
    assert "<h1>Users</h1>" not in page.text
    assert 'data-save-role="${user.id}" disabled' in page.text
    assert "button.disabled = select.value === user.role_key" in page.text
    assert 'class="text-action" data-act="suspend"' in page.text
    assert "<th>Team</th><th>Status</th><th>Actions</th>" in page.text
    assert "Create user" in page.text
    assert "disabled>Create team" in page.text
    assert "disabled>Create user" in page.text
    assert "syncCreateButtons()" in page.text
    assert 'data-tip="Enter a team name"' in page.text
    assert 'data-tip="Enter an email address and select a team"' in page.text
    assert 'data-tip="Change the role first"' in page.text
    assert 'data-tip="Enter an email address"' in page.text
    assert 'id="invite-teams"' in page.text
    assert 'name="team_ids"' in page.text
    assert page.text.index("<h2>Teams</h2>") < page.text.index("Create team") < page.text.index("<h2>Members</h2>")
    assert page.text.index("<h2>Members</h2>") < page.text.index("Create user") < page.text.index("Active users")
    assert page.text.count('class="panel"') == 2
    assert "<h2>Users</h2>" not in page.text
    assert "<h2>Invitations</h2>" not in page.text
    assert 'id="invites"' not in page.text
    assert "pending invitation" in page.text
    assert "revoked the invitation" in page.text
    assert 'class="text-action" data-revoke=' in page.text
    assert "Resend invitation" in page.text
    assert "askResendTeam" in page.text
    assert 'id="confirm-team"' in page.text
    assert 'data-act="enable"' in page.text
    assert 'input type="text" data-team=' in page.text
    assert 'data-add-team="${team.id}" disabled' in page.text
    assert "setTip(button, ready ? '' : 'Enter an email address')" in page.text
    assert "select data-team=" not in page.text
    assert "event.target.reset()" in page.text
    assert "Active users" in page.text
    assert "Deactive users" in page.text
    assert "Active Team" in page.text
    assert "Deleted Team" in page.text
    assert 'data-team-status="deleted"' in page.text
    assert "data-restore-team=" in page.text
    assert 'data-member-status="deactive"' in page.text
    assert "data-remove-team=" in page.text
    assert "data-edit-team=" in page.text
    assert 'class="members-toolbar"' in page.text
    assert page.text.index("Active users") < page.text.index('id="user-search"')


def test_removed_active_user_can_be_enabled(tmp_path):
    client, store = _client(tmp_path)
    team_id = _team_id(client)
    created = client.post(
        "/api/admin/invitations",
        json={"email": "dev@example.com", "role_key": "developer", "team_id": team_id},
    )
    token = created.json()["accept_path"].split("token=", 1)[1]
    client.post("/api/admin/invitations/accept", json={"token": token, "password": "Developer-1!"})
    user_id = store.conn.execute("SELECT id FROM users WHERE email = 'dev@example.com'").fetchone()["id"]
    removed = client.delete(f"/api/admin/users/{user_id}")
    assert removed.status_code == 200
    stored = store.conn.execute("SELECT status FROM users WHERE id = ?", (user_id,)).fetchone()
    assert stored["status"] == "removed"
    assert store.conn.execute(
        "SELECT 1 FROM memberships WHERE user_id = ? AND organisation_id = (SELECT id FROM organisations WHERE slug = 'default')",
        (user_id,),
    ).fetchone() is not None
    assert store.conn.execute(
        "SELECT 1 FROM team_members WHERE team_id = ? AND user_id = ?",
        (team_id, user_id),
    ).fetchone() is not None
    login = TestClient(client.app).post(
        "/api/admin/session", json={"email": "dev@example.com", "password": "developer-pass"}
    )
    assert login.status_code == 401
    listed = client.get("/api/admin/users").json()
    removed_user = next(item for item in listed["users"] if item["email"] == "dev@example.com")
    assert removed_user["status"] == "removed"
    blocked_enable = client.post(f"/api/admin/users/{user_id}/activate")
    assert blocked_enable.status_code == 400
    enabled = client.post(f"/api/admin/users/{user_id}/enable")
    assert enabled.status_code == 200
    assert store.conn.execute("SELECT status FROM users WHERE id = ?", (user_id,)).fetchone()["status"] == "active"
    signed = TestClient(client.app).post(
        "/api/admin/session", json={"email": "dev@example.com", "password": "Developer-1!"}
    )
    assert signed.status_code == 200
    suspended = client.post(f"/api/admin/users/{user_id}/suspend")
    assert suspended.status_code == 200
    assert client.delete(f"/api/admin/users/{user_id}").status_code == 400
    _add_member(store, "lead@example.com", "admin-password", "admin")
    admin = TestClient(client.app)
    assert admin.post("/api/admin/session", json={"email": "lead@example.com", "password": "admin-password"}).status_code == 200
    client.post(f"/api/admin/users/{user_id}/activate")
    client.delete(f"/api/admin/users/{user_id}")
    assert admin.post(f"/api/admin/users/{user_id}/enable").status_code == 403


def test_team_member_can_be_added_by_email(tmp_path):
    client, store = _client(tmp_path)
    team_id = _team_id(client)
    created = client.post(
        "/api/admin/invitations",
        json={"email": "dev@example.com", "role_key": "developer", "team_id": team_id},
    )
    token = created.json()["accept_path"].split("token=", 1)[1]
    client.post("/api/admin/invitations/accept", json={"token": token, "password": "Developer-1!"})
    other = client.post("/api/admin/teams", json={"name": "Checkout"})
    added = client.post(f"/api/admin/teams/{other.json()['id']}/members", json={"email": "dev@example.com"})
    assert added.status_code == 200
    missing = client.post(f"/api/admin/teams/{other.json()['id']}/members", json={"email": "nobody@example.com"})
    assert missing.status_code == 404
    user_id = store.conn.execute("SELECT id FROM users WHERE email = 'dev@example.com'").fetchone()["id"]
    assigned = store.conn.execute(
        "SELECT 1 FROM team_members WHERE team_id = ? AND user_id = ?",
        (other.json()["id"], user_id),
    ).fetchone()
    assert assigned is not None
    still_on_first = store.conn.execute(
        "SELECT 1 FROM team_members WHERE team_id = ? AND user_id = ?",
        (team_id, user_id),
    ).fetchone()
    assert still_on_first is not None
    listed = next(item for item in client.get("/api/admin/users").json()["users"] if item["email"] == "dev@example.com")
    assert "Platform" in listed["teams"]
    assert "Checkout" in listed["teams"]


def test_only_owner_and_super_admin_can_remove_a_team(tmp_path):
    client, store = _client(tmp_path)
    team_id = _team_id(client, "Removable")
    member_id = _add_member(store, "dev@example.com", "developer-pass", "developer")
    store.conn.execute("INSERT INTO team_members (team_id, user_id) VALUES (?, ?)", (team_id, member_id))
    store.conn.commit()
    _add_member(store, "lead@example.com", "admin-password", "admin")
    _add_member(store, "owner@example.com", "owner-password", "organisation_admin")
    developer = TestClient(client.app)
    assert developer.post("/api/admin/session", json={"email": "dev@example.com", "password": "developer-pass"}).status_code == 200
    assert developer.delete(f"/api/admin/teams/{team_id}").status_code == 403
    admin = TestClient(client.app)
    assert admin.post("/api/admin/session", json={"email": "lead@example.com", "password": "admin-password"}).status_code == 200
    assert admin.delete(f"/api/admin/teams/{team_id}").status_code == 403
    owner = TestClient(client.app)
    assert owner.post("/api/admin/session", json={"email": "owner@example.com", "password": "owner-password"}).status_code == 200
    removed = owner.delete(f"/api/admin/teams/{team_id}")
    assert removed.status_code == 200
    deleted = store.conn.execute("SELECT name, status FROM teams WHERE id = ?", (team_id,)).fetchone()
    assert deleted["name"] == "Removable"
    assert deleted["status"] == "deleted"
    listed = {row["id"]: row for row in client.get("/api/admin/teams").json()["teams"]}
    assert listed[team_id]["status"] == "deleted"
    blocked_invite = client.post(
        "/api/admin/invitations",
        json={"email": "gone@example.com", "role_key": "developer", "team_id": team_id},
    )
    assert blocked_invite.status_code == 400
    assert developer.post(f"/api/admin/teams/{team_id}/restore").status_code == 403
    assert admin.post(f"/api/admin/teams/{team_id}/restore").status_code == 403
    restored = owner.post(f"/api/admin/teams/{team_id}/restore")
    assert restored.status_code == 200
    assert store.conn.execute("SELECT status FROM teams WHERE id = ?", (team_id,)).fetchone()["status"] == "active"
    assert store.conn.execute(
        "SELECT 1 FROM team_members WHERE team_id = ? AND user_id = ?",
        (team_id, member_id),
    ).fetchone() is not None
    assert client.delete(f"/api/admin/teams/{team_id}").status_code == 200
    other = _team_id(client, "Keep")
    renamed = client.put(f"/api/admin/teams/{other}", json={"name": "Kept"})
    assert renamed.status_code == 200
    assert store.conn.execute("SELECT name FROM teams WHERE id = ?", (other,)).fetchone()["name"] == "Kept"
    assert client.delete(f"/api/admin/teams/{other}").status_code == 200
    page = client.get("/admin/users")
    assert "data-remove-team=" in page.text
    assert "data-edit-team=" in page.text
    assert "data-restore-team=" in page.text
    assert "Active Team" in page.text
    assert "Deleted Team" in page.text


def test_workspace_and_project_can_be_edited_disabled_and_removed(tmp_path):
    client, store = _client(tmp_path)
    default_id = store.conn.execute("SELECT id FROM workspaces WHERE slug = 'default'").fetchone()["id"]
    blocked = client.post(f"/api/admin/workspaces/{default_id}/remove")
    assert blocked.status_code == 400
    assert "Default workspace cannot be removed" in blocked.json()["error"]
    created = client.post("/api/admin/workspaces", json={"name": "Platform"})
    workspace_id = created.json()["id"]
    renamed = client.put(f"/api/admin/workspaces/{workspace_id}", json={"name": "Platform team"})
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Platform team"
    project = client.post("/api/admin/projects", json={"name": "Checkout", "workspace_id": workspace_id})
    project_id = project.json()["id"]
    edited = client.put(f"/api/admin/projects/{project_id}", json={"name": "Checkout app"})
    assert edited.status_code == 200
    disabled = client.post(f"/api/admin/workspaces/{workspace_id}/disable")
    assert disabled.status_code == 200
    blocked_project = client.post(
        "/api/admin/projects", json={"name": "Later", "workspace_id": workspace_id}
    )
    assert blocked_project.status_code == 400
    enabled = client.post(f"/api/admin/workspaces/{workspace_id}/enable")
    assert enabled.status_code == 200
    assert client.post(f"/api/admin/projects/{project_id}/disable").status_code == 200
    assert client.post(f"/api/admin/projects/{project_id}/enable").status_code == 200
    assert client.post(f"/api/admin/projects/{project_id}/remove").status_code == 200
    listed_projects = [item["id"] for item in client.get("/api/admin/projects").json()["projects"]]
    assert project_id not in listed_projects
    assert client.post(f"/api/admin/workspaces/{workspace_id}/remove").status_code == 200
    listed = [item["id"] for item in client.get("/api/admin/workspaces").json()["workspaces"]]
    assert workspace_id not in listed
    page = client.get("/admin/workspaces")
    assert "data-edit-${kind}" in page.text
    assert "data-remove-${kind}" in page.text
    assert "data-disable-${kind}" in page.text
    assert "data-toggle-${kind}" not in page.text
    assert "Delete this workspace?" in page.text
    assert "Disable this project?" in page.text
    assert 'id="create-workspace" disabled' in page.text
    assert 'id="create-project" disabled' in page.text
    assert "M9 3h6l1 2h4v2H4V5h4l1-2z" in page.text
