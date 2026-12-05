"""The model-facing tools: ``web_search`` and ``fetch``."""

from __future__ import annotations

import html
import re

import httpx

from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.prompts import tool_description
from zenagent.tools._result import text_result
from zenagent.tools.web import net
from zenagent.tools.web.providers import LABELS
from zenagent.tools.web.query import parse_query
from zenagent.tools.web.registry import default_chain
from zenagent.tools.web.types import SearchRequest

__all__ = [
    "FETCH",
    "MAX_FETCH_BYTES",
    "MAX_FETCH_CHARS",
    "MAX_RESULTS",
    "RECENCY_VALUES",
    "WEB_SEARCH",
    "format_results",
    "run_search",
]

MAX_RESULTS = 8
MAX_FETCH_CHARS = 12_000
#: Hard cap on the downloaded body. The text cut above is ~100x smaller; this
#: only bounds what the process holds while finding out how big the page is.
MAX_FETCH_BYTES = 1_000_000
#: Per-call fetch timeout bounds (seconds); the network layer's default applies
#: when the model does not ask.
MIN_FETCH_TIMEOUT_S = 1.0
MAX_FETCH_TIMEOUT_S = 45.0
RECENCY_VALUES = ("day", "week", "month", "year")

_TAG = re.compile(r"<[^>]+>")

#: Elements that are never readable content.
_DROP_ELEMENTS = re.compile(
    r"<(script|style|noscript|template|svg|iframe)[^>]*>.*?</\1>",
    re.DOTALL | re.IGNORECASE,
)
#: Preferred content containers, in priority order.
_CONTENT_BLOCKS = (
    (re.compile(r"<article[^>]*>(.*?)</article>", re.DOTALL | re.IGNORECASE), "article"),
    (re.compile(r"<main[^>]*>(.*?)</main>", re.DOTALL | re.IGNORECASE), "main"),
)
#: Page chrome removed even inside the chosen content container.
_CHROME = re.compile(
    r"<(nav|aside|footer|header)[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE
)
#: Block-level boundaries become line breaks so the text stays paragraph-shaped.
_BLOCK_BOUNDARY = re.compile(
    r"</?(?:p|div|section|article|main|li|ul|ol|tr|table|h[1-6]|br|pre|blockquote)\b[^>]*>",
    re.IGNORECASE,
)


def format_results(result) -> str:
    if not result.ok:
        return f"web search failed — {result.failure_summary}"
    lines = [f"{len(result.results)} result(s) via {LABELS.get(result.provider, result.provider)}"]
    for index, item in enumerate(result.results, start=1):
        lines.append(f"{index}. {item.title}")
        lines.append(f"   {item.url}")
        if item.snippet:
            lines.append(f"   {item.snippet}")
        if item.published:
            lines.append(f"   published: {item.published}")
    return "\n".join(lines)


async def run_search(query: str, *, limit: int = MAX_RESULTS, recency: str | None = None):
    """Chain search with the configured providers (used by tool and /search)."""
    request = SearchRequest(
        query=query, limit=limit, recency=recency, parsed=parse_query(query)
    )
    return await default_chain().search(request)


async def _web_search(tool_call_id: str, args: dict, abort, on_update=None) -> ToolResultAgent:
    query = str(args.get("query", "")).strip()
    if not query:
        return text_result("query is required", is_error=True)
    recency = args.get("recency")
    if recency not in (None, *RECENCY_VALUES):
        return text_result(f"recency must be one of {', '.join(RECENCY_VALUES)}", is_error=True)
    try:
        limit = int(args.get("limit") or MAX_RESULTS)
    except (TypeError, ValueError):
        limit = MAX_RESULTS
    result = await run_search(query, limit=max(1, min(limit, MAX_RESULTS)), recency=recency)
    return text_result(
        format_results(result),
        provider=result.provider,
        results=len(result.results),
        attempts=result.attempts,
        cached=result.cached,
        is_error=not result.ok,
    )


def _clean_fragment(fragment: str) -> str:
    """Strip chrome/tags from one content fragment, paragraph-shaped."""
    text = _CHROME.sub(" ", fragment)
    text = _BLOCK_BOUNDARY.sub("\n", text)
    text = html.unescape(_TAG.sub(" ", text))
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def readable_text(body: str) -> tuple[str, str]:
    """Extract readable text from an HTML page; returns ``(text, method)``.

    Every ``<article>``/``<main>`` block is scored by extracted length, because
    real pages often render empty placeholders or small teaser cards before the
    actual content; the longest candidate wins (on a tie ``main`` beats a
    teaser ``article``), and an empty page falls back to the whole body.
    ``method`` is reported in the result details (``article``/``main``/``body``).
    """
    cleaned = _DROP_ELEMENTS.sub(" ", body)
    candidates: list[tuple[int, int, str, str]] = []
    for pattern, name in _CONTENT_BLOCKS:
        for match in pattern.finditer(cleaned):
            text = _clean_fragment(match.group(1))
            # Tie-break: prefer <main> (usually the real container) over a
            # teaser <article> of the same size.
            tie_break = 1 if name == "main" else 0
            candidates.append((len(text), tie_break, name, text))
    if candidates:
        length, _tie_break, name, text = max(candidates, key=lambda item: (item[0], item[1]))
        if length > 0:
            return text, name
    return _clean_fragment(cleaned), "body"


def _clamp_fetch_timeout(raw) -> float | None:
    """Validate ``timeout_s``; None means "use the network layer default"."""
    if raw is None or raw == "":
        return None
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        return None
    return max(MIN_FETCH_TIMEOUT_S, min(seconds, MAX_FETCH_TIMEOUT_S))


async def _fetch(tool_call_id: str, args: dict, abort, on_update=None) -> ToolResultAgent:
    url = str(args.get("url", "")).strip()
    if not url.startswith(("http://", "https://")):
        return text_result("url must start with http:// or https://", is_error=True)
    timeout_s = _clamp_fetch_timeout(args.get("timeout_s"))
    kwargs = {} if timeout_s is None else {"timeout": timeout_s}
    try:
        response = await net.get(url, max_bytes=MAX_FETCH_BYTES, **kwargs)
        response.raise_for_status()
    except (httpx.HTTPError, OSError, UnicodeDecodeError, ValueError) as exc:
        return text_result(f"fetch failed: {exc}", is_error=True)

    content_type = response.headers.get("content-type", "")
    body = response.text
    if "html" in content_type or body.lstrip().startswith("<"):
        text, method = readable_text(body)
    else:
        text, method = body, "text"
    truncated = len(text) > MAX_FETCH_CHARS
    if truncated:
        text = text[:MAX_FETCH_CHARS] + "\n… (truncated)"
    byte_capped = len(response.content) >= MAX_FETCH_BYTES
    size_note = f"{len(response.content)} bytes"
    if byte_capped:
        size_note += ", download capped"
    header = f"fetched {url} ({response.status_code}, {size_note})"
    return text_result(
        f"{header}\n\n{text}",
        url=url,
        truncated=truncated,
        byte_capped=byte_capped,
        timeout_s=timeout_s,
        method=method,
    )


WEB_SEARCH = AgentTool(
    name="web_search",
    description=tool_description("web_search", max_results=str(MAX_RESULTS)),
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Search query."},
            "limit": {
                "type": "integer",
                "description": f"Maximum results (default {MAX_RESULTS}).",
            },
            "recency": {
                "type": "string",
                "enum": list(RECENCY_VALUES),
                "description": "Restrict to results newer than this window.",
            },
        },
        "required": ["query"],
    },
    execute=_web_search,
    approval="read",
)

FETCH = AgentTool(
    name="fetch",
    description=tool_description("fetch"),
    parameters={
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "Absolute http(s) URL."},
            "timeout_s": {
                "type": "number",
                "description": (
                    "Per-call fetch timeout in seconds (default: network layer; "
                    f"clamped to {MIN_FETCH_TIMEOUT_S:g}-{MAX_FETCH_TIMEOUT_S:g})."
                ),
            },
        },
        "required": ["url"],
    },
    execute=_fetch,
    # Not "read": fetch is the one exfiltration channel — anything any tool
    # read can leave in a URL — so it goes through the approval gate.
    approval="ask",
)
