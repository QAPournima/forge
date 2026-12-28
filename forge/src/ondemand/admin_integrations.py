"""Admin and workspace pages for bring-your-own-infra integrations."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from ondemand.access import can_access_ai, can_access_dashboard, has_permission
from ondemand.admin import _audit, _require_user, _session_user
from ondemand.integrations import (
    IntegrationError,
    catalog_item,
    list_integrations,
    public_catalog,
    test_connection,
)
from ondemand.secrets_store import CredentialError, decrypt_secret, encrypt_secret, fingerprint


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _need(store, user, permission: str):
    with store._lock:
        allowed = has_permission(store.conn, user["organisation_id"], user["role_key"], permission)
    if not allowed:
        return JSONResponse({"error": "You do not have permission to do that."}, status_code=403)
    return None


def mount_integrations(app: FastAPI, store) -> None:
    @app.get("/admin/integrations", response_class=HTMLResponse)
    def admin_integrations_page(request: Request):
        from ondemand.admin import _admin_nav, _login_page, _shell

        user = _session_user(store, request)
        if user is None:
            return HTMLResponse(_login_page(True))
        if not can_access_ai(user["role_key"]):
            return HTMLResponse("AI and integrations are only available to Owner and Super Admin.", status_code=403)
        return HTMLResponse(_shell(
            "Integrations", _admin_body(), _admin_script(),
            nav=_admin_nav("Integrations", user["role_key"]),
        ))

    @app.get("/workspace/integrations", response_class=HTMLResponse)
    def workspace_integrations_page(request: Request):
        from ondemand.admin import _login_page, _shell
        from ondemand.workspace import (
            _workspace_chat_panel,
            _workspace_chat_script,
            _workspace_login_page,
            _workspace_nav,
        )

        user = _session_user(store, request)
        if user is None:
            return HTMLResponse(_workspace_login_page())
        if not can_access_dashboard(user["role_key"]):
            return HTMLResponse("This role cannot open the workspace.", status_code=403)
        return HTMLResponse(_shell(
            "Integrations", _workspace_body(), _workspace_script() + _workspace_chat_script(),
            nav=_workspace_nav("Integrations"),
            aside=_workspace_chat_panel(),
        ))

    @app.get("/api/admin/integrations")
    def admin_list(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "connect_integrations")
        if denied:
            return denied
        with store._lock:
            rows = list_integrations(store, user["organisation_id"], include_admin=True)
        return {"catalog": public_catalog(), "integrations": rows}

    @app.get("/api/workspace/integrations")
    def workspace_list(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        if not can_access_dashboard(user["role_key"]):
            return JSONResponse({"error": "This role cannot open the workspace."}, status_code=403)
        with store._lock:
            rows = list_integrations(store, user["organisation_id"], include_admin=False)
        return {
            "integrations": rows,
            "can_configure": can_access_ai(user["role_key"]),
            "admin_href": "/admin/integrations",
        }

    @app.post("/api/admin/integrations")
    async def save_integration(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "connect_integrations")
        if denied:
            return denied
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Send the integration as JSON."}, status_code=400)
        kind = str(body.get("kind") or "").strip()
        try:
            spec = catalog_item(kind)
        except IntegrationError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        secret = str(body.get("secret") or "").strip()
        base_url = str(body.get("base_url") or "").strip()
        account = str(body.get("account") or "").strip()
        extra = str(body.get("extra") or "").strip()
        name = str(body.get("name") or spec["name"]).strip() or spec["name"]
        with store._lock:
            existing = store.conn.execute(
                "SELECT * FROM integrations WHERE organisation_id = ? AND kind = ?",
                (user["organisation_id"], kind),
            ).fetchone()
        if not secret and existing and existing["credential_id"]:
            with store._lock:
                cred = store.conn.execute(
                    "SELECT ciphertext FROM credentials WHERE id = ? AND organisation_id = ?",
                    (existing["credential_id"], user["organisation_id"]),
                ).fetchone()
            if cred is None:
                return JSONResponse({"error": "A credential is required."}, status_code=400)
            try:
                secret = decrypt_secret(cred["ciphertext"])
            except CredentialError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
        if kind != "mcp" and not secret:
            return JSONResponse({"error": "A credential is required."}, status_code=400)
        try:
            result = test_connection(kind, secret, base_url, account, extra)
        except IntegrationError as exc:
            result = {"ok": False, "live": True, "status": "failed", "detail": str(exc)}
        credential_id = existing["credential_id"] if existing else None
        if body.get("secret"):
            try:
                ciphertext = encrypt_secret(secret)
            except CredentialError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            with store._lock:
                store.conn.execute(
                    """INSERT INTO credentials (organisation_id, ciphertext, fingerprint, created_at)
                       VALUES (?, ?, ?, ?)""",
                    (user["organisation_id"], ciphertext, fingerprint(secret), _now()),
                )
                credential_id = store.conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
        status = result["status"] if result.get("ok") else "failed"
        last_error = "" if result.get("ok") else result.get("detail") or "The connection test failed."
        last_success = _now() if result.get("ok") and result.get("live") else None
        with store._lock:
            if existing:
                store.conn.execute(
                    """UPDATE integrations
                       SET name = ?, category = ?, status = ?, auth_method = 'api_key',
                           credential_id = ?, base_url = ?, account = ?, extra = ?,
                           enabled = 1, last_error = ?, last_success_at = COALESCE(?, last_success_at),
                           updated_at = ?
                       WHERE id = ?""",
                    (
                        name, spec["category"], status, credential_id, base_url, account, extra,
                        last_error, last_success, _now(), existing["id"],
                    ),
                )
                integration_id = existing["id"]
            else:
                store.conn.execute(
                    """INSERT INTO integrations (
                        organisation_id, category, kind, name, status, auth_method, credential_id,
                        base_url, account, extra, enabled, last_success_at, last_error, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'api_key', ?, ?, ?, ?, 1, ?, ?, ?, ?)""",
                    (
                        user["organisation_id"], spec["category"], kind, name, status, credential_id,
                        base_url, account, extra, last_success, last_error, _now(), _now(),
                    ),
                )
                integration_id = store.conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
            _audit(store, user["organisation_id"], user["user_id"], "integration_saved", kind, status)
            store.conn.commit()
        payload = {
            "ok": bool(result.get("ok")),
            "id": integration_id,
            "status": status,
            "detail": result.get("detail") or last_error,
            "fingerprint": fingerprint(secret) if secret else None,
        }
        if not result.get("ok"):
            return JSONResponse(payload, status_code=400)
        return payload

    @app.post("/api/admin/integrations/{integration_id}/test")
    def test_saved(integration_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "connect_integrations")
        if denied:
            return denied
        with store._lock:
            row = store.conn.execute(
                """SELECT i.*, c.ciphertext FROM integrations i
                   LEFT JOIN credentials c ON c.id = i.credential_id
                   WHERE i.id = ? AND i.organisation_id = ?""",
                (integration_id, user["organisation_id"]),
            ).fetchone()
        if row is None:
            return JSONResponse({"error": "No such integration."}, status_code=404)
        secret = ""
        if row["ciphertext"]:
            try:
                secret = decrypt_secret(row["ciphertext"])
            except CredentialError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
        try:
            result = test_connection(row["kind"], secret, row["base_url"] or "", row["account"] or "", row["extra"] or "")
        except IntegrationError as exc:
            result = {"ok": False, "live": True, "status": "failed", "detail": str(exc)}
        status = result["status"] if result.get("ok") else "failed"
        with store._lock:
            store.conn.execute(
                """UPDATE integrations
                   SET status = ?, last_error = ?, last_success_at = CASE WHEN ? THEN ? ELSE last_success_at END,
                       updated_at = ?
                   WHERE id = ?""",
                (
                    status,
                    "" if result.get("ok") else result.get("detail") or "The connection test failed.",
                    1 if result.get("ok") and result.get("live") else 0,
                    _now(),
                    _now(),
                    integration_id,
                ),
            )
            _audit(store, user["organisation_id"], user["user_id"], "integration_tested", row["kind"], status)
            store.conn.commit()
        payload = {"ok": bool(result.get("ok")), "status": status, "detail": result.get("detail")}
        if not result.get("ok"):
            return JSONResponse(payload, status_code=400)
        return payload

    @app.post("/api/admin/integrations/{integration_id}/disable")
    def disable_integration(integration_id: int, request: Request):
        return _set_enabled(store, request, integration_id, False)

    @app.post("/api/admin/integrations/{integration_id}/enable")
    def enable_integration(integration_id: int, request: Request):
        return _set_enabled(store, request, integration_id, True)

    @app.post("/api/admin/integrations/{integration_id}/delete")
    def delete_integration(integration_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "connect_integrations")
        if denied:
            return denied
        with store._lock:
            row = store.conn.execute(
                "SELECT id, kind FROM integrations WHERE id = ? AND organisation_id = ?",
                (integration_id, user["organisation_id"]),
            ).fetchone()
            if row is None:
                return JSONResponse({"error": "No such integration."}, status_code=404)
            store.conn.execute(
                "DELETE FROM integrations WHERE id = ? AND organisation_id = ?",
                (integration_id, user["organisation_id"]),
            )
            _audit(store, user["organisation_id"], user["user_id"], "integration_deleted", row["kind"])
            store.conn.commit()
        return {"ok": True}


def _set_enabled(store, request: Request, integration_id: int, enabled: bool):
    user, error = _require_user(store, request)
    if error:
        return error
    denied = _need(store, user, "connect_integrations")
    if denied:
        return denied
    with store._lock:
        row = store.conn.execute(
            "SELECT id, kind, status FROM integrations WHERE id = ? AND organisation_id = ?",
            (integration_id, user["organisation_id"]),
        ).fetchone()
        if row is None:
            return JSONResponse({"error": "No such integration."}, status_code=404)
        store.conn.execute(
            "UPDATE integrations SET enabled = ?, updated_at = ? WHERE id = ?",
            (1 if enabled else 0, _now(), integration_id),
        )
        _audit(
            store, user["organisation_id"], user["user_id"],
            "integration_enabled" if enabled else "integration_disabled", row["kind"],
        )
        store.conn.commit()
    return {"ok": True, "enabled": enabled}


def _admin_body() -> str:
    return """
    <header class="top"><div>
      <p class="kicker">FORGE Admin control centre</p>
      <h1>Integrations</h1>
      <p class="muted">Bring your own infra. Connect the tools people already use, with an API key or MCP server. Keys are encrypted when saved and never returned. A company Slack bot can be called from any Slack channel the company bot is invited to. A connection stays configured or failed until a live check succeeds. Dummy keys stay on this machine.</p>
    </div></header>
    <form id="integration-form" class="filters" novalidate>
      <h2>Add or update a connection</h2>
      <label>Tool <select id="integration-kind"></select></label>
      <label id="base-wrap">URL <input id="integration-base" autocomplete="off"></label>
      <label id="account-wrap">Account <input id="integration-account" autocomplete="off"></label>
      <label id="secret-wrap">API key <input id="integration-secret" type="password" autocomplete="new-password"></label>
      <p class="muted">The API key is encrypted when it is saved. The page shows Encrypted and a fingerprint. The key itself is never shown again.</p>
      <p id="integration-help" class="muted"></p>
      <p id="integration-error" class="form-error" hidden></p>
      <button type="submit" id="save-integration" disabled>Save connection</button>
    </form>
    <p id="status" class="muted">Loading integrations…</p>
    <section>
      <h2>Communication tools</h2>
      <table><thead><tr><th>Tool</th><th>Status</th><th>Encrypted key</th><th>Used for</th><th></th></tr></thead><tbody id="communication-rows"></tbody></table>
    </section>
    <section>
      <h2>Engineering tools</h2>
      <table><thead><tr><th>Tool</th><th>Status</th><th>Encrypted key</th><th>Used for</th><th></th></tr></thead><tbody id="engineering-rows"></tbody></table>
    </section>
    <section>
      <h2>MCP servers</h2>
      <table><thead><tr><th>Tool</th><th>Status</th><th>Encrypted key</th><th>Used for</th><th></th></tr></thead><tbody id="mcp-rows"></tbody></table>
    </section>
    """


def _admin_script() -> str:
    return """
    const status = document.getElementById('status');
    const form = document.getElementById('integration-form');
    const kind = document.getElementById('integration-kind');
    const base = document.getElementById('integration-base');
    const account = document.getElementById('integration-account');
    const secret = document.getElementById('integration-secret');
    const save = document.getElementById('save-integration');
    const help = document.getElementById('integration-help');
    const error = document.getElementById('integration-error');
    let catalog = [];
    let rows = [];
    const pencilIcon = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M4 20h4l10.5-10.5-4-4L4 16v4z"/><path d="m13.5 6.5 4 4"/></svg>';
    const trashIcon = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M9 3h6l1 2h4v2H4V5h4l1-2zm1 6h2v9h-2V9zm4 0h2v9h-2V9zM7 9h2v9H7V9zM6 21h12a1 1 0 0 0 1-1V8H5v12a1 1 0 0 0 1 1z"/></svg>';
    function escapeHtml(value) {
      return String(value ?? '').replace(/[&<>"']/g, (char) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
      }[char]));
    }
    function selected() {
      return catalog.find((item) => item.kind === kind.value) || catalog[0];
    }
    function syncForm() {
      const item = selected();
      if (!item) return;
      document.getElementById('base-wrap').hidden = !item.base_label;
      document.getElementById('account-wrap').hidden = !item.account_label;
      document.getElementById('secret-wrap').firstChild.textContent = (item.secret_label || 'API key') + ' ';
      document.getElementById('base-wrap').firstChild.textContent = (item.base_label || 'URL') + ' ';
      document.getElementById('account-wrap').firstChild.textContent = (item.account_label || 'Account') + ' ';
      help.textContent = item.used_for;
      const current = rows.find((row) => row.kind === item.kind);
      const needsSecret = item.kind !== 'mcp' && !(current && current.fingerprint);
      save.disabled = needsSecret && !secret.value.trim();
    }
    function rowHtml(row) {
      const key = row.fingerprint ? `Encrypted · ${escapeHtml(row.fingerprint)}` : 'Not stored';
      let actions = '';
      if (row.id) {
        actions = `<span class="row-actions">` +
          `<button type="button" class="text-action" data-test="${row.id}">Test</button>` +
          (row.enabled
            ? `<button type="button" class="text-action" data-disable="${row.id}">Disable</button>`
            : `<button type="button" class="text-action" data-enable="${row.id}">Enable</button>`) +
          `<button type="button" class="icon-action edit" data-edit="${row.id}" aria-label="Edit ${escapeHtml(row.name)}" title="Edit ${escapeHtml(row.name)}">${pencilIcon}</button>` +
          `<button type="button" class="icon-action" data-delete="${row.id}" aria-label="Delete ${escapeHtml(row.name)}" title="Delete ${escapeHtml(row.name)}">${trashIcon}</button>` +
          `</span>`;
      }
      return `<tr><td>${escapeHtml(row.name)}</td><td>${escapeHtml(row.status.replaceAll('_', ' '))}</td><td>${key}</td><td>${escapeHtml(row.used_for)}</td><td>${actions}</td></tr>`;
    }
    function fill(list, category) {
      document.getElementById(category + '-rows').innerHTML = list.filter((row) => row.category === category).map(rowHtml).join('')
        || '<tr><td colspan="5">No tools in this category.</td></tr>';
    }
    async function load() {
      status.hidden = false;
      status.textContent = 'Loading integrations…';
      const response = await fetch('/api/admin/integrations');
      if (response.status === 401) { window.location = '/admin'; return; }
      const data = await response.json();
      if (!response.ok) {
        status.textContent = data.error || 'Integrations could not be loaded.';
        return;
      }
      catalog = data.catalog || [];
      rows = data.integrations || [];
      kind.innerHTML = catalog.map((item) => `<option value="${escapeHtml(item.kind)}">${escapeHtml(item.name)}</option>`).join('');
      fill(rows, 'communication');
      fill(rows, 'engineering');
      fill(rows, 'mcp');
      base.value = '';
      account.value = '';
      secret.value = '';
      status.hidden = true;
      syncForm();
    }
    kind.addEventListener('change', () => { secret.value = ''; syncForm(); });
    secret.addEventListener('input', syncForm);
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      error.hidden = true;
      save.disabled = true;
      const response = await fetch('/api/admin/integrations', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          kind: kind.value,
          base_url: base.value,
          account: account.value,
          secret: secret.value,
        }),
      });
      const data = await response.json();
      secret.value = '';
      if (!response.ok) {
        error.hidden = false;
        error.textContent = data.detail || data.error || 'The connection could not be saved.';
      }
      await load();
    });
    document.body.addEventListener('click', async (event) => {
      const editButton = event.target.closest('[data-edit]');
      if (editButton) {
        const row = rows.find((item) => String(item.id) === String(editButton.dataset.edit));
        if (!row) return;
        kind.value = row.kind;
        syncForm();
        base.value = row.base_url || '';
        account.value = row.account || '';
        secret.value = '';
        form.scrollIntoView({behavior: 'smooth', block: 'start'});
        secret.focus();
        return;
      }
      const deleteButton = event.target.closest('[data-delete]');
      const testButton = event.target.closest('[data-test]');
      const disableButton = event.target.closest('[data-disable]');
      const enableButton = event.target.closest('[data-enable]');
      if (!deleteButton && !testButton && !disableButton && !enableButton) return;
      const id = (deleteButton || testButton || disableButton || enableButton).dataset.delete
        || (testButton || disableButton || enableButton || {}).dataset.test
        || (disableButton || enableButton || {}).dataset.disable
        || (enableButton || {}).dataset.enable;
      if (deleteButton && window.askPageConfirm) {
        const ok = await window.askPageConfirm(
          'Delete this connection?',
          'FORGE will remove this tool until it is connected again.',
          'Delete',
        );
        if (!ok) return;
      }
      if ((disableButton || enableButton) && window.askPageConfirm) {
        const ok = await window.askPageConfirm(
          disableButton ? 'Disable this connection?' : 'Enable this connection?',
          disableButton ? 'FORGE will stop using this tool until it is enabled again.' : 'FORGE can use this tool after it is enabled.',
          disableButton ? 'Disable' : 'Enable',
        );
        if (!ok) return;
      }
      const path = deleteButton ? 'delete' : (testButton ? 'test' : (disableButton ? 'disable' : 'enable'));
      const response = await fetch('/api/admin/integrations/' + id + '/' + path, {method: 'POST'});
      const data = await response.json();
      if (testButton && window.showPageNotice) {
        await window.showPageNotice(
          response.ok ? 'Connection test' : 'Connection test failed',
          data.detail || data.error || (response.ok ? 'The connection test finished.' : 'The connection test failed.'),
        );
      } else if (!response.ok && window.showPageNotice) {
        await window.showPageNotice('Integrations', data.detail || data.error || 'The connection could not be updated.');
      }
      await load();
    });
    load();
    """


def _workspace_body() -> str:
    return """
    <header class="top home-top"><div>
      <p class="kicker">FORGE Workspace</p>
      <h1>Integrations</h1>
      <p class="muted">These are the communication, engineering, and MCP tools connected for this organisation. Keys are not shown here. A tool is connected only after a live check succeeds.</p>
    </div></header>
    <p id="status" class="muted">Loading integrations…</p>
    <p id="configure" class="muted" hidden></p>
    <section class="table-card">
      <table><thead><tr><th>Tool</th><th>Category</th><th>Status</th><th>Used for</th></tr></thead><tbody id="integration-rows"></tbody></table>
    </section>
    """


def _workspace_script() -> str:
    return """
    const status = document.getElementById('status');
    async function load() {
      const response = await fetch('/api/workspace/integrations');
      if (response.status === 401) { window.location = '/workspace'; return; }
      const data = await response.json();
      if (!response.ok) {
        status.textContent = data.error || 'Integrations could not be loaded.';
        return;
      }
      const rows = data.integrations || [];
      document.getElementById('integration-rows').innerHTML = rows.map((row) =>
        `<tr><td>${escapeHtml(row.name)}</td><td>${escapeHtml(row.category)}</td><td>${escapeHtml(String(row.status || '').replaceAll('_', ' '))}</td><td>${escapeHtml(row.used_for)}</td></tr>`
      ).join('') || '<tr><td colspan="4">No integrations are available.</td></tr>';
      const configure = document.getElementById('configure');
      if (data.can_configure) {
        configure.hidden = false;
        configure.innerHTML = 'Owner and Super Admin can connect tools on <a href="/admin/integrations">Admin Integrations</a>.';
      }
      status.hidden = true;
    }
    function escapeHtml(value) {
      return String(value ?? '').replace(/[&<>"']/g, (char) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
      }[char]));
    }
    load();
    """
