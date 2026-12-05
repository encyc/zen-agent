"""The single network seam for the web tools (tests patch these two functions)."""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
import weakref
from urllib.parse import urljoin, urlsplit

import httpx

from zenagent.http_client import async_client

__all__ = [
    "SSRFBlockedError",
    "clear_shared_clients",
    "get",
    "post",
    "timeout",
    "validate_public_url",
]

USER_AGENT = "zenagent/0.1 (+https://github.com/encyc/zen-agent)"

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_MAX_REDIRECTS = 5
_CLIENTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = (
    weakref.WeakKeyDictionary()
)


class SSRFBlockedError(ValueError):
    """Raised when a URL targets a non-public, loopback, or unsupported host."""


def _is_public_ip(raw_ip: str) -> bool:
    """Return True only when ``raw_ip`` is a globally routable unicast address."""
    try:
        addr = ipaddress.ip_address(raw_ip.split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
        addr = mapped
    return bool(addr.is_global and not addr.is_multicast and not addr.is_unspecified)


async def validate_public_url(url: str) -> str:
    """Validate that ``url`` is http(s) and resolves only to public IP addresses."""
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https"):
        raise SSRFBlockedError(f"blocked unsupported URL scheme: {parts.scheme!r}")
    host = parts.hostname
    if not host:
        raise SSRFBlockedError("blocked URL without hostname")
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        pass
    else:
        if not _is_public_ip(host):
            raise SSRFBlockedError(f"blocked non-public IP host: {host}")
        return url

    port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM
        )
    except OSError:
        return url
    for _family, _kind, _proto, _canon, sockaddr in infos:
        resolved_ip = sockaddr[0]
        if not _is_public_ip(str(resolved_ip)):
            raise SSRFBlockedError(
                f"blocked non-public address for {host}: {resolved_ip}"
            )
    return url


def timeout() -> httpx.Timeout:
    """Per-request budget; ``ZENAGENT_SEARCH_TIMEOUT`` (seconds) overrides it."""
    try:
        seconds = float(os.environ.get("ZENAGENT_SEARCH_TIMEOUT", "20"))
    except ValueError:
        seconds = 20.0
    return httpx.Timeout(seconds, connect=min(10.0, seconds))


def _client() -> httpx.AsyncClient:
    return async_client(
        timeout=timeout(), headers={"User-Agent": USER_AGENT}, follow_redirects=False
    )


def _shared_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _CLIENTS.get(loop)
    if client is None or client.is_closed:
        client = _client()
        _CLIENTS[loop] = client
    return client


def clear_shared_clients() -> None:
    """Drop cached per-loop clients (used by tests after swapping ``async_client``)."""
    _CLIENTS.clear()


async def _send_with_safe_redirects(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    max_bytes: int | None = None,
    **kwargs,
) -> httpx.Response:
    current = url
    req_kwargs = dict(kwargs)
    req_kwargs.pop("follow_redirects", None)
    for _ in range(_MAX_REDIRECTS + 1):
        await validate_public_url(current)
        if max_bytes is None:
            response = await client.request(
                method, current, follow_redirects=False, **req_kwargs
            )
            if response.status_code in _REDIRECT_STATUSES:
                location = response.headers.get("location")
                if location:
                    current = urljoin(current, location)
                    if response.status_code == 303:
                        method = "GET"
                        req_kwargs.pop("data", None)
                        req_kwargs.pop("json", None)
                    continue
            return response

        async with client.stream(
            method, current, follow_redirects=False, **req_kwargs
        ) as response:
            if response.status_code in _REDIRECT_STATUSES:
                location = response.headers.get("location")
                if location:
                    current = urljoin(current, location)
                    if response.status_code == 303:
                        method = "GET"
                        req_kwargs.pop("data", None)
                        req_kwargs.pop("json", None)
                    continue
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
    raise httpx.TooManyRedirects(f"exceeded {_MAX_REDIRECTS} redirects")


async def get(
    url: str, *, max_bytes: int | None = None, **kwargs
) -> httpx.Response:
    """GET ``url`` safely (SSRF-checked) and reuse the per-loop HTTP pool."""
    client = _shared_client()
    return await _send_with_safe_redirects(
        client, "GET", url, max_bytes=max_bytes, **kwargs
    )


async def post(url: str, **kwargs) -> httpx.Response:
    """POST ``url`` safely (SSRF-checked) and reuse the per-loop HTTP pool."""
    client = _shared_client()
    return await _send_with_safe_redirects(client, "POST", url, **kwargs)
