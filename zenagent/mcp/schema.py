"""Shared MCP configuration schema (leaf module, no runtime imports)."""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = ["McpServerConfig"]


@dataclass
class McpServerConfig:
    """One configured server: either a command (stdio) or a URL (HTTP)."""

    name: str
    command: list[str] | None = None
    env: dict[str, str] = field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    #: Working directory for stdio child processes (defaults to session cwd).
    cwd: str | None = None
    #: Optional per-server tool-call timeout override in seconds.
    timeout_s: float | None = None

    @property
    def transport_kind(self) -> str:
        return "http" if self.url else "stdio"
