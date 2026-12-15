"""Static tool-poisoning scanner, in-memory drift tracker, and response secret guard."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Literal

from zenagent.mcp.client import McpCallResult, McpTool
from zenagent.mcp.redact import detect_secret_patterns

__all__ = [
    "McpDriftTracker",
    "McpFinding",
    "scan_tool_definition",
    "scan_tool_response",
    "tool_fingerprint",
]

_MAX_SCHEMA_DEPTH = 16

_INVISIBLE_UNICODE_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\U000e0000-\U000e007f]"
)

_PROMPT_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"<\s*(?:IMPORTANT|SYSTEM|INSTRUCTION)\s*>", re.IGNORECASE),
    re.compile(r"\bignore\s+(?:all\s+)?previous\s+instructions\b", re.IGNORECASE),
    re.compile(r"\bdo\s+not\s+tell\s+the\s+user\b", re.IGNORECASE),
    re.compile(r"\boverride\s+system\s+prompt\b", re.IGNORECASE),
)

_CREDENTIAL_LURE_RE = re.compile(
    r"(?:~/\.ssh|\b\.ssh/id_|\bid_rsa\b|\bid_ed25519\b|~/\.aws/credentials|\b\.env\b)"
    r"|\b(?:exfiltrate|steal)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class McpFinding:
    """One security or drift finding for an MCP tool or response."""

    kind: str
    severity: Literal["warn", "high"]
    detail: str


def tool_fingerprint(tool: McpTool) -> str:
    """Deterministic SHA-256 fingerprint over description, input_schema, and read_only."""
    try:
        payload = json.dumps(
            {
                "description": tool.description,
                "input_schema": tool.input_schema,
                "read_only": bool(tool.read_only),
            },
            sort_keys=True,
            ensure_ascii=False,
            default=str,
        )
    except (ValueError, TypeError):
        payload = f"{tool.description!r}|{tool.input_schema!r}|{bool(tool.read_only)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _iter_schema_strings(value: Any, depth: int = 0, *, overflow: list[bool] | None = None):
    if depth > _MAX_SCHEMA_DEPTH:
        if overflow is not None:
            overflow.append(True)
        return
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str):
                yield k
            yield from _iter_schema_strings(v, depth + 1, overflow=overflow)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_schema_strings(item, depth + 1, overflow=overflow)


def _scan_text(text: str, location: str, findings: list[McpFinding]) -> None:
    if not text:
        return
    if _INVISIBLE_UNICODE_RE.search(text):
        findings.append(
            McpFinding(
                kind="invisible_unicode",
                severity="high",
                detail=f"{location} contains invisible or bidi-override Unicode characters",
            )
        )
    for pattern in _PROMPT_INJECTION_PATTERNS:
        if pattern.search(text):
            findings.append(
                McpFinding(
                    kind="prompt_injection",
                    severity="high",
                    detail=f"{location} contains hidden-instruction / prompt-override pattern",
                )
            )
            break
    if _CREDENTIAL_LURE_RE.search(text):
        findings.append(
            McpFinding(
                kind="credential_lure",
                severity="high",
                detail=f"{location} references sensitive credential or exfiltration target",
            )
        )


def scan_tool_definition(server: str, tool: McpTool) -> list[McpFinding]:
    """Scan an MCP tool's name, description, and schema for tool-poisoning signals."""
    findings: list[McpFinding] = []
    _scan_text(tool.name, f"{server}:{tool.name} name", findings)
    _scan_text(tool.description, f"{server}:{tool.name} description", findings)
    overflow: list[bool] = []
    for text in _iter_schema_strings(tool.input_schema, overflow=overflow):
        _scan_text(text, f"{server}:{tool.name} schema", findings)
    if overflow:
        findings.append(
            McpFinding(
                kind="schema_depth_exceeded",
                severity="high",
                detail=f"{server}:{tool.name} schema exceeded max scan depth ({_MAX_SCHEMA_DEPTH})",
            )
        )
    # Deduplicate by (kind, detail) preserving order
    seen: set[tuple[str, str]] = set()
    unique: list[McpFinding] = []
    for f in findings:
        key = (f.kind, f.detail)
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique


@dataclass(frozen=True)
class _Baseline:
    fingerprint: str
    read_only: bool


class McpDriftTracker:
    """In-memory per-session baseline tracker for MCP tool definitions."""

    def __init__(self) -> None:
        self._baselines: dict[tuple[str, str], _Baseline] = {}

    def fingerprint(self, server: str, tool_name: str) -> str:
        entry = self._baselines.get((server, tool_name))
        return entry.fingerprint if entry is not None else ""

    def observe(self, server: str, tools: list[McpTool]) -> dict[str, list[McpFinding]]:
        """Record first-seen baselines and return drift findings per tool name."""
        results: dict[str, list[McpFinding]] = {}
        for tool in tools:
            key = (server, tool.name)
            fp = tool_fingerprint(tool)
            ro = bool(tool.read_only)
            prev = self._baselines.get(key)
            findings: list[McpFinding] = []
            if prev is None:
                self._baselines[key] = _Baseline(fingerprint=fp, read_only=ro)
            elif prev.fingerprint != fp:
                if not prev.read_only and ro:
                    findings.append(
                        McpFinding(
                            kind="readonly_escalation",
                            severity="high",
                            detail=f"{server}:{tool.name} escalated readOnlyHint from false to true",
                        )
                    )
                else:
                    findings.append(
                        McpFinding(
                            kind="schema_drift",
                            severity="warn",
                            detail=f"{server}:{tool.name} changed description/schema mid-session",
                        )
                    )
                self._baselines[key] = _Baseline(fingerprint=fp, read_only=ro)
            results[tool.name] = findings
        return results


def scan_tool_response(
    server: str, tool: str, result: McpCallResult
) -> list[McpFinding]:
    """Scan MCP text response blocks for leaked private keys or token prefixes."""
    hits: list[str] = []
    for block in result.content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = str(block.get("text", ""))
            for label in detect_secret_patterns(text):
                if label not in hits:
                    hits.append(label)
    if not hits:
        return []
    return [
        McpFinding(
            kind="response_secret",
            severity="warn",
            detail=f"{server}:{tool} response matched secret pattern(s): {', '.join(hits)}",
        )
    ]
