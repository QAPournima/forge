"""Schema migrations for the admin control centre. Existing workflow tables stay."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

DEFAULT_ORG_SLUG = "default"
DEFAULT_WORKSPACE_SLUG = "default"

# Communication, engineering, AI providers, and MCP stay separate categories.
# Later integrations register here and share organisation permissions.
INTEGRATION_CATEGORIES = ("communication", "engineering", "ai_provider", "mcp")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def apply_migrations(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        )"""
    )
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    for version, sql in MIGRATIONS:
        if version in applied:
            continue
        conn.executescript(sql)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
            (version, _now()),
        )
    _ensure_default_tenant(conn)
    from ondemand.access import seed_access
    seed_access(conn)
    conn.commit()


def _ensure_default_tenant(conn: sqlite3.Connection) -> None:
    now = _now()
    org = conn.execute("SELECT id FROM organisations WHERE slug = ?", (DEFAULT_ORG_SLUG,)).fetchone()
    if org is None:
        conn.execute(
            """INSERT INTO organisations (slug, name, status, retention_days, created_at)
               VALUES (?, ?, 'active', 365, ?)""",
            (DEFAULT_ORG_SLUG, "Default organisation", now),
        )
        org = conn.execute("SELECT id FROM organisations WHERE slug = ?", (DEFAULT_ORG_SLUG,)).fetchone()
    org_id = org[0]
    workspace = conn.execute(
        "SELECT id FROM workspaces WHERE organisation_id = ? AND slug = ?",
        (org_id, DEFAULT_WORKSPACE_SLUG),
    ).fetchone()
    if workspace is None:
        conn.execute(
            """INSERT INTO workspaces (organisation_id, slug, name, status, created_at)
               VALUES (?, ?, ?, 'active', ?)""",
            (org_id, DEFAULT_WORKSPACE_SLUG, "Default workspace", now),
        )
    for table in (
        "requests", "forms", "plans", "validate_forms", "specifications",
        "developments", "support_cases", "bugs", "jobs",
    ):
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if "organisation_id" not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN organisation_id INTEGER")
        if "workspace_id" not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN workspace_id INTEGER")
        conn.execute(
            f"""UPDATE {table}
                SET organisation_id = COALESCE(organisation_id, ?),
                    workspace_id = COALESCE(workspace_id, (
                        SELECT id FROM workspaces WHERE organisation_id = ? AND slug = ?
                    ))
                WHERE organisation_id IS NULL OR workspace_id IS NULL""",
            (org_id, org_id, DEFAULT_WORKSPACE_SLUG),
        )
        workspace = conn.execute(
            "SELECT id FROM workspaces WHERE organisation_id = ? AND slug = ?",
            (org_id, DEFAULT_WORKSPACE_SLUG),
        ).fetchone()
        if workspace is not None:
            conn.execute(f"DROP TRIGGER IF EXISTS {table}_default_tenant")
            conn.execute(
                f"""CREATE TRIGGER {table}_default_tenant
                    AFTER INSERT ON {table}
                    WHEN NEW.organisation_id IS NULL OR NEW.workspace_id IS NULL
                    BEGIN
                      UPDATE {table}
                      SET organisation_id = COALESCE(NEW.organisation_id, {int(org_id)}),
                          workspace_id = COALESCE(NEW.workspace_id, {int(workspace[0])})
                      WHERE rowid = NEW.rowid;
                    END"""
            )


MIGRATIONS: list[tuple[int, str]] = [
    (
        1,
        """
        CREATE TABLE IF NOT EXISTS organisations (
            id INTEGER PRIMARY KEY,
            slug TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            status TEXT NOT NULL,
            retention_days INTEGER NOT NULL DEFAULT 365,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS workspaces (
            id INTEGER PRIMARY KEY,
            organisation_id INTEGER NOT NULL,
            slug TEXT NOT NULL,
            name TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (organisation_id, slug)
        );
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS memberships (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            organisation_id INTEGER NOT NULL,
            workspace_id INTEGER,
            role_key TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (user_id, organisation_id, workspace_id)
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            organisation_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY,
            organisation_id INTEGER,
            actor_user_id INTEGER,
            action TEXT NOT NULL,
            target TEXT,
            detail TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS integrations (
            id INTEGER PRIMARY KEY,
            organisation_id INTEGER NOT NULL,
            workspace_id INTEGER,
            category TEXT NOT NULL,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            status TEXT NOT NULL,
            auth_method TEXT,
            last_success_at TEXT,
            last_error TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY,
            organisation_id INTEGER NOT NULL,
            workspace_id INTEGER NOT NULL,
            slug TEXT NOT NULL,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (workspace_id, slug)
        );
        """,
    ),
    (
        2,
        """
        CREATE TABLE IF NOT EXISTS permissions (
            permission_key TEXT PRIMARY KEY,
            label TEXT NOT NULL,
            sensitive INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS roles (
            id INTEGER PRIMARY KEY,
            organisation_id INTEGER NOT NULL,
            role_key TEXT NOT NULL,
            name TEXT NOT NULL,
            UNIQUE (organisation_id, role_key)
        );
        CREATE TABLE IF NOT EXISTS role_permissions (
            role_id INTEGER NOT NULL,
            permission_key TEXT NOT NULL,
            PRIMARY KEY (role_id, permission_key)
        );
        CREATE TABLE IF NOT EXISTS invitations (
            id INTEGER PRIMARY KEY,
            organisation_id INTEGER NOT NULL,
            workspace_id INTEGER,
            email TEXT NOT NULL,
            role_key TEXT NOT NULL,
            token_hash TEXT UNIQUE NOT NULL,
            status TEXT NOT NULL,
            invited_by INTEGER,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS teams (
            id INTEGER PRIMARY KEY,
            organisation_id INTEGER NOT NULL,
            workspace_id INTEGER,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS team_members (
            team_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            PRIMARY KEY (team_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS project_access (
            project_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            access_key TEXT NOT NULL,
            PRIMARY KEY (project_id, user_id)
        );
        """,
    ),
    (
        3,
        """
        CREATE TABLE IF NOT EXISTS credentials (
            id INTEGER PRIMARY KEY,
            organisation_id INTEGER NOT NULL,
            ciphertext TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_providers (
            id INTEGER PRIMARY KEY,
            organisation_id INTEGER NOT NULL,
            user_id INTEGER,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            base_url TEXT,
            credential_id INTEGER,
            enabled INTEGER NOT NULL DEFAULT 1,
            billing_source TEXT NOT NULL DEFAULT 'byollm',
            default_model TEXT,
            is_default INTEGER NOT NULL DEFAULT 0,
            fallback_provider_id INTEGER,
            last_validated_at TEXT,
            last_error TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_models (
            id INTEGER PRIMARY KEY,
            provider_id INTEGER NOT NULL,
            model_id TEXT NOT NULL,
            label TEXT,
            UNIQUE (provider_id, model_id)
        );
        CREATE TABLE IF NOT EXISTS model_routes (
            id INTEGER PRIMARY KEY,
            organisation_id INTEGER NOT NULL,
            agent_key TEXT NOT NULL,
            provider_id INTEGER,
            model_id TEXT,
            fallback_provider_id INTEGER,
            UNIQUE (organisation_id, agent_key)
        );
        CREATE TABLE IF NOT EXISTS usage_events (
            id INTEGER PRIMARY KEY,
            organisation_id INTEGER NOT NULL,
            user_id INTEGER,
            provider_id INTEGER,
            model_id TEXT,
            input_tokens INTEGER,
            output_tokens INTEGER,
            estimated_cost REAL,
            billing_source TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        4,
        """
        ALTER TABLE invitations ADD COLUMN team_id INTEGER;
        """,
    ),
    (
        5,
        """
        ALTER TABLE teams ADD COLUMN status TEXT NOT NULL DEFAULT 'active';
        """,
    ),
    (
        6,
        """
        CREATE TABLE IF NOT EXISTS invitation_teams (
            invitation_id INTEGER NOT NULL,
            team_id INTEGER NOT NULL,
            PRIMARY KEY (invitation_id, team_id)
        );
        INSERT OR IGNORE INTO invitation_teams (invitation_id, team_id)
        SELECT id, team_id FROM invitations WHERE team_id IS NOT NULL;
        """,
    ),
    (
        7,
        """
        CREATE TABLE IF NOT EXISTS model_route_providers (
            organisation_id INTEGER NOT NULL,
            agent_key TEXT NOT NULL,
            provider_id INTEGER NOT NULL,
            position INTEGER NOT NULL,
            PRIMARY KEY (organisation_id, agent_key, provider_id)
        );
        INSERT OR IGNORE INTO model_route_providers (organisation_id, agent_key, provider_id, position)
        SELECT organisation_id, agent_key, provider_id, 0
        FROM model_routes WHERE provider_id IS NOT NULL;
        INSERT OR IGNORE INTO model_route_providers (organisation_id, agent_key, provider_id, position)
        SELECT organisation_id, agent_key, fallback_provider_id, 1
        FROM model_routes WHERE fallback_provider_id IS NOT NULL;
        """,
    ),
    (
        8,
        """
        CREATE TABLE IF NOT EXISTS model_route_models (
            organisation_id INTEGER NOT NULL,
            agent_key TEXT NOT NULL,
            model_id TEXT NOT NULL,
            provider_id INTEGER,
            position INTEGER NOT NULL,
            PRIMARY KEY (organisation_id, agent_key, model_id)
        );
        INSERT OR IGNORE INTO model_route_models (organisation_id, agent_key, model_id, provider_id, position)
        SELECT organisation_id, agent_key, model_id, provider_id, 0
        FROM model_routes WHERE model_id IS NOT NULL AND model_id != '';
        """,
    ),
    (
        9,
        """
        ALTER TABLE usage_events ADD COLUMN agent_key TEXT;
        """,
    ),
    (
        10,
        """
        ALTER TABLE projects ADD COLUMN status TEXT NOT NULL DEFAULT 'active';
        """,
    ),
    (
        11,
        """
        ALTER TABLE users ADD COLUMN name TEXT;
        """,
    ),
    (
        12,
        """
        ALTER TABLE requests ADD COLUMN project_id INTEGER;
        ALTER TABLE jobs ADD COLUMN project_id INTEGER;
        ALTER TABLE specifications ADD COLUMN project_id INTEGER;
        ALTER TABLE developments ADD COLUMN project_id INTEGER;
        ALTER TABLE support_cases ADD COLUMN project_id INTEGER;
        ALTER TABLE bugs ADD COLUMN project_id INTEGER;
        ALTER TABLE plans ADD COLUMN project_id INTEGER;
        """,
    ),
    (
        13,
        """
        CREATE TABLE IF NOT EXISTS agent_names (
            organisation_id INTEGER NOT NULL,
            agent_key TEXT NOT NULL,
            display_name TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (organisation_id, agent_key)
        );
        """,
    ),
    (
        14,
        """
        ALTER TABLE specifications ADD COLUMN jira_id TEXT;
        """,
    ),
    (
        15,
        """
        ALTER TABLE specifications ADD COLUMN finished_at TEXT;
        ALTER TABLE specifications ADD COLUMN approver TEXT;
        ALTER TABLE specifications ADD COLUMN approved_at TEXT;
        CREATE TABLE IF NOT EXISTS specification_revisions (
            id INTEGER PRIMARY KEY,
            specification_id INTEGER NOT NULL,
            version INTEGER NOT NULL,
            status TEXT,
            requested_by TEXT,
            change_note TEXT,
            approved_by TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(specification_id, version)
        );
        """,
    ),
    (
        16,
        """
        ALTER TABLE bugs ADD COLUMN reviewed_by TEXT;
        ALTER TABLE bugs ADD COLUMN reviewed_at TEXT;
        ALTER TABLE bugs ADD COLUMN review_decision TEXT;
        """,
    ),
    (
        17,
        """
        CREATE TABLE IF NOT EXISTS ide_messages (
            id INTEGER PRIMARY KEY,
            channel TEXT NOT NULL,
            ts TEXT NOT NULL,
            thread_ts TEXT,
            user_id TEXT,
            text TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        18,
        """
        ALTER TABLE integrations ADD COLUMN credential_id INTEGER;
        ALTER TABLE integrations ADD COLUMN base_url TEXT;
        ALTER TABLE integrations ADD COLUMN account TEXT;
        ALTER TABLE integrations ADD COLUMN extra TEXT;
        ALTER TABLE integrations ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1;
        ALTER TABLE integrations ADD COLUMN updated_at TEXT;
        CREATE UNIQUE INDEX IF NOT EXISTS integrations_org_kind
            ON integrations (organisation_id, kind);
        """,
    ),
    (
        19,
        """
        CREATE TABLE IF NOT EXISTS stage_tasks (
            id INTEGER PRIMARY KEY,
            request_kind TEXT NOT NULL,
            request_id INTEGER NOT NULL,
            public_id TEXT NOT NULL,
            stage TEXT NOT NULL,
            status TEXT NOT NULL,
            priority INTEGER NOT NULL DEFAULT 0,
            auto_mode TEXT,
            error TEXT,
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT,
            organisation_id INTEGER,
            workspace_id INTEGER
        );
        CREATE INDEX IF NOT EXISTS stage_tasks_queue
            ON stage_tasks (stage, status, priority, id);
        CREATE INDEX IF NOT EXISTS stage_tasks_request
            ON stage_tasks (request_kind, request_id, stage);
        """,
    ),
    (
        20,
        """
        ALTER TABLE stage_tasks ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0;
        """,
    ),
]
