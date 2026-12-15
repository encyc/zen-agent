"""Credential redaction for MCP error text.

A remote server's URL can *be* the credential (DingTalk and WeCom host the
key in the query string), and httpx error strings quote the full URL. Every
error this package authors passes through here first, so warnings, RPC
frames and session records never carry a usable key.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit

__all__ = ["detect_secret_patterns", "redact_text", "redact_url"]

_URL_RE = re.compile(r"https?://[^\s'\"<>]+")
_SECRET_PAIR_RE = re.compile(
    r"(?i)\b(key|token|access_token|secret|signature|sig)=([^&\s'\"<>]+)"
)


def redact_url(url: str) -> str:
    """Mask userinfo, every query value and any fragment."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if not parts.scheme:
        return url
    netloc = parts.netloc
    if "@" in netloc:
        netloc = "***@" + netloc.rsplit("@", 1)[1]
    query = parts.query
    if query:
        masked = []
        for item in query.split("&"):
            name, sep, _ = item.partition("=")
            masked.append(f"{name}=***" if sep else f"{item}=***")
        query = "&".join(masked)
    fragment = "***" if parts.fragment else ""
    return urlunsplit((parts.scheme, netloc, parts.path, query, fragment))


_SECRET_VALUE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("api_key_sk", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
)


def detect_secret_patterns(text: str) -> list[str]:
    """Return names of high-signal secret patterns detected in ``text``."""
    if not text:
        return []
    hits: list[str] = []
    for label, pattern in _SECRET_VALUE_PATTERNS:
        if pattern.search(text):
            hits.append(label)
    return hits


def redact_text(text: str) -> str:
    """Redact URLs and credential-like ``name=value`` pairs in free text.

    Server bodies sometimes echo the request query, so masking only URLs is
    not enough.
    """
    masked = _URL_RE.sub(lambda match: redact_url(match.group(0)), text)
    return _SECRET_PAIR_RE.sub(lambda match: f"{match.group(1)}=***", masked)
