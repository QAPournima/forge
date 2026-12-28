"""Bring-your-own-infra connections for communication, engineering, and MCP tools.

Dummy keys stay on this machine. Example hosts are never called. A connection is
marked connected only after a live API check succeeds.
"""

from __future__ import annotations

import base64
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ondemand.providers import _live
from ondemand.secrets_store import CredentialError, decrypt_secret

DUMMY_PREFIX = "dummy-"

CATALOG = (
    {
        "kind": "slack",
        "category": "communication",
        "name": "Slack",
        "secret_label": "Bot token",
        "base_label": "",
        "account_label": "",
        "extra_label": "",
        "used_for": "Start FORGE from any Slack channel the company bot is invited to.",
    },
    {
        "kind": "teams",
        "category": "communication",
        "name": "Microsoft Teams",
        "secret_label": "Webhook URL",
        "base_label": "",
        "account_label": "Channel",
        "extra_label": "",
        "used_for": "Send FORGE replies to a Teams channel.",
    },
    {
        "kind": "microsoft",
        "category": "communication",
        "name": "Microsoft",
        "secret_label": "Client secret",
        "base_label": "Tenant ID",
        "account_label": "Client ID",
        "extra_label": "",
        "used_for": "Sign in to Microsoft Graph with the organisation app.",
    },
    {
        "kind": "jira",
        "category": "engineering",
        "name": "Jira",
        "secret_label": "API token",
        "base_label": "Base URL",
        "account_label": "Email",
        "extra_label": "",
        "used_for": "Read Jira tickets from the tracker the team already uses.",
    },
    {
        "kind": "azure_devops",
        "category": "engineering",
        "name": "Azure DevOps",
        "secret_label": "Personal access token",
        "base_label": "Organisation URL",
        "account_label": "Project",
        "extra_label": "",
        "used_for": "Read Azure Boards work items and keep DevOps as the project tool.",
    },
    {
        "kind": "github",
        "category": "engineering",
        "name": "GitHub",
        "secret_label": "Token",
        "base_label": "API base URL",
        "account_label": "",
        "extra_label": "",
        "used_for": "Read GitHub pull requests from the repositories the team already uses.",
    },
    {
        "kind": "gitlab",
        "category": "engineering",
        "name": "GitLab",
        "secret_label": "Token",
        "base_label": "API base URL",
        "account_label": "",
        "extra_label": "",
        "used_for": "Read GitLab merge requests from the repositories the team already uses.",
    },
    {
        "kind": "mcp",
        "category": "mcp",
        "name": "MCP server",
        "secret_label": "API key",
        "base_label": "Server URL",
        "account_label": "",
        "extra_label": "",
        "used_for": "Let an everyday AI tool call FORGE through MCP.",
    },
)
CATALOG_BY_KIND = {item["kind"]: item for item in CATALOG}


class IntegrationError(Exception):
    pass


def is_dummy(secret: str) -> bool:
    value = (secret or "").strip().lower()
    return (not value) or value.startswith(DUMMY_PREFIX) or value in {"dummy", "changeme"}


def catalog_item(kind: str) -> dict:
    item = CATALOG_BY_KIND.get(kind)
    if item is None:
        raise IntegrationError("That integration is not supported.")
    return item


def public_catalog() -> list[dict]:
    return [dict(item) for item in CATALOG]


def test_connection(kind: str, secret: str, base_url: str = "", account: str = "", extra: str = "") -> dict:
    """Check one connection. Dummy secrets never leave the machine."""
    catalog_item(kind)
    secret = (secret or "").strip()
    base_url = (base_url or "").strip()
    account = (account or "").strip()
    if kind != "mcp" and not secret:
        raise IntegrationError("A credential is required.")
    if secret and is_dummy(secret):
        return {"ok": True, "live": False, "status": "configured", "detail": "Dummy credential stayed on this machine."}
    if kind == "mcp" and (not base_url or "example" in base_url):
        return {"ok": True, "live": False, "status": "configured", "detail": "Dummy credential stayed on this machine."}
    if kind == "teams":
        return _test_teams(secret)
    if kind == "mcp":
        return _test_mcp(base_url, secret)
    if kind == "slack":
        return _test_slack(secret)
    if kind == "jira":
        return _test_jira(base_url, account, secret)
    if kind == "github":
        return _test_github(base_url or "https://api.github.com", secret)
    if kind == "gitlab":
        return _test_gitlab(base_url, secret)
    if kind == "azure_devops":
        return _test_azure(base_url, secret)
    if kind == "microsoft":
        return _test_microsoft(base_url, account, secret)
    raise IntegrationError("That integration is not supported.")


def overlay_runtime_env(env: dict | None = None, store=None, organisation_id: int | None = None) -> dict:
    """Copy connected organisation credentials onto a runtime env. Secrets stay in memory."""
    merged = dict(os.environ if env is None else env)
    close = False
    if store is None:
        path = merged.get("DATABASE_PATH", "").strip()
        if not path or not os.path.exists(path):
            return merged
        from ondemand.store import Store
        store = Store(path)
        close = True
    try:
        if organisation_id is None:
            row = store.conn.execute("SELECT id FROM organisations WHERE slug = 'default'").fetchone()
            if row is None:
                return merged
            organisation_id = row["id"]
        rows = store.conn.execute(
            """SELECT i.kind, i.status, i.enabled, i.base_url, i.account, i.extra, c.ciphertext
               FROM integrations i
               LEFT JOIN credentials c ON c.id = i.credential_id
               WHERE i.organisation_id = ? AND i.enabled = 1""",
            (organisation_id,),
        ).fetchall()
    except Exception:
        return merged
    finally:
        if close:
            store.conn.close()
    connected = {}
    for row in rows:
        if row["status"] != "connected":
            continue
        secret = ""
        if row["ciphertext"]:
            try:
                secret = decrypt_secret(row["ciphertext"])
            except CredentialError:
                continue
        connected[row["kind"]] = {
            "secret": secret,
            "base_url": row["base_url"] or "",
            "account": row["account"] or "",
            "status": row["status"],
        }
    if "jira" in connected:
        item = connected["jira"]
        merged["JIRA_API_TOKEN"] = item["secret"]
        if item["base_url"]:
            merged["JIRA_BASE_URL"] = item["base_url"]
        if item["account"]:
            merged["JIRA_EMAIL"] = item["account"]
        if "azure_devops" not in connected:
            merged["QH_TRACKER"] = "jira"
    if "azure_devops" in connected:
        item = connected["azure_devops"]
        merged["AZURE_TOKEN"] = item["secret"]
        if item["base_url"]:
            merged["AZURE_ORG_URL"] = item["base_url"]
        if item["account"]:
            merged["AZURE_PROJECT"] = item["account"]
        if "jira" not in connected:
            merged["QH_TRACKER"] = "azure"
    if "github" in connected:
        item = connected["github"]
        merged["GITHUB_TOKEN"] = item["secret"]
        if item["base_url"]:
            merged["GITHUB_API_BASE"] = item["base_url"]
        if "gitlab" not in connected:
            merged["QH_GIT"] = "github"
    if "gitlab" in connected:
        item = connected["gitlab"]
        merged["GITLAB_TOKEN"] = item["secret"]
        if item["base_url"]:
            merged["GITLAB_API_BASE"] = item["base_url"]
        if "github" not in connected:
            merged["QH_GIT"] = "gitlab"
    if "slack" in connected and connected["slack"]["secret"]:
        merged["SLACK_BOT_TOKEN"] = connected["slack"]["secret"]
    if "teams" in connected and connected["teams"]["secret"]:
        merged["TEAMS_WEBHOOK_URL"] = connected["teams"]["secret"]
        merged["QH_CHAT"] = "teams" if "slack" not in connected else merged.get("QH_CHAT", "slack")
        if connected["teams"]["account"]:
            merged["TEAMS_CHANNEL"] = connected["teams"]["account"]
    return merged


def list_integrations(store, organisation_id: int, include_admin: bool = False) -> list[dict]:
    rows = store.conn.execute(
        """SELECT i.*, c.fingerprint
           FROM integrations i
           LEFT JOIN credentials c ON c.id = i.credential_id
           WHERE i.organisation_id = ?
           ORDER BY i.id""",
        (organisation_id,),
    ).fetchall()
    saved = {row["kind"]: row for row in rows}
    items = []
    for spec in CATALOG:
        row = saved.get(spec["kind"])
        item = {
            "kind": spec["kind"],
            "category": spec["category"],
            "name": spec["name"],
            "used_for": spec["used_for"],
            "status": "not_configured",
            "enabled": False,
            "base_url": "",
            "account": "",
            "last_error": "",
            "last_success_at": None,
            "id": None,
        }
        if row is not None:
            item.update({
                "id": row["id"],
                "status": row["status"] if row["enabled"] else "disabled",
                "enabled": bool(row["enabled"]),
                "base_url": row["base_url"] or "",
                "account": row["account"] or "",
                "last_error": row["last_error"] or "",
                "last_success_at": row["last_success_at"],
            })
            if include_admin:
                item["fingerprint"] = row["fingerprint"]
                item["auth_method"] = row["auth_method"] or "api_key"
        items.append(item)
    return items


def _require_live_url(url: str, allow_local: bool = False) -> str:
    value = (url or "").rstrip("/")
    if not value:
        raise IntegrationError("A URL is required for this integration.")
    local = value.startswith("http://127.0.0.1") or value.startswith("http://localhost")
    if allow_local and local:
        return value
    if not value.startswith("https://"):
        raise IntegrationError("Integration URLs must use https, except a local MCP server.")
    if not _live(value):
        raise IntegrationError("Example hosts are never called.")
    return value


def _get(url: str, headers: dict) -> dict | list | str:
    request = Request(url, headers={"Accept": "application/json", **headers})
    try:
        with urlopen(request, timeout=20) as response:
            raw = response.read().decode()
    except HTTPError as exc:
        raise IntegrationError(f"The host answered {exc.code}.") from exc
    except (URLError, OSError, TimeoutError) as exc:
        raise IntegrationError("The host could not be reached.") from exc
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _test_slack(token: str) -> dict:
    payload = _get("https://slack.com/api/auth.test", {"Authorization": f"Bearer {token}"})
    if not isinstance(payload, dict) or not payload.get("ok"):
        raise IntegrationError("Slack did not accept that token.")
    return {"ok": True, "live": True, "status": "connected", "detail": "Slack accepted the bot token."}


def _test_jira(base_url: str, email: str, token: str) -> dict:
    base = _require_live_url(base_url)
    if not email:
        raise IntegrationError("A Jira email is required.")
    auth = base64.b64encode(f"{email}:{token}".encode()).decode()
    payload = _get(f"{base}/rest/api/2/myself", {"Authorization": f"Basic {auth}"})
    if not isinstance(payload, dict) or not (payload.get("accountId") or payload.get("name") or payload.get("emailAddress")):
        raise IntegrationError("Jira did not accept that token.")
    return {"ok": True, "live": True, "status": "connected", "detail": "Jira accepted the API token."}


def _test_github(base_url: str, token: str) -> dict:
    base = _require_live_url(base_url)
    payload = _get(f"{base}/user", {"Authorization": f"Bearer {token}"})
    if not isinstance(payload, dict) or not payload.get("login"):
        raise IntegrationError("GitHub did not accept that token.")
    return {"ok": True, "live": True, "status": "connected", "detail": "GitHub accepted the token."}


def _test_gitlab(base_url: str, token: str) -> dict:
    base = _require_live_url(base_url)
    payload = _get(f"{base}/user", {"PRIVATE-TOKEN": token})
    if not isinstance(payload, dict) or not payload.get("username"):
        raise IntegrationError("GitLab did not accept that token.")
    return {"ok": True, "live": True, "status": "connected", "detail": "GitLab accepted the token."}


def _test_azure(base_url: str, token: str) -> dict:
    base = _require_live_url(base_url)
    auth = base64.b64encode(f":{token}".encode()).decode()
    payload = _get(f"{base}/_apis/projects?api-version=7.1", {"Authorization": f"Basic {auth}"})
    if not isinstance(payload, dict) or "value" not in payload:
        raise IntegrationError("Azure DevOps did not accept that token.")
    return {"ok": True, "live": True, "status": "connected", "detail": "Azure DevOps accepted the token."}


def _test_microsoft(tenant: str, client_id: str, secret: str) -> dict:
    if not tenant or not client_id:
        raise IntegrationError("A tenant ID and client ID are required.")
    if not _live(f"https://login.microsoftonline.com/{tenant}"):
        raise IntegrationError("Example hosts are never called.")
    body = urlencode({
        "client_id": client_id,
        "client_secret": secret,
        "grant_type": "client_credentials",
        "scope": "https://graph.microsoft.com/.default",
    }).encode()
    request = Request(
        f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
    )
    try:
        with urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode())
    except HTTPError as exc:
        raise IntegrationError(f"Microsoft answered {exc.code}.") from exc
    except (URLError, OSError, TimeoutError, ValueError) as exc:
        raise IntegrationError("Microsoft could not be reached.") from exc
    token = payload.get("access_token")
    if not token:
        raise IntegrationError("Microsoft did not return an access token.")
    graph = _get("https://graph.microsoft.com/v1.0/organization", {"Authorization": f"Bearer {token}"})
    if not isinstance(graph, dict):
        raise IntegrationError("Microsoft Graph did not accept that token.")
    return {"ok": True, "live": True, "status": "connected", "detail": "Microsoft Graph accepted the app credentials."}


def _test_teams(webhook: str) -> dict:
    if is_dummy(webhook):
        return {"ok": True, "live": False, "status": "configured", "detail": "Dummy credential stayed on this machine."}
    _require_live_url(webhook)
    return {
        "ok": True,
        "live": False,
        "status": "configured",
        "detail": "The Teams webhook is stored. This page does not send a live Teams message.",
    }


def _test_mcp(base_url: str, secret: str) -> dict:
    base = _require_live_url(base_url, allow_local=True)
    headers = {}
    if secret and not is_dummy(secret):
        headers["Authorization"] = f"Bearer {secret}"
    _get(base, headers)
    return {"ok": True, "live": True, "status": "connected", "detail": "The MCP server answered."}
