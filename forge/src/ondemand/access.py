"""Configurable organisation roles and least-privilege permission defaults."""

from __future__ import annotations

PERMISSIONS = (
    ("access_forge", "Access FORGE", 0),
    ("run_agents", "Run agents", 0),
    ("run_workflows", "Run workflows", 0),
    ("connect_integrations", "Connect integrations", 1),
    ("manage_ai_providers", "Manage AI providers", 1),
    ("view_ai_usage", "View AI usage and costs", 0),
    ("manage_projects", "Create and modify projects", 0),
    ("access_repositories", "Access repositories", 0),
    ("create_pull_requests", "Create pull requests or merge requests", 0),
    ("approve_changes", "Approve changes", 1),
    ("run_tests", "Run tests", 0),
    ("trigger_deployments", "Trigger deployments", 1),
    ("production_operations", "Production-related operations", 1),
    ("manage_users", "Manage users and membership", 1),
    ("manage_permissions", "Manage roles and permissions", 1),
    ("manage_workspaces", "Manage workspaces", 1),
)

OWNER_ROLE = "organisation_admin"
SUPER_ADMIN_ROLE = "super_admin"
ADMIN_ROLE = "admin"
PRIVILEGED_ROLES = frozenset({OWNER_ROLE, SUPER_ADMIN_ROLE})
AI_ROLES = PRIVILEGED_ROLES
ADMINISTRATION_ROLES = PRIVILEGED_ROLES
PRODUCTION_ROLES = frozenset({OWNER_ROLE, SUPER_ADMIN_ROLE, ADMIN_ROLE})
AI_PERMISSIONS = frozenset({
    "connect_integrations", "manage_ai_providers", "view_ai_usage",
})
ADMINISTRATION_PERMISSIONS = frozenset({
    "manage_users", "manage_permissions", "manage_workspaces",
})
PRODUCTION_PERMISSIONS = frozenset({
    "trigger_deployments", "production_operations",
})
DASHBOARD_ROLES = frozenset({OWNER_ROLE, SUPER_ADMIN_ROLE, ADMIN_ROLE, "developer"})
USER_MANAGER_ROLES = DASHBOARD_ROLES
ASSIGNABLE_ROLES = {
    OWNER_ROLE: ("organisation_admin", "super_admin", "admin", "developer", "viewer"),
    SUPER_ADMIN_ROLE: ("super_admin", "admin", "developer", "viewer"),
    ADMIN_ROLE: ("admin", "developer", "viewer"),
    "developer": ("developer", "viewer"),
}
EDITABLE_ROLES = {
    OWNER_ROLE: ("organisation_admin", "super_admin", "admin", "developer", "viewer"),
    SUPER_ADMIN_ROLE: ("admin", "developer", "viewer"),
}
LEGACY_ROLES = {
    "engineering_lead": ADMIN_ROLE,
    "qa_engineer": "developer",
}

ROLES = (
    ("organisation_admin", "Owner"),
    ("super_admin", "Super Admin"),
    ("admin", "Admin"),
    ("developer", "Developer"),
    ("viewer", "Viewer"),
)

ROLE_DEFAULTS = {
    "organisation_admin": (
        "access_forge", "run_agents", "run_workflows", "connect_integrations",
        "manage_ai_providers", "view_ai_usage", "manage_projects", "access_repositories",
        "create_pull_requests", "approve_changes", "run_tests", "trigger_deployments",
        "production_operations", "manage_users", "manage_permissions", "manage_workspaces",
    ),
    "super_admin": tuple(key for key, _label, _sensitive in PERMISSIONS),
    "admin": (
        "access_forge", "run_agents", "run_workflows", "manage_projects",
        "access_repositories", "create_pull_requests", "approve_changes", "run_tests",
        "trigger_deployments", "production_operations",
    ),
    "developer": (
        "access_forge", "run_agents", "run_workflows", "access_repositories",
        "create_pull_requests", "run_tests",
    ),
    "viewer": ("access_forge",),
}


def seed_access(conn) -> None:
    for key, label, sensitive in PERMISSIONS:
        conn.execute(
            """INSERT INTO permissions (permission_key, label, sensitive)
               VALUES (?, ?, ?)
               ON CONFLICT(permission_key) DO UPDATE SET label = excluded.label, sensitive = excluded.sensitive""",
            (key, label, sensitive),
        )
    organisations = conn.execute("SELECT id FROM organisations").fetchall()
    for org in organisations:
        seed_organisation_roles(conn, org[0])


def migrate_legacy_roles(conn, organisation_id: int) -> None:
    for old_key, new_key in LEGACY_ROLES.items():
        conn.execute(
            "UPDATE memberships SET role_key = ? WHERE organisation_id = ? AND role_key = ?",
            (new_key, organisation_id, old_key),
        )
        conn.execute(
            "UPDATE invitations SET role_key = ? WHERE organisation_id = ? AND role_key = ?",
            (new_key, organisation_id, old_key),
        )
        retired = conn.execute(
            "SELECT id FROM roles WHERE organisation_id = ? AND role_key = ?",
            (organisation_id, old_key),
        ).fetchone()
        if retired:
            conn.execute("DELETE FROM role_permissions WHERE role_id = ?", (retired[0],))
            conn.execute("DELETE FROM roles WHERE id = ?", (retired[0],))


def seed_organisation_roles(conn, organisation_id: int) -> None:
    migrate_legacy_roles(conn, organisation_id)
    for role_key, name in ROLES:
        conn.execute(
            """INSERT INTO roles (organisation_id, role_key, name)
               VALUES (?, ?, ?)
               ON CONFLICT(organisation_id, role_key) DO UPDATE SET name = excluded.name""",
            (organisation_id, role_key, name),
        )
        role = conn.execute(
            "SELECT id FROM roles WHERE organisation_id = ? AND role_key = ?",
            (organisation_id, role_key),
        ).fetchone()
        existing = conn.execute(
            "SELECT 1 FROM role_permissions WHERE role_id = ? LIMIT 1", (role[0],)
        ).fetchone()
        if not existing:
            for permission_key in ROLE_DEFAULTS[role_key]:
                conn.execute(
                    "INSERT OR IGNORE INTO role_permissions (role_id, permission_key) VALUES (?, ?)",
                    (role[0], permission_key),
                )
        if role_key in PRODUCTION_ROLES:
            for permission_key in PRODUCTION_PERMISSIONS:
                conn.execute(
                    "INSERT OR IGNORE INTO role_permissions (role_id, permission_key) VALUES (?, ?)",
                    (role[0], permission_key),
                )
        else:
            for permission_key in PRODUCTION_PERMISSIONS:
                conn.execute(
                    "DELETE FROM role_permissions WHERE role_id = ? AND permission_key = ?",
                    (role[0], permission_key),
                )
        if role_key not in AI_ROLES:
            for permission_key in AI_PERMISSIONS:
                conn.execute(
                    "DELETE FROM role_permissions WHERE role_id = ? AND permission_key = ?",
                    (role[0], permission_key),
                )
        if role_key not in ADMINISTRATION_ROLES:
            for permission_key in ADMINISTRATION_PERMISSIONS:
                conn.execute(
                    "DELETE FROM role_permissions WHERE role_id = ? AND permission_key = ?",
                    (role[0], permission_key),
                )


def can_access_ai(role_key: str) -> bool:
    return role_key in AI_ROLES


def can_administer(role_key: str) -> bool:
    return role_key in ADMINISTRATION_ROLES


def can_access_dashboard(role_key: str) -> bool:
    return role_key in DASHBOARD_ROLES


def can_add_users(role_key: str) -> bool:
    return role_key in USER_MANAGER_ROLES


def assignable_roles(role_key: str) -> tuple[str, ...]:
    return ASSIGNABLE_ROLES.get(role_key, ())


def editable_roles(role_key: str) -> tuple[str, ...]:
    return EDITABLE_ROLES.get(role_key, ())


def can_edit_role(actor_role: str, target_role: str) -> bool:
    return target_role in editable_roles(actor_role)


def can_assign_role(actor_role: str, target_role: str, current_role: str | None = None) -> bool:
    if target_role not in assignable_roles(actor_role):
        return False
    if current_role is None:
        return True
    if actor_role == "developer":
        return False
    if actor_role == SUPER_ADMIN_ROLE and current_role == OWNER_ROLE:
        return False
    if actor_role == ADMIN_ROLE and current_role not in ASSIGNABLE_ROLES[ADMIN_ROLE]:
        return False
    return True


def restricted_permissions_for(role_key: str) -> frozenset[str]:
    blocked = set()
    if role_key not in AI_ROLES:
        blocked.update(AI_PERMISSIONS)
    if role_key not in ADMINISTRATION_ROLES:
        blocked.update(ADMINISTRATION_PERMISSIONS)
    if role_key not in PRODUCTION_ROLES:
        blocked.update(PRODUCTION_PERMISSIONS)
    return frozenset(blocked)


def has_permission(conn, organisation_id: int, role_key: str, permission_key: str) -> bool:
    if permission_key in restricted_permissions_for(role_key):
        return False
    row = conn.execute(
        """SELECT 1
           FROM roles r
           JOIN role_permissions rp ON rp.role_id = r.id
           WHERE r.organisation_id = ? AND r.role_key = ? AND rp.permission_key = ?""",
        (organisation_id, role_key, permission_key),
    ).fetchone()
    return row is not None


def permission_keys(conn, organisation_id: int, role_key: str) -> list[str]:
    rows = conn.execute(
        """SELECT rp.permission_key
           FROM roles r
           JOIN role_permissions rp ON rp.role_id = r.id
           WHERE r.organisation_id = ? AND r.role_key = ?
           ORDER BY rp.permission_key""",
        (organisation_id, role_key),
    ).fetchall()
    blocked = restricted_permissions_for(role_key)
    return [row[0] for row in rows if row[0] not in blocked]
