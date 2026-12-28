"""Milestone 3: encrypted BYOLLM providers, validation, routing, and permissions."""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from ondemand.admin import bootstrap_admin, hash_password
from ondemand.app import create_app
from ondemand.llm_providers import resolve_byollm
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


def test_provider_key_is_encrypted_and_never_returned(tmp_path, monkeypatch):
    client, store = _client(tmp_path, monkeypatch)
    created = client.post(
        "/api/admin/providers",
        json={"kind": "openai", "name": "Customer OpenAI", "api_key": "dummy-openai-key"},
    )
    assert created.status_code == 200
    assert "dummy-openai-key" not in created.text
    listing = client.get("/api/admin/providers")
    assert listing.status_code == 200
    assert "dummy-openai-key" not in listing.text
    assert listing.json()["providers"][0]["models"]
    assert listing.json()["usage"]["providers"][0]["name"] == "Customer OpenAI"
    assert listing.json()["usage"]["providers"][0]["tokens"] == 0
    second = client.post(
        "/api/admin/providers",
        json={"kind": "anthropic", "name": "Customer Anthropic", "api_key": "dummy-anthropic-key"},
    )
    org_id = store.conn.execute("SELECT id FROM organisations WHERE slug = 'default'").fetchone()["id"]
    store.conn.execute(
        """INSERT INTO usage_events (
            organisation_id, provider_id, model_id, agent_key, input_tokens, output_tokens,
            estimated_cost, billing_source, created_at
        ) VALUES (?, ?, 'gpt-4.1-mini', 'development', 80, 20, 0.1, 'byollm', '2026-12-23T00:00:00+00:00')""",
        (org_id, listing.json()["providers"][0]["id"]),
    )
    store.conn.execute(
        """INSERT INTO usage_events (
            organisation_id, provider_id, model_id, agent_key, input_tokens, output_tokens,
            estimated_cost, billing_source, created_at
        ) VALUES (?, ?, 'claude-haiku-4-5-20251001', 'qa', 10, 5, 0.01, 'byollm', '2026-12-23T00:00:00+00:00')""",
        (org_id, second.json()["id"]),
    )
    store.conn.commit()
    usage = client.get("/api/admin/providers").json()["usage"]["providers"]
    by_name = {item["name"]: item for item in usage}
    assert by_name["Customer OpenAI"]["tokens"] == 100
    assert by_name["Customer OpenAI"]["top_module"] == "development"
    assert by_name["Customer Anthropic"]["tokens"] == 15
    assert by_name["Customer Anthropic"]["top_module"] == "qa"
    row = store.conn.execute("SELECT ciphertext, fingerprint FROM credentials").fetchone()
    assert "dummy-openai-key" not in row["ciphertext"]
    assert decrypt_secret(row["ciphertext"]) == "dummy-openai-key"
    page = client.get("/admin/providers")
    assert "dummy-openai-key" not in page.text
    assert 'id="add-llm"' not in page.text
    assert "Add another LLM" not in page.text
    assert "Add LLM" in page.text
    assert "Add provider" in page.text
    assert 'id="save-providers" disabled' in page.text
    assert 'id="page-modal"' in page.text
    assert "confirm('Disable this provider?')" not in page.text
    assert "data-toggle-provider" not in page.text
    assert 'class="text-action" data-validate="' in page.text
    assert 'class="text-action" data-default="' in page.text
    assert "data-edit=" in page.text
    assert "data-delete=" in page.text
    assert "Encrypted key" in page.text
    assert "The API key is encrypted when it is saved" in page.text
    assert "Enable this provider first" in page.text
    assert "Enable this provider?" in page.text
    assert "Disable this provider?" in page.text
    assert "M9 3h6l1 2h4v2H4V5h4l1-2z" in page.text


def test_unassigned_route_uses_the_provided_llm_and_model(tmp_path, monkeypatch):
    client, store = _client(tmp_path, monkeypatch)
    created = client.post(
        "/api/admin/providers",
        json={"kind": "openai", "name": "Customer OpenAI", "api_key": "dummy-openai-key"},
    )
    provider_id = created.json()["id"]
    listed = client.get("/api/admin/providers").json()
    qa = next(route for route in listed["routes"] if route["agent_key"] == "qa")
    assert qa["llm_source"] == "default"
    assert qa["display_name"] == "Jupiter"
    assert qa["effective_provider_id"] == provider_id
    assert qa["effective_provider_name"] == "Customer OpenAI"
    assert qa["effective_model_id"] == "gpt-4.1-mini"
    assert qa["provider_ids"] == [provider_id]
    assert qa["model_ids"] == ["gpt-4.1-mini"]
    org_id = store.conn.execute("SELECT id FROM organisations WHERE slug = 'default'").fetchone()["id"]
    chosen = resolve_byollm(store.conn, org_id, "qa")
    assert chosen["provider_id"] == provider_id
    assert chosen["model"] == "gpt-4.1-mini"


def test_dummy_provider_validates_without_leaving_the_machine(tmp_path, monkeypatch):
    client, _store = _client(tmp_path, monkeypatch)
    created = client.post(
        "/api/admin/providers",
        json={"kind": "anthropic", "name": "Demo Anthropic", "api_key": "dummy-anthropic-key"},
    )
    validated = client.post(f"/api/admin/providers/{created.json()['id']}/validate")
    assert validated.status_code == 200
    assert validated.json()["live"] is False
    assert validated.json()["models"]


def test_byollm_resolve_does_not_use_a_forge_key(tmp_path, monkeypatch):
    client, store = _client(tmp_path, monkeypatch)
    monkeypatch.setenv("QA_LLM_API_KEY", "forge-owned-key")
    missing = client.get("/api/admin/routes/resolve?agent_key=qa")
    assert missing.status_code == 400
    assert "FORGE will not use its own key" in missing.json()["error"]
    created = client.post(
        "/api/admin/providers",
        json={"kind": "openai", "name": "Customer OpenAI", "api_key": "dummy-openai-key"},
    )
    provider_id = created.json()["id"]
    client.post(f"/api/admin/providers/{provider_id}/validate")
    client.post(f"/api/admin/providers/{provider_id}/default")
    client.put("/api/admin/routes/qa", json={"provider_id": provider_id, "model_id": "gpt-4.1-mini"})
    resolved = client.get("/api/admin/routes/resolve?agent_key=qa")
    assert resolved.status_code == 200
    body = resolved.json()
    assert body["billing_source"] == "byollm"
    assert body["model"] == "gpt-4.1-mini"
    assert "api_key" not in body
    assert "credential_id" not in body
    org_id = store.conn.execute("SELECT id FROM organisations WHERE slug = 'default'").fetchone()["id"]
    chosen = resolve_byollm(store.conn, org_id, "qa")
    assert chosen["provider_id"] == provider_id
    second = client.post(
        "/api/admin/providers",
        json={"kind": "anthropic", "name": "Customer Anthropic", "api_key": "dummy-anthropic-key"},
    )
    second_id = second.json()["id"]
    saved = client.put(
        "/api/admin/routes/qa",
        json={
            "provider_ids": [provider_id, second_id],
            "models": [
                {"id": "gpt-4.1-mini", "provider_id": provider_id},
                {"id": "gpt-4.1", "provider_id": provider_id},
            ],
        },
    )
    assert saved.status_code == 200
    assert saved.json()["provider_ids"] == [provider_id, second_id]
    assert saved.json()["model_ids"] == ["gpt-4.1-mini", "gpt-4.1"]
    listed = client.get("/api/admin/providers").json()
    qa = next(route for route in listed["routes"] if route["agent_key"] == "qa")
    assert qa["provider_ids"] == [provider_id, second_id]
    assert qa["model_ids"] == ["gpt-4.1-mini", "gpt-4.1"]
    page = client.get("/admin/providers")
    assert "Each agent uses the default LLM and planet name until you save a different name, provider, or model." in page.text
    assert "Provider id" not in page.text
    assert "data-route-toggle" in page.text
    assert "data-route-provider" in page.text
    assert "data-route-model" in page.text
    assert "data-route-name" in page.text
    assert "Select models" in page.text
    assert "Change a name, provider, or model first" in page.text
    assert "data-save-route=" in page.text
    named = client.put("/api/admin/routes/qa", json={"display_name": "Atlas"})
    assert named.status_code == 200
    listed = client.get("/api/admin/providers").json()
    qa = next(route for route in listed["routes"] if route["agent_key"] == "qa")
    assert qa["display_name"] == "Atlas"
    assert qa["planet_name"] == "Jupiter"
    assert qa["provider_ids"] == [provider_id, second_id]
    assert qa["model_ids"] == ["gpt-4.1-mini", "gpt-4.1"]
    invalid = client.put("/api/admin/routes/qa", json={"display_name": "Bad@Name"})
    assert invalid.status_code == 400
    assert 'id="usage-graph"' in page.text
    client.post(f"/api/admin/providers/{provider_id}/disable")
    listed = client.get("/api/admin/providers").json()
    qa = next(route for route in listed["routes"] if route["agent_key"] == "qa")
    assert qa["provider_ids"] == [second_id]
    disabled = next(item for item in listed["providers"] if item["id"] == provider_id)
    assert disabled["enabled"] is False


def test_provider_can_be_edited_and_deleted(tmp_path, monkeypatch):
    client, store = _client(tmp_path, monkeypatch)
    created = client.post(
        "/api/admin/providers",
        json={"kind": "openai", "name": "Customer OpenAI", "api_key": "dummy-openai-key"},
    )
    provider_id = created.json()["id"]
    updated = client.post(
        f"/api/admin/providers/{provider_id}",
        json={"kind": "openai", "name": "Edited OpenAI", "base_url": "", "api_key": ""},
    )
    assert updated.status_code == 200
    listed = client.get("/api/admin/providers").json()["providers"]
    edited = next(item for item in listed if item["id"] == provider_id)
    assert edited["name"] == "Edited OpenAI"
    assert "dummy-openai-key" not in str(listed)
    row = store.conn.execute("SELECT ciphertext FROM credentials").fetchone()
    assert "dummy-openai-key" not in row["ciphertext"]
    deleted = client.post(f"/api/admin/providers/{provider_id}/delete")
    assert deleted.status_code == 200
    leftover = client.get("/api/admin/providers").json()["providers"]
    assert leftover == []
    developer_client, store = _client(tmp_path, monkeypatch)
    again = developer_client.post(
        "/api/admin/providers",
        json={"kind": "anthropic", "name": "Demo Anthropic", "api_key": "dummy-anthropic-key"},
    )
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
    developer = TestClient(developer_client.app)
    developer.post("/api/admin/session", json={"email": "dev@example.com", "password": "developer-pass"})
    denied = developer.post(f"/api/admin/providers/{again.json()['id']}/delete")
    assert denied.status_code == 403


def test_developer_cannot_manage_providers(tmp_path, monkeypatch):
    client, store = _client(tmp_path, monkeypatch)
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
    denied = developer.post(
        "/api/admin/providers",
        json={"kind": "openai", "name": "Nope", "api_key": "dummy-openai-key"},
    )
    assert denied.status_code == 403
    page = developer.get("/admin/providers")
    assert page.status_code == 403


def test_provider_rows_stay_inside_the_organisation(tmp_path, monkeypatch):
    client, store = _client(tmp_path, monkeypatch)
    client.post(
        "/api/admin/providers",
        json={"kind": "openai", "name": "Ours", "api_key": "dummy-openai-key"},
    )
    now = "2026-12-23T00:00:00+00:00"
    store.conn.execute(
        "INSERT INTO organisations (slug, name, status, retention_days, created_at) VALUES ('other', 'Other', 'active', 365, ?)",
        (now,),
    )
    other_id = store.conn.execute("SELECT id FROM organisations WHERE slug = 'other'").fetchone()["id"]
    store.conn.execute(
        """INSERT INTO ai_providers (
            organisation_id, kind, name, enabled, billing_source, is_default, created_at
        ) VALUES (?, 'openai', 'Secret', 1, 'byollm', 0, ?)""",
        (other_id, now),
    )
    store.conn.commit()
    names = [item["name"] for item in client.get("/api/admin/providers").json()["providers"]]
    assert names == ["Ours"]
