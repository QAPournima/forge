"""Milestone 1: migrations, admin session, overview counts, tenant isolation."""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from ondemand.admin import bootstrap_admin
from ondemand.app import create_app
from ondemand.store import Store


def _client(tmp_path, email="admin@example.com", password="correct-horse"):
    store = Store(tmp_path / "ondemand.sqlite")
    bootstrap_admin(store, email=email, password=password)
    service = SimpleNamespace(store=store, reports_dir=None, runner=None, public_url="http://test")
    return TestClient(create_app(service, signing_secret="s")), store


def test_migration_creates_default_organisation_and_workspace(tmp_path):
    store = Store(tmp_path / "ondemand.sqlite")
    org = store.conn.execute("SELECT slug, name FROM organisations").fetchone()
    workspace = store.conn.execute("SELECT slug, name FROM workspaces").fetchone()
    versions = [row["version"] for row in store.conn.execute("SELECT version FROM schema_migrations")]
    assert org["slug"] == "default"
    assert workspace["slug"] == "default"
    assert versions == [1]
    columns = {row["name"] for row in store.conn.execute("PRAGMA table_info(requests)")}
    assert "organisation_id" in columns


def test_admin_overview_requires_sign_in(tmp_path):
    client, _store = _client(tmp_path)
    denied = client.get("/api/admin/overview")
    assert denied.status_code == 401
    page = client.get("/admin")
    assert page.status_code == 200
    assert "Sign in" in page.text


def test_sign_in_overview_counts_real_requests_and_hides_password(tmp_path):
    client, store = _client(tmp_path)
    store.conn.execute(
        """INSERT INTO requests (
            id, public_id, requester, status, team, application, platforms, areas,
            environment, test_type, slack_channel, form_message_ts, created_at, organisation_id
        ) VALUES (1001, 'QH-1001', 'U1', 'passed', 'shop', 'web', '[]', '[]',
                  'staging', 'full', 'C1', '1.1', '2026-12-01T00:00:00+00:00',
                  (SELECT id FROM organisations WHERE slug = 'default'))"""
    )
    store.conn.commit()
    bad = client.post("/api/admin/session", json={"email": "admin@example.com", "password": "wrong"})
    assert bad.status_code == 401
    assert "password" not in bad.text.lower() or "not valid" in bad.json()["error"].lower()
    signed = client.post(
        "/api/admin/session",
        json={"email": "admin@example.com", "password": "correct-horse"},
    )
    assert signed.status_code == 200
    assert "correct-horse" not in signed.text
    overview = client.get("/api/admin/overview")
    assert overview.status_code == 200
    body = overview.json()
    assert body["organisations"] == 1
    assert body["users"] == 1
    assert body["active_users"] == 1
    assert body["requests"] == 1
    assert body["successful_executions"] >= 1
    assert body["connected_integrations"] == 0
    assert body["active_ai_providers"] == 0
    assert body["token_usage"] is None
    assert body["estimated_cost"] is None
    assert "not recorded" in body["token_usage_note"].lower()
    page = client.get("/admin")
    assert "Overview" in page.text
    assert "correct-horse" not in page.text
    stored = store.conn.execute("SELECT password_hash FROM users").fetchone()["password_hash"]
    assert "correct-horse" not in stored


def test_overview_does_not_leak_another_organisation(tmp_path):
    client, store = _client(tmp_path)
    now = "2026-12-02T00:00:00+00:00"
    store.conn.execute(
        "INSERT INTO organisations (slug, name, status, retention_days, created_at) VALUES ('other', 'Other', 'active', 365, ?)",
        (now,),
    )
    other_id = store.conn.execute("SELECT id FROM organisations WHERE slug = 'other'").fetchone()["id"]
    store.conn.execute(
        """INSERT INTO requests (
            id, public_id, requester, status, team, application, platforms, areas,
            environment, test_type, slack_channel, form_message_ts, created_at, organisation_id
        ) VALUES (1002, 'QH-1002', 'U2', 'failed', 'shop', 'web', '[]', '[]',
                  'staging', 'full', 'C2', '2.2', ?, ?)""",
        (now, other_id),
    )
    store.conn.commit()
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    own = client.get("/api/admin/overview").json()
    assert own["requests"] == 0
    assert all(row["public_id"] != "QH-1002" for row in own["workflow_activity"])
    # Super admin can open the other organisation, and then sees only that tenant's rows.
    other = client.get(f"/api/admin/overview?organisation_id={other_id}").json()
    assert other["requests"] == 1
    assert other["workflow_activity"][0]["public_id"] == "QH-1002"


def test_health_and_unsigned_slack_command_are_unchanged(tmp_path):
    client, _store = _client(tmp_path)
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["ok"] is True
    slack = client.post("/slack/commands", content=b"command=qualityhub")
    assert slack.status_code == 401
