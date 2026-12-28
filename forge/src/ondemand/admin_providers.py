"""AI provider, model route, and BYOLLM administration."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from ondemand.access import can_access_ai, has_permission
from ondemand.admin import _audit, _require_user, _session_user
from ondemand.llm_providers import AGENT_ROUTES, ProviderError, effective_route, fallback_models, resolve_byollm, validate_provider
from ondemand.secrets_store import CredentialError, decrypt_secret, encrypt_secret, fingerprint

PLANET_NAMES = {
    "requirements": "Mercury",
    "planning": "Venus",
    "development": "Earth",
    "review": "Mars",
    "qa": "Jupiter",
    "reporting": "Saturn",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _need(store, user, permission: str):
    with store._lock:
        allowed = has_permission(store.conn, user["organisation_id"], user["role_key"], permission)
    if not allowed:
        return JSONResponse({"error": "You do not have permission to do that."}, status_code=403)
    return None


def _public_provider(row) -> dict:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "name": row["name"],
        "base_url": row["base_url"],
        "enabled": bool(row["enabled"]),
        "billing_source": row["billing_source"],
        "default_model": row["default_model"],
        "is_default": bool(row["is_default"]),
        "fallback_provider_id": row["fallback_provider_id"],
        "user_id": row["user_id"],
        "fingerprint": row["fingerprint"] if "fingerprint" in row.keys() else None,
        "last_validated_at": row["last_validated_at"],
        "last_error": row["last_error"],
    }


def mount_providers(app: FastAPI, store) -> None:
    @app.get("/admin/providers", response_class=HTMLResponse)
    def providers_page(request: Request):
        from ondemand.admin import _admin_nav, _login_page, _shell

        user = _session_user(store, request)
        if user is None:
            return HTMLResponse(_login_page(True))
        if not can_access_ai(user["role_key"]):
            return HTMLResponse("AI and integrations are only available to Owner and Super Admin.", status_code=403)
        return HTMLResponse(_shell(
            "AI providers", _providers_body(), _providers_script(),
            nav=_admin_nav("AI providers", user["role_key"]),
        ))

    @app.get("/api/admin/providers")
    def list_providers(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_ai_providers")
        view = _need(store, user, "view_ai_usage")
        if denied and view:
            return denied
        with store._lock:
            _ensure_routes(store, user["organisation_id"])
            rows = store.conn.execute(
                """SELECT p.*, c.fingerprint
                   FROM ai_providers p
                   LEFT JOIN credentials c ON c.id = p.credential_id
                   WHERE p.organisation_id = ?
                   ORDER BY p.id""",
                (user["organisation_id"],),
            ).fetchall()
            routes = store.conn.execute(
                "SELECT agent_key, provider_id, model_id, fallback_provider_id FROM model_routes WHERE organisation_id = ?",
                (user["organisation_id"],),
            ).fetchall()
            route_order = {key: index for index, (key, _purpose) in enumerate(AGENT_ROUTES)}
            routes = sorted(routes, key=lambda row: route_order.get(row["agent_key"], len(route_order)))
            route_providers = store.conn.execute(
                """SELECT agent_key, provider_id FROM model_route_providers
                   WHERE organisation_id = ? ORDER BY agent_key, position, provider_id""",
                (user["organisation_id"],),
            ).fetchall()
            route_models = store.conn.execute(
                """SELECT agent_key, model_id, provider_id FROM model_route_models
                   WHERE organisation_id = ? ORDER BY agent_key, position, model_id""",
                (user["organisation_id"],),
            ).fetchall()
            usage = store.conn.execute(
                """SELECT COUNT(*) AS calls,
                          COALESCE(SUM(input_tokens), 0) AS input_tokens,
                          COALESCE(SUM(output_tokens), 0) AS output_tokens,
                          COALESCE(SUM(estimated_cost), 0) AS estimated_cost
                   FROM usage_events WHERE organisation_id = ? AND billing_source = 'byollm'""",
                (user["organisation_id"],),
            ).fetchone()
            usage_rows = store.conn.execute(
                """SELECT provider_id, agent_key,
                          COUNT(*) AS calls,
                          COALESCE(SUM(COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0)), 0) AS tokens
                   FROM usage_events
                   WHERE organisation_id = ? AND billing_source = 'byollm'
                   GROUP BY provider_id, agent_key""",
                (user["organisation_id"],),
            ).fetchall()
            model_rows = store.conn.execute(
                """SELECT m.provider_id, m.model_id, m.label
                   FROM ai_models m
                   JOIN ai_providers p ON p.id = m.provider_id
                   WHERE p.organisation_id = ?
                   ORDER BY m.id""",
                (user["organisation_id"],),
            ).fetchall()
            names = {
                saved["agent_key"]: saved["display_name"]
                for saved in store.conn.execute(
                    "SELECT agent_key, display_name FROM agent_names WHERE organisation_id = ?",
                    (user["organisation_id"],),
                )
            }
            models_by_provider = {}
            for row in model_rows:
                models_by_provider.setdefault(row["provider_id"], []).append(
                    {"id": row["model_id"], "label": row["label"] or row["model_id"]}
                )
            grouped = {}
            for row in route_providers:
                grouped.setdefault(row["agent_key"], []).append(row["provider_id"])
            grouped_models = {}
            for row in route_models:
                grouped_models.setdefault(row["agent_key"], []).append(
                    {"id": row["model_id"], "provider_id": row["provider_id"]}
                )
            enabled_ids = {row["id"] for row in rows if row["enabled"]}
            route_payload = []
            for row in routes:
                item = dict(row)
                assigned = grouped.get(row["agent_key"]) or (
                    [row["provider_id"]] if row["provider_id"] else []
                )
                item["provider_ids"] = [provider_id for provider_id in assigned if provider_id in enabled_ids]
                assigned_models = grouped_models.get(row["agent_key"]) or (
                    [{"id": row["model_id"], "provider_id": row["provider_id"]}] if row["model_id"] else []
                )
                item["model_ids"] = [
                    model["id"]
                    for model in assigned_models
                    if model["provider_id"] is None or model["provider_id"] in item["provider_ids"]
                ]
                if not item["provider_ids"]:
                    item["model_ids"] = []
                planet = PLANET_NAMES.get(row["agent_key"], row["agent_key"])
                custom = names.get(row["agent_key"]) or ""
                effective = effective_route(store.conn, user["organisation_id"], row["agent_key"])
                item["planet_name"] = planet
                item["custom_name"] = custom
                item["display_name"] = custom or planet
                item["effective_provider_id"] = effective["provider_id"]
                item["effective_provider_name"] = effective["provider_name"]
                item["effective_model_id"] = effective["model_id"]
                item["llm_source"] = effective["source"]
                if not item["provider_ids"] and effective["provider_id"]:
                    item["provider_ids"] = [effective["provider_id"]]
                    item["model_ids"] = [effective["model_id"]] if effective["model_id"] else []
                route_payload.append(item)
            providers = []
            for row in rows:
                item = _public_provider(row)
                stored = models_by_provider.get(row["id"]) or []
                item["models"] = stored or [
                    {"id": model_id, "label": model_id} for model_id in fallback_models(row["kind"])
                ]
                providers.append(item)
        usage_by_provider = {}
        for row in usage_rows:
            bucket = usage_by_provider.setdefault(row["provider_id"], {"calls": 0, "tokens": 0, "modules": {}})
            bucket["calls"] += row["calls"]
            bucket["tokens"] += row["tokens"]
            module = row["agent_key"] or "unassigned"
            module_bucket = bucket["modules"].setdefault(module, {"calls": 0, "tokens": 0})
            module_bucket["calls"] += row["calls"]
            module_bucket["tokens"] += row["tokens"]
        usage_providers = []
        for row in rows:
            recorded = usage_by_provider.get(row["id"], {"calls": 0, "tokens": 0, "modules": {}})
            modules = [
                {"agent_key": agent_key, "calls": values["calls"], "tokens": values["tokens"]}
                for agent_key, values in recorded["modules"].items()
            ]
            modules.sort(key=lambda item: (-item["tokens"], -item["calls"], item["agent_key"]))
            usage_providers.append({
                "id": row["id"],
                "name": row["name"],
                "kind": row["kind"],
                "enabled": bool(row["enabled"]),
                "calls": recorded["calls"],
                "tokens": recorded["tokens"],
                "modules": modules,
                "top_module": modules[0]["agent_key"] if modules else None,
            })
        return {
            "providers": providers,
            "routes": route_payload,
            "usage": {
                "calls": usage["calls"],
                "input_tokens": usage["input_tokens"],
                "output_tokens": usage["output_tokens"],
                "estimated_cost": usage["estimated_cost"] if usage["calls"] else None,
                "estimated_cost_note": "Estimated cost is not a bill.",
                "billing_source": "byollm",
                "providers": usage_providers,
            },
        }

    @app.post("/api/admin/providers")
    async def create_provider(request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_ai_providers")
        if denied:
            return denied
        body = await request.json()
        kind = str(body.get("kind") or "").strip()
        name = str(body.get("name") or kind).strip()
        api_key = str(body.get("api_key") or "")
        base_url = str(body.get("base_url") or "").strip() or None
        if kind not in {"openai", "anthropic", "gemini", "openai_compatible", "local"}:
            return JSONResponse({"error": "That provider kind is not supported."}, status_code=400)
        if not api_key:
            return JSONResponse({"error": "An API key is required."}, status_code=400)
        try:
            ciphertext = encrypt_secret(api_key)
        except CredentialError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        with store._lock:
            store.conn.execute(
                """INSERT INTO credentials (organisation_id, ciphertext, fingerprint, created_at)
                   VALUES (?, ?, ?, ?)""",
                (user["organisation_id"], ciphertext, fingerprint(api_key), _now()),
            )
            credential_id = store.conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
            store.conn.execute(
                """INSERT INTO ai_providers (
                    organisation_id, user_id, kind, name, base_url, credential_id, enabled,
                    billing_source, default_model, is_default, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, 'byollm', ?, 0, ?)""",
                (
                    user["organisation_id"], body.get("user_id"), kind, name, base_url,
                    credential_id, body.get("default_model"), _now(),
                ),
            )
            provider_id = store.conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
            _audit(store, user["organisation_id"], user["user_id"], "provider_created", name, kind)
            store.conn.commit()
        return {"ok": True, "id": provider_id, "fingerprint": fingerprint(api_key)}

    @app.post("/api/admin/providers/{provider_id}/validate")
    def validate(provider_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_ai_providers")
        if denied:
            return denied
        with store._lock:
            row = store.conn.execute(
                """SELECT p.*, c.ciphertext FROM ai_providers p
                   JOIN credentials c ON c.id = p.credential_id
                   WHERE p.id = ? AND p.organisation_id = ?""",
                (provider_id, user["organisation_id"]),
            ).fetchone()
        if row is None:
            return JSONResponse({"error": "No such provider."}, status_code=404)
        try:
            api_key = decrypt_secret(row["ciphertext"])
            result = validate_provider(row["kind"], api_key, row["base_url"])
        except (CredentialError, ProviderError) as exc:
            with store._lock:
                store.conn.execute(
                    "UPDATE ai_providers SET last_error = ? WHERE id = ?",
                    (str(exc), provider_id),
                )
                store.conn.commit()
            return JSONResponse({"error": str(exc)}, status_code=400)
        with store._lock:
            store.conn.execute("DELETE FROM ai_models WHERE provider_id = ?", (provider_id,))
            for model_id in result["models"]:
                store.conn.execute(
                    "INSERT INTO ai_models (provider_id, model_id, label) VALUES (?, ?, ?)",
                    (provider_id, model_id, model_id),
                )
            default_model = row["default_model"] or result["models"][0]
            store.conn.execute(
                """UPDATE ai_providers
                   SET last_validated_at = ?, last_error = NULL, default_model = ?
                   WHERE id = ?""",
                (_now(), default_model, provider_id),
            )
            _audit(store, user["organisation_id"], user["user_id"], "provider_validated", row["name"])
            store.conn.commit()
        return {"ok": True, "models": result["models"], "live": result["live"]}

    @app.post("/api/admin/providers/{provider_id}/default")
    def set_default(provider_id: int, request: Request):
        return _update_provider_flag(store, request, provider_id, "default")

    @app.post("/api/admin/providers/{provider_id}/disable")
    def disable_provider(provider_id: int, request: Request):
        return _update_provider_flag(store, request, provider_id, "disable")

    @app.post("/api/admin/providers/{provider_id}/enable")
    def enable_provider(provider_id: int, request: Request):
        return _update_provider_flag(store, request, provider_id, "enable")

    @app.post("/api/admin/providers/{provider_id}")
    async def update_provider(provider_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_ai_providers")
        if denied:
            return denied
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Send the provider as JSON."}, status_code=400)
        kind = str(body.get("kind") or "").strip()
        name = str(body.get("name") or "").strip()
        api_key = str(body.get("api_key") or "")
        base_url = str(body.get("base_url") or "").strip() or None
        if kind not in {"openai", "anthropic", "gemini", "openai_compatible", "local"}:
            return JSONResponse({"error": "That provider kind is not supported."}, status_code=400)
        if not name:
            return JSONResponse({"error": "A provider name is required."}, status_code=400)
        with store._lock:
            row = store.conn.execute(
                "SELECT * FROM ai_providers WHERE id = ? AND organisation_id = ?",
                (provider_id, user["organisation_id"]),
            ).fetchone()
        if row is None:
            return JSONResponse({"error": "No such provider."}, status_code=404)
        credential_id = row["credential_id"]
        changed_secret = bool(api_key)
        if changed_secret:
            try:
                ciphertext = encrypt_secret(api_key)
            except CredentialError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            with store._lock:
                store.conn.execute(
                    """INSERT INTO credentials (organisation_id, ciphertext, fingerprint, created_at)
                       VALUES (?, ?, ?, ?)""",
                    (user["organisation_id"], ciphertext, fingerprint(api_key), _now()),
                )
                credential_id = store.conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
        reset_check = changed_secret or kind != row["kind"] or (base_url or "") != (row["base_url"] or "")
        with store._lock:
            store.conn.execute(
                """UPDATE ai_providers
                   SET kind = ?, name = ?, base_url = ?, credential_id = ?,
                       last_validated_at = CASE WHEN ? THEN NULL ELSE last_validated_at END,
                       last_error = CASE WHEN ? THEN NULL ELSE last_error END
                   WHERE id = ?""",
                (kind, name, base_url, credential_id, 1 if reset_check else 0, 1 if reset_check else 0, provider_id),
            )
            if reset_check:
                store.conn.execute("DELETE FROM ai_models WHERE provider_id = ?", (provider_id,))
            _audit(store, user["organisation_id"], user["user_id"], "provider_updated", name, kind)
            store.conn.commit()
        return {"ok": True, "id": provider_id}

    @app.post("/api/admin/providers/{provider_id}/delete")
    def delete_provider(provider_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_ai_providers")
        if denied:
            return denied
        with store._lock:
            row = store.conn.execute(
                "SELECT id, name FROM ai_providers WHERE id = ? AND organisation_id = ?",
                (provider_id, user["organisation_id"]),
            ).fetchone()
            if row is None:
                return JSONResponse({"error": "No such provider."}, status_code=404)
            _drop_provider_from_routes(store, user["organisation_id"], provider_id)
            store.conn.execute("DELETE FROM ai_models WHERE provider_id = ?", (provider_id,))
            store.conn.execute(
                "DELETE FROM ai_providers WHERE id = ? AND organisation_id = ?",
                (provider_id, user["organisation_id"]),
            )
            _audit(store, user["organisation_id"], user["user_id"], "provider_deleted", row["name"])
            store.conn.commit()
        return {"ok": True}

    @app.post("/api/admin/providers/{provider_id}/fallback")
    async def set_fallback(provider_id: int, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_ai_providers")
        if denied:
            return denied
        body = await request.json()
        fallback_id = body.get("fallback_provider_id")
        with store._lock:
            store.conn.execute(
                """UPDATE ai_providers SET fallback_provider_id = ?
                   WHERE id = ? AND organisation_id = ?""",
                (fallback_id, provider_id, user["organisation_id"]),
            )
            _audit(store, user["organisation_id"], user["user_id"], "provider_fallback_set", str(provider_id))
            store.conn.commit()
        return {"ok": True}

    @app.put("/api/admin/routes/{agent_key}")
    async def set_route(agent_key: str, request: Request):
        user, error = _require_user(store, request)
        if error:
            return error
        denied = _need(store, user, "manage_ai_providers")
        if denied:
            return denied
        body = await request.json()
        update_route = any(
            key in body
            for key in ("provider_ids", "provider_id", "models", "model_ids", "model_id", "fallback_provider_id")
        )
        name = None
        if "display_name" in body:
            from ondemand.workspace import _clean_agent_name
            try:
                name = _clean_agent_name(body.get("display_name"))
            except ValueError as invalid:
                return JSONResponse({"error": str(invalid)}, status_code=400)
        provider_ids = _route_provider_ids(body) if update_route else []
        model_choices = _route_models(body) if update_route else []
        with store._lock:
            if update_route:
                for provider_id in provider_ids:
                    found = store.conn.execute(
                        "SELECT id FROM ai_providers WHERE id = ? AND organisation_id = ?",
                        (provider_id, user["organisation_id"]),
                    ).fetchone()
                    if found is None:
                        return JSONResponse({"error": "No such provider."}, status_code=404)
                primary = provider_ids[0] if provider_ids else None
                fallback = provider_ids[1] if len(provider_ids) > 1 else body.get("fallback_provider_id")
                primary_model = model_choices[0]["id"] if model_choices else None
                store.conn.execute(
                    """INSERT INTO model_routes (organisation_id, agent_key, provider_id, model_id, fallback_provider_id)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(organisation_id, agent_key) DO UPDATE SET
                         provider_id = excluded.provider_id,
                         model_id = excluded.model_id,
                         fallback_provider_id = excluded.fallback_provider_id""",
                    (
                        user["organisation_id"], agent_key, primary,
                        primary_model, fallback,
                    ),
                )
                store.conn.execute(
                    "DELETE FROM model_route_providers WHERE organisation_id = ? AND agent_key = ?",
                    (user["organisation_id"], agent_key),
                )
                for position, provider_id in enumerate(provider_ids):
                    store.conn.execute(
                        """INSERT INTO model_route_providers (organisation_id, agent_key, provider_id, position)
                           VALUES (?, ?, ?, ?)""",
                        (user["organisation_id"], agent_key, provider_id, position),
                    )
                store.conn.execute(
                    "DELETE FROM model_route_models WHERE organisation_id = ? AND agent_key = ?",
                    (user["organisation_id"], agent_key),
                )
                for position, model in enumerate(model_choices):
                    store.conn.execute(
                        """INSERT INTO model_route_models (organisation_id, agent_key, model_id, provider_id, position)
                           VALUES (?, ?, ?, ?, ?)""",
                        (user["organisation_id"], agent_key, model["id"], model["provider_id"], position),
                    )
                _audit(store, user["organisation_id"], user["user_id"], "model_route_set", agent_key)
            if "display_name" in body:
                now = datetime.now(timezone.utc).isoformat()
                if name:
                    store.conn.execute(
                        """INSERT INTO agent_names (organisation_id, agent_key, display_name, updated_at)
                           VALUES (?, ?, ?, ?)
                           ON CONFLICT(organisation_id, agent_key) DO UPDATE SET
                             display_name = excluded.display_name, updated_at = excluded.updated_at""",
                        (user["organisation_id"], agent_key, name, now),
                    )
                else:
                    store.conn.execute(
                        "DELETE FROM agent_names WHERE organisation_id = ? AND agent_key = ?",
                        (user["organisation_id"], agent_key),
                    )
                _audit(store, user["organisation_id"], user["user_id"], "agent_names_set", agent_key, name)
            store.conn.commit()
        return {"ok": True, "provider_ids": provider_ids, "model_ids": [model["id"] for model in model_choices]}

    @app.get("/api/admin/routes/resolve")
    def resolve_route(request: Request, agent_key: str = "qa"):
        user, error = _require_user(store, request)
        if error:
            return error
        with store._lock:
            try:
                chosen = resolve_byollm(store.conn, user["organisation_id"], agent_key, user["user_id"])
            except ProviderError as exc:
                return JSONResponse({"error": str(exc), "billing_source": "byollm"}, status_code=400)
        chosen.pop("credential_id", None)
        return chosen


def _route_models(body: dict) -> list[dict]:
    raw = body.get("models")
    if raw is None and body.get("model_ids") is not None:
        raw = body.get("model_ids")
    if raw is None and body.get("model_id") not in (None, ""):
        raw = [body.get("model_id")]
    models = []
    seen = set()
    for item in raw or []:
        provider_id = None
        if isinstance(item, dict):
            model_id = str(item.get("id") or item.get("model_id") or "").strip()
            try:
                provider_id = int(item["provider_id"]) if item.get("provider_id") not in (None, "") else None
            except (TypeError, ValueError):
                provider_id = None
        else:
            model_id = str(item or "").strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        models.append({"id": model_id, "provider_id": provider_id})
    return models


def _route_provider_ids(body: dict) -> list[int]:
    raw = body.get("provider_ids")
    if raw is None and body.get("provider_id") not in (None, ""):
        raw = [body.get("provider_id")]
        if body.get("fallback_provider_id") not in (None, ""):
            raw.append(body.get("fallback_provider_id"))
    ids = []
    for item in raw or []:
        try:
            provider_id = int(item)
        except (TypeError, ValueError):
            continue
        if provider_id and provider_id not in ids:
            ids.append(provider_id)
    return ids


def _drop_provider_from_routes(store, organisation_id: int, provider_id: int) -> None:
    affected = {
        row["agent_key"]
        for row in store.conn.execute(
            """SELECT agent_key FROM model_route_providers
               WHERE organisation_id = ? AND provider_id = ?""",
            (organisation_id, provider_id),
        ).fetchall()
    }
    for row in store.conn.execute(
        """SELECT agent_key FROM model_routes
           WHERE organisation_id = ? AND (provider_id = ? OR fallback_provider_id = ?)""",
        (organisation_id, provider_id, provider_id),
    ).fetchall():
        affected.add(row["agent_key"])
    for row in store.conn.execute(
        """SELECT DISTINCT agent_key FROM model_route_models
           WHERE organisation_id = ? AND provider_id = ?""",
        (organisation_id, provider_id),
    ).fetchall():
        affected.add(row["agent_key"])
    store.conn.execute(
        "DELETE FROM model_route_providers WHERE organisation_id = ? AND provider_id = ?",
        (organisation_id, provider_id),
    )
    store.conn.execute(
        "DELETE FROM model_route_models WHERE organisation_id = ? AND provider_id = ?",
        (organisation_id, provider_id),
    )
    for agent_key in affected:
        remaining = [
            row["provider_id"]
            for row in store.conn.execute(
                """SELECT provider_id FROM model_route_providers
                   WHERE organisation_id = ? AND agent_key = ?
                   ORDER BY position, provider_id""",
                (organisation_id, agent_key),
            ).fetchall()
        ]
        store.conn.execute(
            "DELETE FROM model_route_providers WHERE organisation_id = ? AND agent_key = ?",
            (organisation_id, agent_key),
        )
        for position, remaining_id in enumerate(remaining):
            store.conn.execute(
                """INSERT INTO model_route_providers (organisation_id, agent_key, provider_id, position)
                   VALUES (?, ?, ?, ?)""",
                (organisation_id, agent_key, remaining_id, position),
            )
        remaining_models = [
            row["model_id"]
            for row in store.conn.execute(
                """SELECT model_id FROM model_route_models
                   WHERE organisation_id = ? AND agent_key = ?
                   ORDER BY position, model_id""",
                (organisation_id, agent_key),
            ).fetchall()
        ]
        store.conn.execute(
            """UPDATE model_routes
               SET provider_id = ?, fallback_provider_id = ?, model_id = ?
               WHERE organisation_id = ? AND agent_key = ?""",
            (
                remaining[0] if remaining else None,
                remaining[1] if len(remaining) > 1 else None,
                remaining_models[0] if remaining_models else None,
                organisation_id,
                agent_key,
            ),
        )


def _ensure_routes(store, organisation_id: int) -> None:
    for agent_key, _purpose in AGENT_ROUTES:
        store.conn.execute(
            """INSERT OR IGNORE INTO model_routes (organisation_id, agent_key)
               VALUES (?, ?)""",
            (organisation_id, agent_key),
        )
    store.conn.commit()


def _update_provider_flag(store, request: Request, provider_id: int, action: str):
    user, error = _require_user(store, request)
    if error:
        return error
    denied = _need(store, user, "manage_ai_providers")
    if denied:
        return denied
    with store._lock:
        row = store.conn.execute(
            "SELECT id, name FROM ai_providers WHERE id = ? AND organisation_id = ?",
            (provider_id, user["organisation_id"]),
        ).fetchone()
        if row is None:
            return JSONResponse({"error": "No such provider."}, status_code=404)
        if action == "default":
            store.conn.execute(
                "UPDATE ai_providers SET is_default = 0 WHERE organisation_id = ?",
                (user["organisation_id"],),
            )
            store.conn.execute("UPDATE ai_providers SET is_default = 1, enabled = 1 WHERE id = ?", (provider_id,))
        elif action == "disable":
            store.conn.execute("UPDATE ai_providers SET enabled = 0, is_default = 0 WHERE id = ?", (provider_id,))
            _drop_provider_from_routes(store, user["organisation_id"], provider_id)
        else:
            store.conn.execute("UPDATE ai_providers SET enabled = 1 WHERE id = ?", (provider_id,))
        _audit(store, user["organisation_id"], user["user_id"], f"provider_{action}", row["name"])
        store.conn.commit()
    return {"ok": True}


def _providers_body() -> str:
    return """
    <header class="top"><div><p class="kicker">FORGE Admin control centre</p><h1>AI providers</h1></div>
    </header>
    <p class="muted">Customer keys are encrypted when saved. FORGE does not use its own key when a customer provider is configured. Estimated cost is not a bill.</p>
    <form id="provider" class="filters" novalidate>
      <h2 id="provider-form-title">Add LLM</h2>
      <div id="provider-rows"></div>
      <p class="muted">The API key is encrypted when it is saved. The page shows Encrypted and a fingerprint. The key itself is never shown again.</p>
      <p id="provider-error" class="form-error" hidden></p>
      <button type="submit" id="save-providers" disabled>Add provider</button>
      <button type="button" class="text-action" id="cancel-provider-edit" hidden>Cancel</button>
    </form>
    <p id="status" class="muted">Loading providers…</p>
    <section><h2>Providers</h2>
      <table><thead><tr><th>Name</th><th>Kind</th><th>Encrypted key</th><th>Status</th><th></th></tr></thead><tbody id="providers"></tbody></table>
    </section>
    <section><h2>Agents</h2>
      <p class="muted">Each agent uses the default LLM and planet name until you save a different name, provider, or model. The name is only a label. The provider and model choose which LLM performs that task.</p>
      <table class="route-table"><thead><tr><th>Task</th><th>Agent name</th><th>Providers</th><th>Model</th></tr></thead><tbody id="routes"></tbody></table>
    </section>
    <section><h2>BYOLLM usage</h2>
      <p id="usage" class="muted"></p>
      <div id="usage-graph" class="usage-graph"></div>
    </section>
    """


def _providers_script() -> str:
    return """
    const kindOptions = `
      <option value="openai">OpenAI</option>
      <option value="anthropic">Anthropic</option>
      <option value="gemini">Google Gemini</option>
      <option value="openai_compatible">OpenAI-compatible</option>
      <option value="local">Local endpoint</option>`;
    function providerRows() {
      return [...document.querySelectorAll('.provider-row')];
    }
    let providerState = [];
    let savedRoutes = {};
    let editingProvider = null;
    const pencilIcon = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M4 20h4l10.5-10.5-4-4L4 16v4z"/><path d="m13.5 6.5 4 4"/></svg>';
    const trashIcon = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M9 3h6l1 2h4v2H4V5h4l1-2zm1 6h2v9h-2V9zm4 0h2v9h-2V9zM7 9h2v9H7V9zM6 21h12a1 1 0 0 0 1-1V8H5v12a1 1 0 0 0 1 1z"/></svg>';
    const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[char]));
    function addProviderRow() {
      const rows = document.getElementById('provider-rows');
      rows.insertAdjacentHTML('beforeend', `
        <div class="provider-row filters">
          <label>Kind <select name="kind">${kindOptions}</select></label>
          <label>Name <input name="name" autocomplete="off" required></label>
          <label>Base URL <input name="base_url" placeholder="Optional" autocomplete="off"></label>
          <label>API key <input name="api_key" type="password" autocomplete="new-password" ${editingProvider ? '' : 'required'}></label>
        </div>`);
      syncAddProvider();
    }
    function syncAddProvider() {
      const ready = providerRows().length > 0 && providerRows().every((row) => {
        const named = (row.querySelector('[name=name]').value || '').trim();
        const keyed = (row.querySelector('[name=api_key]').value || '').trim();
        return named && (editingProvider || keyed);
      });
      document.getElementById('save-providers').disabled = !ready;
    }
    async function load() {
      const response = await fetch('/api/admin/providers');
      if (response.status === 401) { window.location = '/admin'; return; }
      const data = await response.json();
      const status = document.getElementById('status');
      if (!response.ok) { status.textContent = data.error || 'Providers could not be loaded.'; return; }
      document.getElementById('providers').innerHTML = data.providers.map((item) => {
        const locked = item.enabled ? '' : 'disabled';
        const tip = item.enabled ? '' : ' data-tip="Enable this provider first"';
        return `
        <tr>
          <td>${escapeHtml(item.name)}${item.is_default ? ' · default' : ''}</td>
          <td>${escapeHtml(item.kind)}</td>
          <td>${item.fingerprint ? `Encrypted · ${escapeHtml(item.fingerprint)}` : 'Not stored'}</td>
          <td>${item.enabled ? 'enabled' : 'disabled'}${item.last_error ? ' · ' + escapeHtml(item.last_error) : ''}</td>
          <td>
            <div class="row-actions">
              <span class="tip"${tip}><button type="button" class="text-action" data-validate="${item.id}" ${locked}>Validate</button></span>
              <span class="tip"${tip}><button type="button" class="text-action" data-default="${item.id}" ${locked || item.is_default ? 'disabled' : ''}>Make default</button></span>
              ${item.enabled
                ? `<button type="button" class="text-action" data-disable="${item.id}">Disable</button>`
                : `<button type="button" class="text-action" data-enable="${item.id}">Enable</button>`}
              <button type="button" class="icon-action edit" data-edit="${item.id}" aria-label="Edit ${escapeHtml(item.name)}" title="Edit ${escapeHtml(item.name)}">${pencilIcon}</button>
              <button type="button" class="icon-action" data-delete="${item.id}" aria-label="Delete ${escapeHtml(item.name)}" title="Delete ${escapeHtml(item.name)}">${trashIcon}</button>
            </div>
          </td>
        </tr>`;
      }).join('') || '<tr><td colspan="5">No providers yet.</td></tr>';
      providerState = data.providers;
      const enabledProviders = data.providers.filter((item) => item.enabled);
      const enabledIds = new Set(enabledProviders.map((item) => String(item.id)));
      document.getElementById('routes').innerHTML = data.routes.map((route) => {
        const selected = (route.provider_ids || []).map(String).filter((id) => enabledIds.has(id));
        const selectedSet = new Set(selected);
        const selectedLabels = enabledProviders
          .filter((item) => selectedSet.has(String(item.id)))
          .map((item) => `${item.name} · ${item.kind}`);
        const summary = selectedLabels.length ? selectedLabels.join(', ') : 'Select providers';
        const picks = enabledProviders.length
          ? `<div class="multi-select" data-route-select="${escapeHtml(route.agent_key)}">
              <button type="button" class="multi-select-toggle" data-route-toggle="${escapeHtml(route.agent_key)}">${escapeHtml(summary)}</button>
              <div class="multi-select-menu" hidden>
                ${enabledProviders.map((item) => `
                  <label><input type="checkbox" data-route-provider="${escapeHtml(route.agent_key)}" value="${item.id}" ${selectedSet.has(String(item.id)) ? 'checked' : ''}>
                  ${escapeHtml(item.name)} · ${escapeHtml(item.kind)}</label>`).join('')}
              </div>
            </div>`
          : `<p class="muted">${data.providers.length ? 'Enable an LLM first.' : 'Add an LLM first.'}</p>`;
        const source = route.llm_source === 'default' ? 'Default LLM' : (route.llm_source === 'route' ? 'Saved route' : 'LLM not set');
        return `<tr>
          <td>${escapeHtml(route.display_name || route.planet_name || route.agent_key)}<br><small>${escapeHtml(route.agent_key)} · ${escapeHtml(source)}</small></td>
          <td><input data-route-name="${escapeHtml(route.agent_key)}" maxlength="40" placeholder="${escapeHtml(route.planet_name || '')}" value="${escapeHtml(route.custom_name || '')}"></td>
          <td>${picks}</td>
          <td><div class="route-model">
              <div data-route-model="${escapeHtml(route.agent_key)}"></div>
              <span class="tip" data-tip="Change a name, provider, or model first">
                <button type="button" data-save-route="${escapeHtml(route.agent_key)}" disabled>Save</button>
              </span>
            </div></td>
        </tr>`;
      }).join('');
      savedRoutes = {};
      data.routes.forEach((route) => {
        fillModelSelect(route.agent_key, route.model_ids || (route.model_id ? [route.model_id] : []));
        savedRoutes[route.agent_key] = routeSnapshot(route.agent_key);
        syncRouteSave(route.agent_key);
      });
      const usage = data.usage;
      document.getElementById('usage').textContent = usage.calls
        ? `${usage.calls} BYOLLM calls · ${usage.input_tokens + usage.output_tokens} tokens · estimated cost ${usage.estimated_cost}`
        : 'No BYOLLM usage recorded yet.';
      renderUsageGraph(usage.providers || []);
      status.hidden = true;
    }
    document.getElementById('provider').addEventListener('input', syncAddProvider);
    document.getElementById('provider').addEventListener('submit', async (event) => {
      event.preventDefault();
      if (document.getElementById('save-providers').disabled) return;
      const error = document.getElementById('provider-error');
      error.hidden = true;
      const rows = providerRows();
      const payloads = rows.map((row) => ({
        kind: row.querySelector('[name=kind]').value,
        name: row.querySelector('[name=name]').value.trim(),
        base_url: row.querySelector('[name=base_url]').value.trim(),
        api_key: row.querySelector('[name=api_key]').value,
      }));
      if (payloads.some((item) => !item.name || (!editingProvider && !item.api_key))) {
        error.hidden = false;
        error.textContent = editingProvider ? 'Enter a name for this LLM.' : 'Enter a name and API key for each LLM.';
        return;
      }
      if (editingProvider) {
        const payload = payloads[0];
        const response = await fetch('/api/admin/providers/' + editingProvider, {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(payload),
        });
        const data = await response.json();
        if (!response.ok) {
          error.hidden = false;
          error.textContent = data.error || 'Provider could not be saved.';
          return;
        }
        resetProviderForm();
        load();
        return;
      }
      for (const payload of payloads) {
        const response = await fetch('/api/admin/providers', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(payload),
        });
        const data = await response.json();
        if (!response.ok) {
          error.hidden = false;
          error.textContent = data.error || 'Provider could not be saved.';
          load();
          return;
        }
      }
      resetProviderForm();
      load();
    });
    function resetProviderForm() {
      editingProvider = null;
      document.getElementById('provider-form-title').textContent = 'Add LLM';
      document.getElementById('save-providers').textContent = 'Add provider';
      document.getElementById('cancel-provider-edit').hidden = true;
      document.getElementById('provider-rows').innerHTML = '';
      addProviderRow();
    }
    function startProviderEdit(item) {
      editingProvider = item.id;
      document.getElementById('provider-form-title').textContent = 'Edit LLM';
      document.getElementById('save-providers').textContent = 'Save provider';
      document.getElementById('cancel-provider-edit').hidden = false;
      document.getElementById('provider-rows').innerHTML = '';
      addProviderRow();
      const row = providerRows()[0];
      row.querySelector('[name=kind]').value = item.kind;
      row.querySelector('[name=name]').value = item.name || '';
      row.querySelector('[name=base_url]').value = item.base_url || '';
      row.querySelector('[name=api_key]').value = '';
      syncAddProvider();
      document.getElementById('provider').scrollIntoView({behavior: 'smooth', block: 'start'});
      row.querySelector('[name=api_key]').focus();
    }
    function fillModelSelect(agent, current) {
      const host = document.querySelector(`[data-route-model="${agent}"]`);
      if (!host) return;
      const selectedIds = [...document.querySelectorAll(`[data-route-provider="${agent}"]:checked`)].map((item) => Number(item.value));
      const selected = providerState.filter((item) => selectedIds.includes(item.id) && item.enabled);
      const many = selected.length > 1;
      const chosen = new Set((Array.isArray(current) ? current : [current]).filter(Boolean).map(String));
      const options = [];
      const seen = new Set();
      selected.forEach((provider) => {
        (provider.models || []).forEach((model) => {
          if (seen.has(model.id)) return;
          seen.add(model.id);
          options.push({
            value: model.id,
            providerId: provider.id,
            label: many ? `${model.label} · ${provider.name}` : model.label,
          });
        });
      });
      [...chosen].forEach((modelId) => {
        if (!seen.has(modelId) && selected.length) {
          options.unshift({value: modelId, providerId: '', label: modelId});
          seen.add(modelId);
        }
      });
      if (!selected.length) {
        host.innerHTML = '<p class="muted">Select a provider first</p>';
        return;
      }
      const selectedLabels = options.filter((item) => chosen.has(item.value)).map((item) => item.label);
      const summary = selectedLabels.length ? selectedLabels.join(', ') : 'Select models';
      host.innerHTML = `<div class="multi-select" data-route-model-select="${escapeHtml(agent)}">
        <button type="button" class="multi-select-toggle" data-route-toggle="${escapeHtml(agent)}" title="${escapeHtml(summary)}">${escapeHtml(summary)}</button>
        <div class="multi-select-menu" hidden>
          ${options.map((item) => `
            <label><input type="checkbox" data-route-model-pick="${escapeHtml(agent)}" data-provider-id="${escapeHtml(item.providerId)}" value="${escapeHtml(item.value)}" ${chosen.has(item.value) ? 'checked' : ''}>
            ${escapeHtml(item.label)}</label>`).join('')}
        </div>
      </div>`;
    }
    function routeSnapshot(agent) {
      const providerIds = [...document.querySelectorAll(`[data-route-provider="${agent}"]:checked`)]
        .map((item) => Number(item.value))
        .sort((left, right) => left - right);
      const modelIds = [...document.querySelectorAll(`[data-route-model-pick="${agent}"]:checked`)]
        .map((item) => item.value)
        .sort();
      const nameField = document.querySelector(`[data-route-name="${agent}"]`);
      return {
        provider_ids: providerIds,
        model_ids: modelIds,
        display_name: nameField ? nameField.value.trim() : '',
      };
    }
    function syncRouteSave(agent) {
      const button = document.querySelector(`[data-save-route="${agent}"]`);
      if (!button) return;
      const saved = savedRoutes[agent] || {provider_ids: [], model_ids: [], display_name: ''};
      const current = routeSnapshot(agent);
      const changed = saved.provider_ids.join(',') !== current.provider_ids.join(',')
        || (saved.model_ids || []).join(',') !== current.model_ids.join(',')
        || (saved.display_name || '') !== (current.display_name || '');
      button.disabled = !changed;
      const tip = button.closest('.tip');
      if (!tip) return;
      if (changed) tip.removeAttribute('data-tip');
      else tip.setAttribute('data-tip', 'Change a name, provider, or model first');
    }
    function moduleLabel(value) {
      const labels = {
        requirements: 'Requirements',
        planning: 'Planning',
        development: 'Development',
        review: 'Review',
        qa: 'QA',
        reporting: 'Reporting',
        unassigned: 'Unassigned',
      };
      return labels[value] || String(value || 'Unassigned');
    }
    function renderUsageGraph(providers) {
      const host = document.getElementById('usage-graph');
      if (!providers.length) {
        host.innerHTML = '<p class="muted">Add an LLM first.</p>';
        return;
      }
      const maxTokens = Math.max(...providers.map((item) => item.tokens || 0), 0);
      host.innerHTML = providers.map((item) => {
        const tokens = item.tokens || 0;
        const share = maxTokens ? Math.round((tokens / maxTokens) * 100) : 0;
        const level = !tokens ? 'none' : share >= 67 ? 'high' : share >= 34 ? 'mid' : 'low';
        const modules = (item.modules || []).map((module) =>
          `<div>${escapeHtml(moduleLabel(module.agent_key))}: ${escapeHtml(module.calls)} calls · ${escapeHtml(module.tokens)} tokens</div>`
        ).join('');
        const top = item.top_module
          ? `${moduleLabel(item.top_module)} used ${item.name} the most`
          : `No module has used ${item.name} yet`;
        return `<div class="usage-row">
          <div class="usage-label">${escapeHtml(item.name)} · ${escapeHtml(item.kind)}</div>
          <div class="usage-track">
            <div class="usage-fill ${level}" style="width:${share}%"></div>
          </div>
          <div class="usage-value">${tokens} tokens</div>
          <div class="usage-tip">
            <strong>${escapeHtml(item.name)} · ${escapeHtml(item.kind)}</strong>
            <div>${escapeHtml(top)}</div>
            ${modules}
          </div>
        </div>`;
      }).join('');
    }
    function routeSummary(agent) {
      const labels = [...document.querySelectorAll(`[data-route-provider="${agent}"]:checked`)].map((item) =>
        item.parentElement.textContent.trim()
      );
      return labels.length ? labels.join(', ') : 'Select providers';
    }
    function closeRouteMenus() {
      document.querySelectorAll('.multi-select').forEach((item) => item.classList.remove('open'));
      document.querySelectorAll('.multi-select-menu').forEach((menu) => {
        menu.hidden = true;
        menu.style.left = '';
        menu.style.top = '';
        menu.style.width = '';
      });
    }
    function placeRouteMenu(toggle, menu) {
      const rect = toggle.getBoundingClientRect();
      menu.style.left = `${rect.left}px`;
      menu.style.top = `${rect.bottom + 4}px`;
      menu.style.width = `${rect.width}px`;
    }
    document.body.addEventListener('click', async (event) => {
      const button = event.target.closest('button');
      if (!button) {
        if (!event.target.closest('.multi-select')) closeRouteMenus();
        return;
      }
      if (button.dataset.routeToggle) {
        const menu = button.parentElement.querySelector('.multi-select-menu');
        const open = menu.hidden;
        closeRouteMenus();
        if (open) {
          menu.hidden = false;
          button.parentElement.classList.add('open');
          placeRouteMenu(button, menu);
        }
        return;
      }
      if (button.dataset.edit) {
        const item = providerState.find((row) => String(row.id) === String(button.dataset.edit));
        if (item) startProviderEdit(item);
        return;
      }
      if (button.id === 'cancel-provider-edit') {
        resetProviderForm();
        return;
      }
      if (button.dataset.delete) {
        const confirmed = await askPageConfirm('Delete provider', 'Delete this provider?', 'Delete');
        if (!confirmed) return;
        const response = await fetch(`/api/admin/providers/${button.dataset.delete}/delete`, {method: 'POST'});
        const data = await response.json();
        if (!response.ok) await showPageNotice('AI providers', data.error || 'Provider could not be deleted.');
        if (String(editingProvider) === String(button.dataset.delete)) resetProviderForm();
        load();
        return;
      }
      if (button.dataset.disable || button.dataset.enable) {
        const enable = Boolean(button.dataset.enable);
        const confirmed = await askPageConfirm(
          enable ? 'Enable provider' : 'Disable provider',
          enable ? 'Enable this provider?' : 'Disable this provider?',
          enable ? 'Enable' : 'Disable',
        );
        if (!confirmed) return;
        const id = button.dataset.enable || button.dataset.disable;
        await fetch(`/api/admin/providers/${id}/${enable ? 'enable' : 'disable'}`, {method: 'POST'});
        load();
        return;
      }
      if (button.dataset.validate) {
        if (button.disabled) return;
        const response = await fetch(`/api/admin/providers/${button.dataset.validate}/validate`, {method: 'POST'});
        const data = await response.json();
        if (!response.ok) await showPageNotice('Validation failed', data.error || 'Validation failed.');
        else await showPageNotice('Validation', 'The provider was validated.');
        load();
        return;
      }
      if (button.dataset.default) {
        if (button.disabled) return;
        await fetch(`/api/admin/providers/${button.dataset.default}/default`, {method: 'POST'});
        load();
        return;
      }
      if (button.dataset.saveRoute) {
        if (button.disabled) return;
        const agent = button.dataset.saveRoute;
        const providerIds = [...document.querySelectorAll(`[data-route-provider="${agent}"]:checked`)]
          .map((item) => Number(item.value));
        const models = [...document.querySelectorAll(`[data-route-model-pick="${agent}"]:checked`)].map((item) => ({
          id: item.value,
          provider_id: item.dataset.providerId ? Number(item.dataset.providerId) : null,
        }));
        await fetch(`/api/admin/routes/${agent}`, {
          method: 'PUT', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({
            provider_ids: providerIds,
            models,
            model_ids: models.map((item) => item.id),
            model_id: models[0] ? models[0].id : null,
            display_name: (document.querySelector(`[data-route-name="${agent}"]`) || {}).value || '',
          }),
        });
        load();
      }
    });
    document.body.addEventListener('input', (event) => {
      const nameField = event.target.closest('[data-route-name]');
      if (nameField) syncRouteSave(nameField.dataset.routeName);
    });
    document.body.addEventListener('change', async (event) => {
      const routePick = event.target.closest('[data-route-provider]');
      if (routePick) {
        const agent = routePick.dataset.routeProvider;
        const toggle = document.querySelector(`[data-route-toggle="${agent}"]`);
        if (toggle) toggle.textContent = routeSummary(agent);
        const currentModels = [...document.querySelectorAll(`[data-route-model-pick="${agent}"]:checked`)].map((item) => item.value);
        fillModelSelect(agent, currentModels);
        syncRouteSave(agent);
        return;
      }
      const routeModel = event.target.closest('[data-route-model-pick]');
      if (routeModel) {
        const agent = routeModel.dataset.routeModelPick;
        const toggle = document.querySelector(`[data-route-model-select="${agent}"] .multi-select-toggle`);
        const labels = [...document.querySelectorAll(`[data-route-model-pick="${agent}"]:checked`)].map((item) =>
          item.parentElement.textContent.trim()
        );
        if (toggle) {
          toggle.textContent = labels.length ? labels.join(', ') : 'Select models';
          toggle.title = toggle.textContent;
        }
        syncRouteSave(agent);
        return;
      }
    });
    window.addEventListener('scroll', closeRouteMenus);
    addProviderRow();
    load();
    """
