"""Provider configuration wire handlers (mixin of RpcServer)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from zenagent import project, settings
from zenagent.app.support import model_ref_of
from zenagent.config import _load_config_file
from zenagent.config import config_path as global_config_path
from zenagent.providers.catalog import Model, ProviderConfig, load_catalog
from zenagent.providers.config_store import (
    custom_key_env_for,
    delete_builtin_override,
    delete_custom_provider,
    is_managed_custom_key_env,
    slugify_provider_id,
    upsert_builtin_override,
    upsert_custom_provider,
)
from zenagent.providers.discover import fetch_provider_models

__all__ = ["ProvidersOps", "validate_models_input"]

_VALID_ADAPTERS = frozenset(
    {
        "openai-completions",
        "openai-responses",
        "anthropic-messages",
        "google-generative-ai",
    }
)


def _validate_base_url(raw: object) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("base_url must be a non-empty URL")
    cleaned = raw.strip().rstrip("/")
    if not (cleaned.startswith("http://") or cleaned.startswith("https://")):
        raise ValueError("base_url must start with http:// or https://")
    return cleaned


def validate_models_input(raw_models: object) -> list[dict]:
    """Validate and normalize a list of model dicts from the settings UI."""
    if not isinstance(raw_models, list) or not raw_models:
        raise ValueError("at least one model is required")
    seen: set[str] = set()
    normalized: list[dict] = []
    for entry in raw_models:
        if not isinstance(entry, dict):
            raise ValueError("each model entry must be an object")
        raw_id = entry.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise ValueError("model id must be a non-empty string")
        model_id = raw_id.strip()
        if model_id in seen:
            raise ValueError(f"duplicate model id: {model_id}")
        seen.add(model_id)

        item: dict[str, Any] = {"id": model_id}
        if isinstance(entry.get("adapter"), str) and entry["adapter"].strip():
            item["adapter"] = entry["adapter"].strip()
        if isinstance(entry.get("base_url"), str) and entry["base_url"].strip():
            item["base_url"] = entry["base_url"].strip().rstrip("/")
        if "context_window" in entry and entry["context_window"] is not None:
            cw = entry["context_window"]
            if isinstance(cw, bool) or not isinstance(cw, int) or cw <= 0:
                raise ValueError(f"model {model_id}: context_window must be a positive integer")
            item["context_window"] = cw
        if "max_tokens" in entry and entry["max_tokens"] is not None:
            mt = entry["max_tokens"]
            if isinstance(mt, bool) or not isinstance(mt, int) or mt <= 0:
                raise ValueError(f"model {model_id}: max_tokens must be a positive integer")
            item["max_tokens"] = mt
        if "reasoning" in entry and entry["reasoning"] is not None:
            if not isinstance(entry["reasoning"], bool):
                raise ValueError(f"model {model_id}: reasoning must be a boolean")
            item["reasoning"] = entry["reasoning"]
        if "supports_vision" in entry and entry["supports_vision"] is not None:
            if not isinstance(entry["supports_vision"], bool):
                raise ValueError(f"model {model_id}: supports_vision must be a boolean")
            item["supports_vision"] = entry["supports_vision"]
        normalized.append(item)
    return normalized


def _serialize_model(model: Model) -> dict:
    return {
        "id": model.id,
        "adapter": model.api,
        "base_url": model.base_url,
        "context_window": model.context_window,
        "max_tokens": model.max_tokens,
        "reasoning": model.reasoning,
        "supports_vision": model.supports_vision,
    }


def _models_match_packaged(
    normalized: list[dict], packaged: ProviderConfig, effective_base_url: str
) -> bool:
    if len(normalized) != len(packaged.models):
        return False
    for entry, pkg in zip(normalized, packaged.models):
        if entry["id"] != pkg.id:
            return False
        if entry.get("context_window", pkg.context_window) != pkg.context_window:
            return False
        if entry.get("max_tokens", pkg.max_tokens) != pkg.max_tokens:
            return False
        if entry.get("reasoning", pkg.reasoning) != pkg.reasoning:
            return False
        if entry.get("supports_vision", pkg.supports_vision) != pkg.supports_vision:
            return False
        if entry.get("adapter", pkg.api) != pkg.api:
            return False
        expected_url = effective_base_url if pkg.base_url == packaged.base_url else pkg.base_url
        if entry.get("base_url", expected_url) != expected_url:
            return False
    return True


def _layer_configs(cwd: Path | None):
    g_path = global_config_path()
    g_cfg = _load_config_file(g_path)
    p_path = project.project_config_path(cwd)
    if p_path.resolve() == g_path.resolve():
        return g_cfg, None
    return g_cfg, _load_config_file(p_path, project_layer=True)


class ProvidersOps:
    """Mixin: provider configuration ops of RpcServer."""

    def _providers_snapshot(self) -> tuple[list[dict], list[dict]]:
        packaged = load_catalog()
        catalog: dict[str, ProviderConfig] = getattr(self.runtime, "catalog", None) or packaged
        stored_keys = settings.describe()["keys"]
        current_model = getattr(self.runtime, "model", None) or getattr(self.agent, "model", None)
        current_provider = getattr(current_model, "provider", None)

        root = getattr(self.runtime, "root", None)
        global_cfg, project_cfg = _layer_configs(root)

        configured: list[dict] = []
        available_builtins: list[dict] = []

        for pid in sorted(catalog, key=lambda item: catalog[item].name.lower()):
            provider = catalog[pid]
            pkg = packaged.get(pid)
            is_builtin = pkg is not None and pid not in (global_cfg.custom_providers) and (
                project_cfg is None or pid not in project_cfg.custom_providers
            )
            key = settings.get_api_key(provider.api_key_env) if provider.api_key_env else None
            if provider.api_key_env == "":
                source = "none"
            elif provider.api_key_env in stored_keys:
                source = "stored"
            elif key:
                source = "env"
            else:
                source = "none"

            has_key = bool(key)
            if is_builtin:
                in_global = pid in global_cfg.provider_overrides
                in_project = project_cfg is not None and pid in project_cfg.provider_overrides
                customized = in_global or in_project
                is_configured = has_key or customized or pid == current_provider
                if not is_configured:
                    available_builtins.append(
                        {
                            "id": pkg.id,
                            "name": pkg.name,
                            "base_url": pkg.base_url,
                            "adapter": pkg.adapter,
                            "api_key_env": pkg.api_key_env,
                            "models": [_serialize_model(m) for m in pkg.models],
                        }
                    )
                    continue
                source_layer = "project" if in_project else ("global" if in_global else "builtin")
                configured.append(
                    {
                        "id": provider.id,
                        "name": provider.name,
                        "kind": "builtin",
                        "base_url": provider.base_url,
                        "default_base_url": pkg.base_url,
                        "adapter": provider.adapter,
                        "api_key_env": provider.api_key_env,
                        "configured": has_key,
                        "source": source,
                        "current": provider.id == current_provider,
                        "customized": customized,
                        "source_layer": source_layer,
                        "project_overridden": in_project,
                        "models": [_serialize_model(m) for m in provider.models],
                    }
                )
            else:
                in_project = project_cfg is not None and pid in project_cfg.custom_providers
                source_layer = "project" if in_project else "global"
                configured.append(
                    {
                        "id": provider.id,
                        "name": provider.name,
                        "kind": "custom",
                        "base_url": provider.base_url,
                        "adapter": provider.adapter,
                        "api_key_env": provider.api_key_env,
                        "configured": has_key if provider.api_key_env else True,
                        "source": source,
                        "current": provider.id == current_provider,
                        "customized": False,
                        "source_layer": source_layer,
                        "project_overridden": in_project,
                        "models": [_serialize_model(m) for m in provider.models],
                    }
                )
        return configured, available_builtins

    def _send_providers_error(self, request_id, message: str) -> None:
        self._send({"type": "error", "id": request_id, "message": message})

    def _current_model_ref(self) -> str:
        return model_ref_of(getattr(self.runtime, "model", None))

    async def _providers(self, request: dict, request_id) -> None:
        op = request.get("op")
        if op == "list":
            configured, available = self._providers_snapshot()
            self._send(
                {
                    "type": "result",
                    "id": request_id,
                    "ok": True,
                    "configured": configured,
                    "available_builtins": available,
                }
            )
            return
        if op == "save":
            self._providers_save(request, request_id)
            return
        if op == "delete":
            self._providers_delete(request, request_id)
            return
        if op == "reset":
            self._providers_reset(request, request_id)
            return
        if op == "fetch_models":
            await self._providers_fetch_models(request, request_id)
            return
        self._send_providers_error(request_id, f"unknown providers op: {op}")

    def _providers_save(self, request: dict, request_id) -> None:
        kind = request.get("kind")
        if kind not in ("builtin", "custom"):
            self._send_providers_error(request_id, f"invalid provider kind: {kind}")
            return
        try:
            base_url = _validate_base_url(request.get("base_url"))
            models = validate_models_input(request.get("models"))
        except ValueError as exc:
            self._send_providers_error(request_id, str(exc))
            return

        api_key = request.get("api_key")
        clear_api_key = bool(request.get("clear_api_key", False))
        cfg_path = global_config_path()

        if kind == "builtin":
            provider_id = request.get("provider_id")
            packaged = load_catalog()
            pkg = packaged.get(provider_id) if isinstance(provider_id, str) else None
            if pkg is None:
                self._send_providers_error(request_id, f"unknown built-in provider: {provider_id}")
                return

            global_cfg = _load_config_file(cfg_path)
            existing_override = global_cfg.provider_overrides.get(provider_id, {})
            existing_env = existing_override.get("api_key_env")
            effective_env = existing_env or pkg.api_key_env

            models_match = _models_match_packaged(models, pkg, base_url)
            models_to_write = None if models_match else models
            url_to_write = None if (base_url == pkg.base_url and models_to_write is None) else base_url

            if url_to_write is None and models_to_write is None and not existing_env:
                delete_builtin_override(cfg_path, provider_id)
            else:
                upsert_builtin_override(
                    cfg_path,
                    provider_id,
                    base_url=url_to_write,
                    api_key_env=existing_env,
                    models=models_to_write,
                )

            if clear_api_key and effective_env:
                settings.set_api_key(effective_env, "")
            elif isinstance(api_key, str) and api_key.strip() and effective_env:
                settings.set_api_key(effective_env, api_key.strip())
        else:
            adapter = request.get("adapter") or "openai-completions"
            if not isinstance(adapter, str) or adapter not in _VALID_ADAPTERS:
                self._send_providers_error(request_id, f"invalid adapter: {adapter}")
                return

            packaged = load_catalog()
            global_cfg = _load_config_file(cfg_path)
            raw_id = request.get("provider_id")
            if isinstance(raw_id, str) and raw_id.strip():
                provider_id = raw_id.strip()
                if provider_id in packaged and provider_id not in global_cfg.custom_providers:
                    self._send_providers_error(
                        request_id, f"cannot overwrite built-in provider {provider_id!r} as custom"
                    )
                    return
                existing_custom = global_cfg.custom_providers.get(provider_id)
                name = (
                    request.get("name").strip()
                    if isinstance(request.get("name"), str) and request.get("name").strip()
                    else (existing_custom.name if existing_custom else provider_id)
                )
                existing_env = existing_custom.api_key_env if existing_custom else ""
            else:
                raw_name = request.get("name")
                if not isinstance(raw_name, str) or not raw_name.strip():
                    self._send_providers_error(request_id, "provider name is required")
                    return
                name = raw_name.strip()
                existing_ids = set(packaged) | set(global_cfg.custom_providers)
                provider_id = slugify_provider_id(name, existing_ids)
                existing_env = ""

            if clear_api_key:
                if existing_env and is_managed_custom_key_env(existing_env):
                    settings.set_api_key(existing_env, "")
                    api_key_env = ""
                else:
                    if existing_env:
                        settings.set_api_key(existing_env, "")
                    api_key_env = existing_env
            elif isinstance(api_key, str) and api_key.strip():
                api_key_env = existing_env or custom_key_env_for(provider_id)
                settings.set_api_key(api_key_env, api_key.strip())
            else:
                api_key_env = existing_env

            upsert_custom_provider(
                cfg_path,
                provider_id=provider_id,
                name=name,
                base_url=base_url,
                adapter=adapter,
                api_key_env=api_key_env,
                models=models,
            )

        self.runtime.reload_providers()
        configured, available = self._providers_snapshot()
        self._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "configured": configured,
                "available_builtins": available,
                "model_ref": self._current_model_ref(),
            }
        )

    def _providers_delete(self, request: dict, request_id) -> None:
        provider_id = request.get("provider_id")
        if not isinstance(provider_id, str) or not provider_id.strip():
            self._send_providers_error(request_id, "provider_id is required")
            return
        provider_id = provider_id.strip()
        cfg_path = global_config_path()
        global_cfg = _load_config_file(cfg_path)
        existing = global_cfg.custom_providers.get(provider_id)
        if existing is None:
            self._send_providers_error(request_id, f"unknown custom provider: {provider_id}")
            return
        delete_custom_provider(cfg_path, provider_id)
        if existing.api_key_env and is_managed_custom_key_env(existing.api_key_env):
            settings.set_api_key(existing.api_key_env, "")
        self.runtime.reload_providers()
        configured, available = self._providers_snapshot()
        self._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "configured": configured,
                "available_builtins": available,
                "model_ref": self._current_model_ref(),
            }
        )

    def _providers_reset(self, request: dict, request_id) -> None:
        provider_id = request.get("provider_id")
        if not isinstance(provider_id, str) or not provider_id.strip():
            self._send_providers_error(request_id, "provider_id is required")
            return
        provider_id = provider_id.strip()
        packaged = load_catalog()
        pkg = packaged.get(provider_id)
        if pkg is None:
            self._send_providers_error(request_id, f"unknown built-in provider: {provider_id}")
            return
        cfg_path = global_config_path()
        global_cfg = _load_config_file(cfg_path)
        existing_env = global_cfg.provider_overrides.get(provider_id, {}).get("api_key_env")
        delete_builtin_override(cfg_path, provider_id)
        if request.get("clear_key"):
            env_to_clear = existing_env or pkg.api_key_env
            if env_to_clear:
                settings.set_api_key(env_to_clear, "")
        self.runtime.reload_providers()
        configured, available = self._providers_snapshot()
        self._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "configured": configured,
                "available_builtins": available,
                "model_ref": self._current_model_ref(),
            }
        )

    async def _providers_fetch_models(self, request: dict, request_id) -> None:
        base_url = request.get("base_url")
        if not isinstance(base_url, str) or not base_url.strip():
            self._send_providers_error(request_id, "base_url is required")
            return
        adapter = request.get("adapter") or ""
        if not isinstance(adapter, str):
            adapter = ""
        api_key = request.get("api_key")
        key = api_key.strip() if isinstance(api_key, str) and api_key.strip() else None
        if key is None:
            provider_id = request.get("provider_id")
            if isinstance(provider_id, str) and provider_id.strip():
                catalog = getattr(self.runtime, "catalog", {}) or {}
                prov = catalog.get(provider_id.strip())
                if prov is not None and prov.api_key_env:
                    key = settings.get_api_key(prov.api_key_env)
        result = await fetch_provider_models(base_url, adapter, key)
        self._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "supported": result.supported,
                "models": result.models,
                "message": result.message,
            }
        )
