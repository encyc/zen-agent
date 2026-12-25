"""Cut MCP tool prose down to what a call needs (leaf module, stdlib only).

A server's tool definition carries a manual, not a description: DingTalk's 43
tools put whole Chinese usage pages in ``description`` and again in every
property's ``description``. All of it rode into every request (measured
2026-12-25: 24,961 of zen's 32,205 prompt tokens).

This module keeps the *contract* — property names, ``type``, ``required``,
``enum``, ``default``, ``$ref`` — and shortens only the prose: descriptions to
their first sentence (hard cap), ``examples`` dropped. Nothing here mutates
its input: the live ``input_schema`` is what argument validation reads.
"""

from __future__ import annotations

import os
from typing import Any

__all__ = [
    "DESCRIPTION_LIMIT",
    "SCHEMA_DESCRIPTION_LIMIT",
    "docs_full",
    "slim_description",
    "slim_schema",
]

#: First line of a tool's own description (``[server] ...`` stays outside).
DESCRIPTION_LIMIT = 140
#: First sentence of any ``description`` inside a JSON Schema.
SCHEMA_DESCRIPTION_LIMIT = 160

#: Keys whose value is prose and gets shortened.
_PROSE_KEYS = ("description", "title")
#: Keys dropped outright: they are examples, not contract.
_DROP_KEYS = ("examples", "example")
#: One sentence ends at the first of these.
_TERMINATORS = ("。", "！", "？", ". ", "；", "; ")


def _first_sentence(text: str, limit: int) -> str:
    flat = " ".join(text.split())
    if not flat:
        return flat
    end = -1
    for mark in _TERMINATORS:
        found = flat.find(mark)
        if found != -1 and (end == -1 or found < end):
            end = found + len(mark)
    head = flat if end == -1 else flat[:end].strip()
    return head[:limit].strip()


def docs_full() -> bool:
    """``ZENAGENT_TOOL_DOCS=full``: hand the model the server's prose verbatim.

    Same knob as ``zenagent.prompts.lean``; read here too so the escape hatch
    covers MCP tools (this package may not import ``zenagent.prompts``).
    """
    raw = os.environ.get("ZENAGENT_TOOL_DOCS", "lean").strip().lower()
    return raw == "full"


def slim_description(text: str, limit: int = DESCRIPTION_LIMIT) -> str:
    """One sentence of ``text``, never more than ``limit`` characters."""
    return _first_sentence(text, limit)


def _walk(node: Any, limit: int, seen: set[int]) -> Any:
    if isinstance(node, dict):
        if id(node) in seen:  # a self-referencing schema must not recurse forever
            return {}
        seen = seen | {id(node)}
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key in _DROP_KEYS:
                continue
            if key in _PROSE_KEYS and isinstance(value, str):
                out[key] = _first_sentence(value, limit)
                continue
            out[key] = _walk(value, limit, seen)
        return out
    if isinstance(node, list):
        return [_walk(item, limit, seen) for item in node]
    return node


def slim_schema(schema: dict, limit: int = SCHEMA_DESCRIPTION_LIMIT) -> dict:
    """A copy of ``schema`` with every prose field shortened and capped."""
    walked = _walk(schema, limit, set())
    return walked if isinstance(walked, dict) else {}
