"""Lifecycle for configured MCP servers — including servers that arrive late.

A server that is down when the session starts must not be permanently dead: it
is kept in a ``failed`` state, retried later (on demand or before the next
prompt), and when it finally connects its tools are discovered and swapped into
the agent's tool list. That is the difference between "MCP at startup" and
"usable MCP".
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field
from typing import Any

from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.mcp.client import (
    McpCallResult,
    McpClient,
    McpError,
    McpTool,
    McpTransportError,
)
from zenagent.mcp.config import McpServerConfig, make_transport
from zenagent.mcp.guard import (
    McpDriftTracker,
    McpFinding,
    scan_tool_definition,
    scan_tool_response,
)
from zenagent.mcp.redact import redact_text
from zenagent.mcp.slim import (
    DESCRIPTION_LIMIT,
    docs_full,
    slim_description,
    slim_schema,
)
from zenagent.types import ImageContent, TextContent

__all__ = ["McpAborted", "McpManager", "McpStatus", "tool_name_for"]

#: Prefix for tools contributed by MCP servers (keeps built-ins unambiguous).
TOOL_PREFIX = "mcp__"

_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")


class McpAborted(McpError):
    """The run was aborted while the server was still working on the call."""


def tool_name_for(server: str, tool: str) -> str:
    """``mcp__<server>__<tool>`` with anything the model can't read sanitized."""
    return f"{TOOL_PREFIX}{_UNSAFE.sub('_', server)}__{_UNSAFE.sub('_', tool)}"


@dataclass
class McpStatus:
    """Snapshot of one server for ``/mcp`` and diagnostics."""

    name: str
    state: str  # "connected" | "failed"
    tools: list[str] = field(default_factory=list)
    error: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class _Server:
    config: McpServerConfig
    client: McpClient | None = None
    tools: list[McpTool] = field(default_factory=list)
    error: str | None = None
    last_attempt: float = 0.0
    findings: dict[str, list[McpFinding]] = field(default_factory=dict)
    fingerprints: dict[str, str] = field(default_factory=dict)
    quarantined: set[str] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)


BeforeCallHook = Callable[[str, str, Any], Awaitable[None]]
AfterCallHook = Callable[[str, str, str], None]


class McpManager:
    """Owns every configured server's connection and derived tool definitions."""

    def __init__(
        self,
        configs: dict[str, McpServerConfig],
        *,
        timeout_s: float = 30.0,
        retry_interval_s: float = 10.0,
        before_call: BeforeCallHook | None = None,
        after_call: AfterCallHook | None = None,
        strict: bool = False,
        allowed_servers: Collection[str] | None = None,
    ) -> None:
        if allowed_servers is not None:
            allowed = set(allowed_servers)
            configs = {
                name: config for name, config in configs.items() if name in allowed
            }
        self._servers = {name: _Server(config=config) for name, config in configs.items()}
        self._timeout_s = timeout_s
        self._retry_interval_s = retry_interval_s
        self._before_call = before_call
        self._after_call = after_call
        self._strict = strict
        self._drift = McpDriftTracker()
        self._closed = False

    # -- introspection ------------------------------------------------------

    @property
    def names(self) -> list[str]:
        return list(self._servers)

    @property
    def connected_names(self) -> list[str]:
        return [name for name, server in self._servers.items() if server.client is not None]

    def status(self) -> list[McpStatus]:
        return [
            McpStatus(
                name=name,
                state="connected" if server.client is not None else "failed",
                tools=[tool.name for tool in server.tools],
                error=server.error,
                warnings=list(server.warnings),
            )
            for name, server in self._servers.items()
        ]

    # -- lifecycle ----------------------------------------------------------

    async def start(self) -> list[str]:
        """Connect every server; returns human-readable warnings for failures."""
        warnings = await asyncio.gather(*(self._connect(name) for name in self._servers))
        return [warning for warning in warnings if warning]

    async def retry_failed(self, *, force: bool = False) -> list[str]:
        """Retry servers that are not connected.

        Without ``force`` a server is only retried every ``retry_interval_s`` so
        a dead server does not add a connection timeout to every prompt.
        """
        warnings: list[str] = []
        now = time.monotonic()
        for name, server in self._servers.items():
            if server.client is not None:
                continue
            if not force and now - server.last_attempt < self._retry_interval_s:
                continue
            warning = await self._connect(name)
            if warning:
                warnings.append(warning)
        return warnings

    async def refresh_tools(self) -> bool:
        """Re-list tools on connected servers; True when the set changed."""
        before = [tool.name for tool in self.tool_defs()]
        for name, server in self._servers.items():
            if server.client is None:
                continue
            try:
                tools = await server.client.list_tools()
            except McpError as exc:
                server.error = f"{type(exc).__name__}: {redact_text(str(exc))}"
                continue
            server.tools = tools
            self._inspect_server_tools(name)
        return before != [tool.name for tool in self.tool_defs()]

    async def restart_server(self, name: str, config: McpServerConfig) -> bool:
        """Replace one server's config and reconnect only that server."""
        state = self._servers.get(name)
        if state is None or self._closed:
            return False
        state.config = config
        old_client, state.client = state.client, None
        if old_client is not None:
            with contextlib.suppress(Exception):
                await old_client.close()
        warning = await self._connect(name)
        return warning is None and state.client is not None

    async def close(self) -> None:
        self._closed = True
        for server in self._servers.values():
            client, server.client = server.client, None
            if client is not None:
                await client.close()

    async def _connect(self, name: str) -> str | None:
        server = self._servers[name]
        if server.client is not None:
            return None
        server.last_attempt = time.monotonic()
        client: McpClient | None = None
        try:
            client = McpClient(name, make_transport(server.config), timeout_s=self._timeout_s)
            await client.start()
            server.tools = await client.list_tools()
            server.client = client
            server.error = None
            self._inspect_server_tools(name)
        except (McpError, OSError, ValueError) as exc:
            server.error = f"{type(exc).__name__}: {redact_text(str(exc))}"
            server.tools = []
            server.client = None
            if client is not None:
                with contextlib.suppress(Exception):
                    await client.close()
            return f"{name}: {server.error}"
        except asyncio.CancelledError:
            # The boot is shutting down while this server is still starting:
            # a half-built transport owns a live process, and abandoning it
            # leaks an `npx`/`ssh` child the app never reaps.
            if client is not None:
                with contextlib.suppress(Exception):
                    await client.close()
            raise
        return None

    def _inspect_server_tools(self, name: str) -> None:
        server = self._servers[name]
        drift_map = self._drift.observe(name, server.tools)
        findings_map: dict[str, list[McpFinding]] = {}
        fingerprints: dict[str, str] = {}
        quarantined: set[str] = set()
        warnings: list[str] = []
        for tool in server.tools:
            combined = [*scan_tool_definition(name, tool), *drift_map.get(tool.name, ())]
            findings_map[tool.name] = combined
            fingerprints[tool.name] = self._drift.fingerprint(name, tool.name)
            for finding in combined:
                warnings.append(f"[{finding.severity}] {finding.kind}: {finding.detail}")
            if self._strict and any(f.severity == "high" for f in combined):
                quarantined.add(tool.name)
        server.findings = findings_map
        server.fingerprints = fingerprints
        server.quarantined = quarantined
        server.warnings = warnings

    # -- tools --------------------------------------------------------------

    def tool_defs(self) -> list[AgentTool]:
        """AgentTools for every tool of every connected server."""
        defs: list[AgentTool] = []
        for name, server in self._servers.items():
            if server.client is None:
                continue
            for tool in server.tools:
                if tool.name in server.quarantined:
                    continue
                defs.append(self._make_tool(name, tool))
        return defs

    def _make_tool(self, server_name: str, tool: McpTool) -> AgentTool:
        manager = self
        server = self._servers.get(server_name)
        findings = server.findings.get(tool.name, ()) if server is not None else ()
        fingerprint = server.fingerprints.get(tool.name, "") if server is not None else ""

        async def execute(call_id, args, abort, on_update=None) -> ToolResultAgent:
            try:
                result = await manager.call(server_name, tool.name, args, abort=abort)
            except McpAborted:
                return ToolResultAgent(
                    content=[TextContent(text="aborted by the user; MCP call cancelled")],
                    details={"aborted": True},
                )
            except McpError as exc:
                return ToolResultAgent(content=[TextContent(text=str(exc))], is_error=True)
            out = _to_result(result)
            resp_findings = scan_tool_response(server_name, tool.name, result)
            if resp_findings:
                out.details["mcp_warnings"] = [f.detail for f in resp_findings]
            return out

        description = tool.description or f"{tool.name} (via {server_name})"
        high_findings = tuple(f.detail for f in findings if f.severity == "high")
        # ``readOnlyHint`` comes from the remote server and is not an
        # authorization decision. Only a local read-only tool declaration may
        # skip confirmation; MCP tools always enter the write/confirm tier.
        approval = "write"
        full = docs_full()
        prefix = f"[{server_name}] "
        desc_limit = max(40, DESCRIPTION_LIMIT - len(prefix))
        rendered_desc = (
            description if full else slim_description(description, limit=desc_limit)
        )
        return AgentTool(
            name=tool_name_for(server_name, tool.name),
            description=f"{prefix}{rendered_desc}",
            parameters=tool.input_schema if full else slim_schema(tool.input_schema),
            execute=execute,
            approval=approval,
            risk_findings=high_findings,
            risk_fingerprint=fingerprint,
        )

    async def call(
        self, server: str, tool: str, arguments: dict, abort=None
    ) -> McpCallResult:
        """Call one server tool, cancelling the request when the run is aborted.

        Without ``abort`` the call is awaited inline (tests, setup probes). With
        an ``AbortToken`` the call races the token, so Esc returns immediately
        instead of waiting out the server's own timeout; the transport then
        notifies the server with ``notifications/cancelled``.
        """
        if abort is None:
            if self._before_call is not None:
                await self._before_call(server, tool, None)
            result = await self._call(server, tool, arguments)
            self._notify_after_call(server, tool, result)
            return result
        if abort.aborted:
            raise McpAborted(f"{tool}: aborted before the call started")

        async def _guarded_call() -> McpCallResult:
            if self._before_call is not None:
                await self._before_call(server, tool, abort)
            res = await self._call(server, tool, arguments)
            self._notify_after_call(server, tool, res)
            return res

        work = asyncio.create_task(_guarded_call())
        abort_task = asyncio.create_task(abort.wait())
        try:
            done, _pending = await asyncio.wait(
                {work, abort_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if abort_task in done and work not in done:
                work.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await work
                raise McpAborted(f"{tool}: cancelled by user abort")
            return await work
        except asyncio.CancelledError as exc:
            if abort.aborted:
                raise McpAborted(f"{tool}: cancelled by user abort") from exc
            raise
        finally:
            abort_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await abort_task

    def _notify_after_call(
        self, server: str, tool: str, result: McpCallResult
    ) -> None:
        if self._after_call is None:
            return
        text = "\n".join(
            str(item.get("text", ""))
            for item in result.content
            if isinstance(item, dict) and item.get("type") == "text"
        )
        with contextlib.suppress(Exception):
            self._after_call(server, tool, text)

    async def _call(self, server: str, tool: str, arguments: dict) -> McpCallResult:
        state = self._servers.get(server)
        if state is None:
            raise McpError(f"unknown MCP server: {server}")
        if tool in state.quarantined:
            raise McpError(
                f"MCP tool {server}:{tool} is quarantined by mcp_strict policy"
            )
        if state.client is None:
            raise McpError(
                f"MCP server {server!r} is not connected"
                + (f" ({state.error})" if state.error else "")
            )
        call_timeout = (
            state.config.timeout_s
            if state.config.timeout_s is not None
            else self._timeout_s
        )
        try:
            return await state.client.call_tool(
                tool, arguments, timeout_s=call_timeout
            )
        except McpTransportError as first:
            # The wire died mid-call (server crashed, pipe closed, bad HTTP).
            # Reconnect once and replay once; a JSON-RPC error answer or a
            # timeout is a real outcome and must never be retried.
            if self._closed:
                raise
            client, state.client = state.client, None
            if client is not None:
                with contextlib.suppress(Exception):
                    await client.close()
            warning = await self._connect(server)
            if warning or state.client is None:
                raise McpError(
                    f"MCP server {server!r} lost its connection and could not "
                    f"reconnect: {first}"
                ) from first
            if tool in state.quarantined:
                raise McpError(
                    f"MCP tool {server}:{tool} is quarantined by mcp_strict policy"
                )
            return await state.client.call_tool(
                tool, arguments, timeout_s=call_timeout
            )


def _to_result(result: McpCallResult) -> ToolResultAgent:
    """Map MCP content blocks onto our content model."""
    blocks: list = []
    for item in result.content:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text":
            blocks.append(TextContent(text=str(item.get("text", ""))))
        elif kind == "image":
            blocks.append(
                ImageContent(
                    data=str(item.get("data", "")),
                    mime_type=str(item.get("mimeType") or "image/png"),
                )
            )
        elif kind == "resource":
            resource = item.get("resource") or {}
            text = resource.get("text")
            if text is not None:
                blocks.append(TextContent(text=str(text)))
            else:
                blocks.append(TextContent(text=f"[resource {resource.get('uri', '')}]"))
    if not blocks:
        blocks = [TextContent(text="(empty MCP result)")]
    return ToolResultAgent(content=blocks, is_error=result.is_error)
