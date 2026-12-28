"""Bring-your-own-infra integrations: encryption, dummy keys, permissions, overlay."""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from ondemand.admin import bootstrap_admin, hash_password
from ondemand.app import create_app
from ondemand.integrations import overlay_runtime_env
from ondemand.integrations import test_connection as check_connection
from ondemand.providers import read_sources
from ondemand.secrets_store import decrypt_secret
from ondemand.store import Store


def _client(tmp_path, monkeypatch, email="admin@example.com", password="correct-horse"):
    monkeypatch.setenv("FORGE_CREDENTIAL_KEY", "test-credential-key")
    store = Store(tmp_path / "ondemand.sqlite")
    bootstrap_admin(store, email=email, password=password)
    service = SimpleNamespace(store=store, reports_dir=None, runner=None, public_url="http://test")
    client = TestClient(create_app(service, signing_secret="s"))
    client.post("/api/admin/session", json={"email": email, "password": password})
    return client, store


def _developer(client, store):
    now = "2026-12-23T00:00:00+00:00"
    org_id = store.conn.execute("SELECT id FROM organisations WHERE slug = 'default'").fetchone()["id"]
    workspace_id = store.conn.execute(
        "SELECT id FROM workspaces WHERE organisation_id = ?", (org_id,)
    ).fetchone()["id"]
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
    return developer


def test_dummy_integration_key_is_encrypted_and_not_connected(tmp_path, monkeypatch):
    client, store = _client(tmp_path, monkeypatch)
    created = client.post(
        "/api/admin/integrations",
        json={
            "kind": "jira",
            "secret": "dummy-jira-token",
            "base_url": "https://jira.example.com",
            "account": "bot@example.com",
        },
    )
    assert created.status_code == 200
    assert created.json()["status"] == "configured"
    assert "dummy-jira-token" not in created.text
    listing = client.get("/api/admin/integrations")
    assert listing.status_code == 200
    assert "dummy-jira-token" not in listing.text
    jira = next(item for item in listing.json()["integrations"] if item["kind"] == "jira")
    assert jira["status"] == "configured"
    assert jira["fingerprint"]
    assert "secret" not in jira
    row = store.conn.execute("SELECT ciphertext, fingerprint FROM credentials").fetchone()
    assert "dummy-jira-token" not in row["ciphertext"]
    assert decrypt_secret(row["ciphertext"]) == "dummy-jira-token"
    page = client.get("/admin/integrations")
    assert page.status_code == 200
    assert "Bring your own infra" in page.text
    assert "any Slack channel the company bot is invited to" in page.text
    assert "Encrypted key" in page.text
    assert "The API key is encrypted when it is saved" in page.text
    assert "dummy-jira-token" not in page.text
    assert 'class="text-action" data-test="' in page.text
    assert "if (row.id)" in page.text
    assert "row.category === 'engineering'" not in page.text
    assert 'aria-label="Edit Jira"' in page.text or "data-edit=" in page.text
    assert "M9 3h6l1 2h4v2H4V5h4l1-2z" in page.text
    slack = next(item for item in listing.json()["catalog"] if item["kind"] == "slack")
    assert slack["account_label"] == ""
    tested = client.post(f"/api/admin/integrations/{created.json()['id']}/test")
    assert tested.status_code == 200
    assert tested.json()["detail"] == "Dummy credential stayed on this machine."
    assert "dummy-jira-token" not in tested.text
    overview = client.get("/api/admin/overview").json()
    assert overview["connected_integrations"] == 0


def test_example_host_is_never_called(tmp_path, monkeypatch):
    client, _store = _client(tmp_path, monkeypatch)

    def boom(*_args, **_kwargs):
        raise AssertionError("Example hosts must not be called.")

    monkeypatch.setattr("ondemand.integrations.urlopen", boom)
    failed = client.post(
        "/api/admin/integrations",
        json={
            "kind": "jira",
            "secret": "live-looking-token",
            "base_url": "https://jira.example.com",
            "account": "bot@example.com",
        },
    )
    assert failed.status_code == 400
    assert failed.json()["status"] == "failed"
    assert "Example hosts are never called." in (failed.json().get("detail") or "")
    listing = client.get("/api/admin/integrations").json()["integrations"]
    jira = next(item for item in listing if item["kind"] == "jira")
    assert jira["status"] == "failed"
    assert "live-looking-token" not in str(listing)


def test_developer_cannot_configure_integrations(tmp_path, monkeypatch):
    client, store = _client(tmp_path, monkeypatch)
    client.post(
        "/api/admin/integrations",
        json={"kind": "github", "secret": "dummy-github-token"},
    )
    developer = _developer(client, store)
    denied = developer.post(
        "/api/admin/integrations",
        json={"kind": "gitlab", "secret": "dummy-gitlab-token", "base_url": "https://gitlab.example/api/v4"},
    )
    assert denied.status_code == 403
    page = developer.get("/admin/integrations")
    assert page.status_code == 403
    workspace = developer.get("/workspace/integrations")
    assert workspace.status_code == 200
    assert "FORGE Workspace" in workspace.text
    assert 'id="workspace-chat"' in workspace.text
    assert "FORGE chat" in workspace.text
    assert "qualityhub specify" in workspace.text or "Start a flow" in workspace.text
    listing = developer.get("/api/workspace/integrations")
    assert listing.status_code == 200
    body = listing.json()
    assert body["can_configure"] is False
    github = next(item for item in body["integrations"] if item["kind"] == "github")
    assert github["status"] == "configured"
    assert "fingerprint" not in github
    assert "dummy-github-token" not in listing.text
    admin_list = developer.get("/api/admin/integrations")
    assert admin_list.status_code == 403


def test_connected_credentials_overlay_ticket_reads(tmp_path, monkeypatch):
    client, store = _client(tmp_path, monkeypatch)
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "ondemand.sqlite"))
    monkeypatch.setenv("JIRA_API_TOKEN", "dummy-jira-token")
    monkeypatch.setenv("GITHUB_TOKEN", "dummy-github-token")
    saved = client.post(
        "/api/admin/integrations",
        json={
            "kind": "jira",
            "secret": "dummy-jira-token",
            "base_url": "https://jira.example.com",
            "account": "bot@example.com",
        },
    )
    assert saved.json()["status"] == "configured"
    overlay = overlay_runtime_env({"DATABASE_PATH": str(tmp_path / "ondemand.sqlite"), "JIRA_API_TOKEN": "dummy-jira-token"}, store=store)
    assert overlay["JIRA_API_TOKEN"] == "dummy-jira-token"
    org_id = store.conn.execute("SELECT id FROM organisations WHERE slug = 'default'").fetchone()["id"]
    store.conn.execute(
        "UPDATE integrations SET status = 'connected' WHERE organisation_id = ? AND kind = 'jira'",
        (org_id,),
    )
    store.conn.commit()
    overlay = overlay_runtime_env(
        {
            "DATABASE_PATH": str(tmp_path / "ondemand.sqlite"),
            "JIRA_API_TOKEN": "dummy-jira-token",
            "GITHUB_TOKEN": "dummy-github-token",
        },
        store=store,
        organisation_id=org_id,
    )
    assert overlay["JIRA_API_TOKEN"] == "dummy-jira-token"
    assert overlay["JIRA_BASE_URL"] == "https://jira.example.com"
    assert overlay["JIRA_EMAIL"] == "bot@example.com"
    monkeypatch.setenv("FORGE_OVERLAY_INTEGRATIONS", "1")
    found = read_sources("Please read NOR-1042")
    assert found and found.get("ticket")
    disabled = client.post(f"/api/admin/integrations/{saved.json()['id']}/disable")
    assert disabled.status_code == 200
    overlay = overlay_runtime_env(
        {"DATABASE_PATH": str(tmp_path / "ondemand.sqlite"), "JIRA_API_TOKEN": "env-token"},
        store=store,
        organisation_id=org_id,
    )
    assert overlay["JIRA_API_TOKEN"] == "env-token"


def test_engineering_connection_can_be_deleted(tmp_path, monkeypatch):
    client, store = _client(tmp_path, monkeypatch)
    saved = client.post(
        "/api/admin/integrations",
        json={
            "kind": "jira",
            "secret": "dummy-jira-token",
            "base_url": "https://jira.example.com",
            "account": "bot@example.com",
        },
    )
    deleted = client.post(f"/api/admin/integrations/{saved.json()['id']}/delete")
    assert deleted.status_code == 200
    listing = client.get("/api/admin/integrations").json()["integrations"]
    jira = next(item for item in listing if item["kind"] == "jira")
    assert jira["status"] == "not_configured"
    assert jira["id"] is None
    leftover = store.conn.execute("SELECT COUNT(*) AS total FROM integrations WHERE kind = 'jira'").fetchone()
    assert leftover["total"] == 0
    developer = _developer(client, store)
    again = client.post(
        "/api/admin/integrations",
        json={"kind": "github", "secret": "dummy-github-token"},
    )
    denied = developer.post(f"/api/admin/integrations/{again.json()['id']}/delete")
    assert denied.status_code == 403


def test_slack_saves_without_a_channel_and_stays_encrypted(tmp_path, monkeypatch):
    client, store = _client(tmp_path, monkeypatch)
    created = client.post(
        "/api/admin/integrations",
        json={"kind": "slack", "secret": "dummy-slack-token"},
    )
    assert created.status_code == 200
    assert created.json()["status"] == "configured"
    assert "dummy-slack-token" not in created.text
    listing = client.get("/api/admin/integrations").json()
    slack = next(item for item in listing["integrations"] if item["kind"] == "slack")
    assert slack["status"] == "configured"
    assert slack["fingerprint"]
    assert "secret" not in slack
    row = store.conn.execute(
        "SELECT ciphertext FROM credentials WHERE fingerprint = ?",
        (slack["fingerprint"],),
    ).fetchone()
    assert "dummy-slack-token" not in row["ciphertext"]
    assert decrypt_secret(row["ciphertext"]) == "dummy-slack-token"
    disabled = client.post(f"/api/admin/integrations/{slack['id']}/disable")
    assert disabled.status_code == 200
    enabled = client.post(f"/api/admin/integrations/{slack['id']}/enable")
    assert enabled.status_code == 200
    deleted = client.post(f"/api/admin/integrations/{slack['id']}/delete")
    assert deleted.status_code == 200
    leftover = client.get("/api/admin/integrations").json()["integrations"]
    slack = next(item for item in leftover if item["kind"] == "slack")
    assert slack["status"] == "not_configured"
    assert slack["id"] is None


def test_dummy_slack_member_channels_never_call_slack(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("Dummy Slack tokens must not call Slack.")

    monkeypatch.setattr("ondemand.slack_api.urlopen", boom)
    from ondemand.slack_api import SlackClient
    assert SlackClient("dummy-slack-token").member_channels() == []
    assert SlackClient("").member_channels() == []


def test_dummy_connection_helper_never_opens_network(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("Dummy credentials must stay on this machine.")

    monkeypatch.setattr("ondemand.integrations.urlopen", boom)
    result = check_connection("slack", "dummy-slack-token")
    assert result["status"] == "configured"
    assert result["live"] is False
