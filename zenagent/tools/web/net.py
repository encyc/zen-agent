"""The single network seam for the web tools (tests patch these two functions)."""

from __future__ import annotations

import os

import httpx

from zenagent.http_client import async_client

__all__ = ["get", "post", "timeout"]

USER_AGENT = "zenagent/0.1 (+https://github.com/encyc/zen-agent)"


def timeout() -> httpx.Timeout:
    """Per-request budget; ``ZENAGENT_SEARCH_TIMEOUT`` (seconds) overrides it."""
    try:
        seconds = float(os.environ.get("ZENAGENT_SEARCH_TIMEOUT", "20"))
    except ValueError:
        seconds = 20.0
    return httpx.Timeout(seconds, connect=min(10.0, seconds))


def _client() -> httpx.AsyncClient:
    return async_client(
        timeout=timeout(), headers={"User-Agent": USER_AGENT}, follow_redirects=True
    )


async def get(
    url: str, *, max_bytes: int | None = None, **kwargs
) -> httpx.Response:
    """GET ``url``; with ``max_bytes`` the body is read only up to that size.

    Without a cap httpx buffers the whole body, so fetching a large asset put
    gigabytes in memory before the tool could truncate the text. With a cap
    the body streams and the read stops at the limit: the connection is closed,
    and the returned response carries the bytes read as its content (headers
    and status preserved, so ``raise_for_status`` and ``.text`` still work).
    """
    async with _client() as client:
        if max_bytes is None:
            return await client.get(url, **kwargs)
        async with client.stream("GET", url, **kwargs) as response:
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                chunks.append(chunk)
                size += len(chunk)
                if size >= max_bytes:
                    break
            return httpx.Response(
                response.status_code,
                headers=response.headers,
                content=b"".join(chunks)[:max_bytes],
                request=response.request,
            )


async def post(url: str, **kwargs) -> httpx.Response:
    async with _client() as client:
        return await client.post(url, **kwargs)
