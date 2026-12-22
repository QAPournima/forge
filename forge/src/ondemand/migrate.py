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
]
