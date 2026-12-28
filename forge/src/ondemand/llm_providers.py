"""AI provider adapters. Dummy keys never leave the machine. Customer keys are BYOLLM."""

from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ondemand.providers import _live

DUMMY_PREFIX = "dummy-"
DEFAULT_BASES = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "openai_compatible": "",
    "local": "http://127.0.0.1:11434/v1",
}
AGENT_ROUTES = (
    ("requirements", "economical"),
    ("planning", "reasoning"),
    ("development", "coding"),
    ("review", "review"),
    ("qa", "testing"),
    ("reporting", "economical"),
)


class ProviderError(Exception):
    pass


def is_dummy(api_key: str) -> bool:
    return api_key.startswith(DUMMY_PREFIX) or api_key in {"dummy", "changeme"}


def default_base(kind: str, base_url: str | None) -> str:
    if base_url:
        return base_url.rstrip("/")
    return DEFAULT_BASES.get(kind, "").rstrip("/")


def validate_provider(kind: str, api_key: str, base_url: str | None = None) -> dict:
    """Return models for a provider. Dummy keys stay local. Example hosts are never called."""
    if is_dummy(api_key):
        return {"ok": True, "models": _dummy_models(kind), "live": False}
    base = default_base(kind, base_url)
    if not base:
        raise ProviderError("A base URL is required for this provider.")
    if kind != "local" and not base.startswith("https://"):
        raise ProviderError("Provider URLs must use https, except a local endpoint.")
    if kind == "local" and not (base.startswith("http://127.0.0.1") or base.startswith("http://localhost")):
        raise ProviderError("A local endpoint must stay on localhost.")
    if not _live(base):
        raise ProviderError("Example hosts are never called.")
    models = _list_models(kind, api_key, base)
    return {"ok": True, "models": models, "live": True}


def fallback_models(kind: str) -> list[str]:
    return _dummy_models(kind)


def _dummy_models(kind: str) -> list[str]:
    return {
        "openai": ["gpt-4.1-mini", "gpt-4.1"],
        "anthropic": ["claude-haiku-4-5-20251001", "claude-sonnet-5-5"],
        "gemini": ["gemini-2.0-flash", "gemini-2.0-pro"],
        "openai_compatible": ["compatible-model"],
        "local": ["local-model"],
    }.get(kind, ["model"])


def _list_models(kind: str, api_key: str, base: str) -> list[str]:
    if kind == "gemini":
        url = f"{base}/models?key={api_key}"
        headers = {"Accept": "application/json"}
    elif kind == "anthropic":
        url = f"{base}/models"
        headers = {
            "Accept": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        }
    else:
        url = f"{base}/models"
        headers = {"Accept": "application/json", "Authorization": f"Bearer {api_key}"}
    request = Request(url, headers=headers)
    try:
        with urlopen(request, timeout=20) as response:
            body = json.loads(response.read().decode())
    except HTTPError as exc:
        raise ProviderError(f"The provider rejected the credential ({exc.code}).") from exc
    except URLError as exc:
        raise ProviderError("The provider could not be reached.") from exc
    models = []
    for item in body.get("data") or body.get("models") or []:
        name = item.get("id") or item.get("name") or ""
        if name:
            models.append(str(name).split("/")[-1])
    if not models:
        raise ProviderError("The provider returned no models.")
    return models


def resolve_byollm(conn, organisation_id: int, agent_key: str, user_id: int | None = None) -> dict:
    """Choose a customer provider. Never fall back to a FORGE-owned key."""
    route = conn.execute(
        """SELECT * FROM model_routes WHERE organisation_id = ? AND agent_key = ?""",
        (organisation_id, agent_key),
    ).fetchone()
    provider = None
    assigned_models = []
    if user_id:
        provider = conn.execute(
            """SELECT * FROM ai_providers
               WHERE organisation_id = ? AND user_id = ? AND enabled = 1
               ORDER BY id DESC LIMIT 1""",
            (organisation_id, user_id),
        ).fetchone()
    if provider is None and route:
        assigned = conn.execute(
            """SELECT provider_id FROM model_route_providers
               WHERE organisation_id = ? AND agent_key = ?
               ORDER BY position, provider_id""",
            (organisation_id, agent_key),
        ).fetchall()
        assigned_ids = [row["provider_id"] for row in assigned]
        if not assigned_ids and route["provider_id"]:
            assigned_ids = [route["provider_id"]]
            if route["fallback_provider_id"]:
                assigned_ids.append(route["fallback_provider_id"])
        assigned_models = conn.execute(
            """SELECT model_id, provider_id FROM model_route_models
               WHERE organisation_id = ? AND agent_key = ?
               ORDER BY position, model_id""",
            (organisation_id, agent_key),
        ).fetchall()
        if not assigned_models and route["model_id"]:
            assigned_models = [{"model_id": route["model_id"], "provider_id": route["provider_id"]}]
        for provider_id in assigned_ids:
            candidate = conn.execute(
                "SELECT * FROM ai_providers WHERE id = ? AND organisation_id = ? AND enabled = 1",
                (provider_id, organisation_id),
            ).fetchone()
            if candidate is None:
                continue
            if assigned_models and _route_model_for_provider(conn, candidate, assigned_models) is None:
                continue
            provider = candidate
            break
    else:
        assigned_models = []
    if provider is None:
        provider = conn.execute(
            """SELECT * FROM ai_providers
               WHERE organisation_id = ? AND user_id IS NULL AND enabled = 1 AND is_default = 1
               LIMIT 1""",
            (organisation_id,),
        ).fetchone()
    if provider is None:
        provider = conn.execute(
            """SELECT * FROM ai_providers
               WHERE organisation_id = ? AND enabled = 1
               ORDER BY id LIMIT 1""",
            (organisation_id,),
        ).fetchone()
    if provider is None:
        raise ProviderError("No customer AI provider is configured. FORGE will not use its own key.")
    if route and not assigned_models:
        assigned_models = conn.execute(
            """SELECT model_id, provider_id FROM model_route_models
               WHERE organisation_id = ? AND agent_key = ?
               ORDER BY position, model_id""",
            (organisation_id, agent_key),
        ).fetchall()
        if not assigned_models and route["model_id"]:
            assigned_models = [{"model_id": route["model_id"], "provider_id": route["provider_id"]}]
    model = _route_model_for_provider(conn, provider, assigned_models)
    if not model:
        raise ProviderError("No model is configured for this provider.")
    return {
        "provider_id": provider["id"],
        "kind": provider["kind"],
        "base_url": provider["base_url"],
        "model": model,
        "credential_id": provider["credential_id"],
        "billing_source": "byollm",
        "fallback_provider_id": (route["fallback_provider_id"] if route else None) or provider["fallback_provider_id"],
    }


def _provider_model_ids(conn, provider) -> set[str]:
    rows = conn.execute(
        "SELECT model_id FROM ai_models WHERE provider_id = ?",
        (provider["id"],),
    ).fetchall()
    if rows:
        return {row["model_id"] for row in rows}
    return set(fallback_models(provider["kind"]))


def effective_route(conn, organisation_id: int, agent_key: str) -> dict:
    """Return the provider and model an agent will use, including the default LLM."""
    try:
        chosen = resolve_byollm(conn, organisation_id, agent_key)
    except ProviderError:
        return {
            "provider_id": None,
            "provider_name": "",
            "model_id": "",
            "source": "none",
        }
    provider = conn.execute(
        "SELECT name FROM ai_providers WHERE id = ?",
        (chosen["provider_id"],),
    ).fetchone()
    route = conn.execute(
        """SELECT provider_id, model_id FROM model_routes
           WHERE organisation_id = ? AND agent_key = ?""",
        (organisation_id, agent_key),
    ).fetchone()
    assigned = bool(route and (route["provider_id"] or route["model_id"]))
    if not assigned:
        assigned = conn.execute(
            """SELECT 1 FROM model_route_providers
               WHERE organisation_id = ? AND agent_key = ? LIMIT 1""",
            (organisation_id, agent_key),
        ).fetchone() is not None
    return {
        "provider_id": chosen["provider_id"],
        "provider_name": provider["name"] if provider else "",
        "model_id": chosen["model"] or "",
        "source": "route" if assigned else "default",
    }


def _route_model_for_provider(conn, provider, assigned_models) -> str | None:
    catalog = _provider_model_ids(conn, provider)
    for item in assigned_models:
        model_id = item["model_id"]
        provider_id = item["provider_id"]
        if provider_id and provider_id != provider["id"]:
            continue
        if not catalog or model_id in catalog:
            return model_id
    if assigned_models:
        return None
    if provider["default_model"]:
        return provider["default_model"]
    stored = conn.execute(
        "SELECT model_id FROM ai_models WHERE provider_id = ? ORDER BY id LIMIT 1",
        (provider["id"],),
    ).fetchone()
    if stored and stored["model_id"]:
        return stored["model_id"]
    fallback = fallback_models(provider["kind"])
    return fallback[0] if fallback else None
