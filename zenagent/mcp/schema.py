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

    @property
    def transport_kind(self) -> str:
        return "http" if self.url else "stdio"
