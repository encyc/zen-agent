"""Protocol-aware upstream ``/models`` discovery helper."""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from zenagent.providers.transport import default_client

__all__ = ["FetchModelsResult", "fetch_provider_models"]

_DISCOVER_TIMEOUT_S = 10.0


@dataclass(frozen=True)
class FetchModelsResult:
    """Outcome of querying a provider's model-listing endpoint."""

    supported: bool
    models: list[str]
    message: str = ""


def _build_request(
    base_url: str, adapter: str, api_key: str | None
) -> tuple[str, dict[str, str], dict[str, str]] | None:
    root = base_url.strip().rstrip("/")
    if not root:
        return None
    if adapter in ("openai-completions", "openai-responses"):
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        return f"{root}/models", headers, {}
    if adapter == "anthropic-messages":
        url = f"{root}/models" if root.endswith("/v1") else f"{root}/v1/models"
        headers = {"anthropic-version": "2023-06-01"}
        if api_key:
            headers["x-api-key"] = api_key
        return url, headers, {}
    if adapter == "google-generative-ai":
        params = {"key": api_key} if api_key else {}
        return f"{root}/models", {}, params
    return None


def _parse_models(adapter: str, payload: object) -> list[str] | None:
    if not isinstance(payload, dict):
        return None
    if adapter == "google-generative-ai":
        raw_items = payload.get("models")
        if not isinstance(raw_items, list):
            return None
        ids = [
            item["name"].removeprefix("models/")
            for item in raw_items
            if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"]
        ]
        return sorted(set(ids))
    raw_items = payload.get("data")
    if not isinstance(raw_items, list):
        return None
    ids = [
        item["id"]
        for item in raw_items
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]
    ]
    return sorted(set(ids))


async def fetch_provider_models(
    base_url: str,
    adapter: str,
    api_key: str | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> FetchModelsResult:
    """Query ``base_url`` for available model IDs; never raises on failure."""
    spec = _build_request(base_url, adapter, api_key)
    if spec is None:
        return FetchModelsResult(
            supported=False,
            models=[],
            message="provider protocol does not support /models discovery",
        )
    url, headers, params = spec
    try:
        if client is not None:
            response = await client.get(
                url, headers=headers, params=params, timeout=_DISCOVER_TIMEOUT_S
            )
        else:
            async with default_client() as owned_client:
                response = await owned_client.get(
                    url, headers=headers, params=params, timeout=_DISCOVER_TIMEOUT_S
                )
        if response.status_code in (404, 405, 501):
            return FetchModelsResult(
                supported=False,
                models=[],
                message=f"endpoint returned HTTP {response.status_code}",
            )
        response.raise_for_status()
        models = _parse_models(adapter, response.json())
        if models is None:
            return FetchModelsResult(
                supported=False,
                models=[],
                message="unexpected /models response format",
            )
        return FetchModelsResult(supported=True, models=models, message="")
    except (httpx.HTTPError, ValueError) as exc:
        return FetchModelsResult(
            supported=False,
            models=[],
            message=str(exc) or type(exc).__name__,
        )
