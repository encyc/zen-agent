"""The 4 core Coding Swarm AgentTools: swarm, post_message, read_board, swarm_wait."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any, Protocol, cast

from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.events import AbortToken
from zenagent.prompts import tool_description
from zenagent.providers.router import VALID_TIERS
from zenagent.swarm.types import BoardMessage, MemberRecord, WorkspaceMode
from zenagent.types import TextContent

__all__ = [
    "SwarmToolHost",
    "build_swarm_tools",
]

_VALID_WORKSPACES: frozenset[str] = frozenset({"inherit", "share", "branch"})


class SwarmToolHost(Protocol):
    """Minimal SwarmSession surface consumed by the 4 Swarm AgentTools."""

    async def add_members(
        self,
        caller: str,
        *,
        name: str,
        brief: str,
        model: str | None = None,
        tier: str | None = None,
        workspace: WorkspaceMode = "inherit",
        fork: str | None = None,
        n: int | None = None,
        tasks: list[str] | None = None,
    ) -> list[MemberRecord]: ...

    def status_records(self) -> list[MemberRecord]: ...

    def coordinator_model(self) -> str: ...

    def list_models(self, *, all: bool = False) -> list[dict[str, Any]]: ...

    async def switch_model(
        self,
        caller: str,
        *,
        name: str | None,
        model: str | None = None,
        tier: str | None = None,
    ) -> list[str]: ...

    async def resume_members(
        self,
        caller: str,
        *,
        name: str | None = None,
        note: str | None = None,
    ) -> list[str]: ...

    async def kill_member(
        self, caller: str, *, name: str, force: bool = False
    ) -> str: ...

    async def set_title(self, caller: str, title: str) -> str: ...

    async def post(
        self, author: str, text: str, *, kind: str = "message"
    ) -> BoardMessage: ...

    def read_board(
        self,
        *,
        since: int | None = None,
        limit: int = 20,
        seqs: list[int] | None = None,
        status: bool = False,
    ) -> dict[str, Any]: ...

    async def wait_for_board(
        self,
        caller: str,
        *,
        since: int,
        mentions_only: bool = True,
        abort: AbortToken | None = None,
    ) -> list[BoardMessage]: ...

    def consume_coordinator_interrupted(self) -> bool: ...


def _ok(payload: Any) -> ToolResultAgent:
    text = (
        payload
        if isinstance(payload, str)
        else json.dumps(payload, ensure_ascii=False, indent=2)
    )
    return ToolResultAgent(content=[TextContent(text=text)])


def _err(text: str, *, kind: str = "tool_error") -> ToolResultAgent:
    return ToolResultAgent(
        content=[TextContent(text=text)],
        is_error=True,
        error_kind=kind,
    )


def _parse_tier(raw: Any) -> tuple[str | None, str]:
    """Validate an optional tier argument; return (tier, error_message)."""
    if raw is None or raw == "":
        return None, ""
    if not isinstance(raw, str) or raw.strip().lower() not in VALID_TIERS:
        return None, (
            f"Invalid tier {raw!r}; expected one of {', '.join(VALID_TIERS)}."
        )
    return raw.strip().lower(), ""


async def _exec_swarm_model(
    session: SwarmToolHost, caller: str, args: dict[str, Any]
) -> ToolResultAgent:
    model = args.get("model")
    if model is not None and not isinstance(model, str):
        return _err("'model' must be a string.", kind="invalid_arguments")
    tier, tier_err = _parse_tier(args.get("tier"))
    if tier_err:
        return _err(tier_err, kind="invalid_arguments")
    if not (model and model.strip()) and not tier:
        return _err(
            "'model' or 'tier' is required for action='model'.",
            kind="invalid_arguments",
        )
    target = args.get("name")
    if target is not None and not isinstance(target, str):
        return _err("'name' must be a string.", kind="invalid_arguments")
    switched = await session.switch_model(
        caller, name=target, model=model, tier=tier
    )
    resolved = _resolved_switch_model(session, switched)
    return _ok(
        {"switched": switched, "model": resolved or model or "", "tier": tier or ""}
    )


def _resolved_switch_model(
    session: SwarmToolHost, switched: list[str]
) -> str:
    """The ``provider/model-id`` that ``action='model'`` actually applied.

    ``switched`` names every target (explicit member, group/``all`` expansion,
    self, or ``coordinator``), so resolve from the first target rather than
    the raw ``name`` argument (which may be ``"all"``, a group prefix, or
    omitted for a self-switch).
    """
    if not switched:
        return ""
    first = switched[0]
    if first == "coordinator":
        getter = getattr(session, "coordinator_model", None)
        if callable(getter):
            value = getter()
            if isinstance(value, str) and value:
                return value
        return ""
    for record in session.status_records():
        if record.name == first:
            return record.model
    return ""


async def _exec_swarm_add(
    session: SwarmToolHost, caller: str, args: dict[str, Any]
) -> ToolResultAgent:
    name = args.get("name")
    brief = args.get("brief")
    if not isinstance(name, str) or not name.strip():
        return _err("'name' is required for action='add'.", kind="invalid_arguments")
    if not isinstance(brief, str) or not brief.strip():
        return _err("'brief' is required for action='add'.", kind="invalid_arguments")

    raw_ws = args.get("workspace", "inherit")
    if not isinstance(raw_ws, str) or raw_ws not in _VALID_WORKSPACES:
        return _err(
            f"Invalid workspace {raw_ws!r}; expected one of inherit, share, branch.",
            kind="invalid_arguments",
        )
    workspace = cast(WorkspaceMode, raw_ws)

    model = args.get("model")
    if model is not None and not isinstance(model, str):
        return _err("'model' must be a string.", kind="invalid_arguments")
    tier, tier_err = _parse_tier(args.get("tier"))
    if tier_err:
        return _err(tier_err, kind="invalid_arguments")
    fork = args.get("fork")
    if fork is not None and not isinstance(fork, str):
        return _err("'fork' must be a string.", kind="invalid_arguments")
    n = args.get("n")
    if n is not None and (isinstance(n, bool) or not isinstance(n, int)):
        return _err("'n' must be an integer.", kind="invalid_arguments")
    tasks = args.get("tasks")
    if tasks is not None and (
        not isinstance(tasks, list) or not all(isinstance(t, str) for t in tasks)
    ):
        return _err("'tasks' must be a list of strings.", kind="invalid_arguments")

    records = await session.add_members(
        caller,
        name=name.strip(),
        brief=brief,
        model=model,
        tier=tier,
        workspace=workspace,
        fork=fork,
        n=n,
        tasks=tasks,
    )
    payload: dict[str, Any] = {"added": [r.to_json() for r in records]}
    fallback_note = next(
        (r.route_fallback for r in records if r.route_fallback),
        "",
    )
    if fallback_note:
        payload["note"] = (
            f"tier '{tier}' unavailable ({fallback_note}); "
            f"fell back to {records[0].model}"
        )
    return _ok(payload)


async def _exec_swarm_action(
    session: SwarmToolHost, caller: str, args: dict[str, Any]
) -> ToolResultAgent:
    action = args.get("action")
    if not isinstance(action, str):
        return _err("'action' is required.", kind="invalid_arguments")

    try:
        if action == "add":
            return await _exec_swarm_add(session, caller, args)
        if action == "status":
            return _ok({"members": [r.to_json() for r in session.status_records()]})
        if action == "models":
            show_all = bool(args.get("all", False))
            return _ok({"models": session.list_models(all=show_all)})
        if action == "model":
            return await _exec_swarm_model(session, caller, args)
        if action == "kill":
            target = args.get("name")
            if not isinstance(target, str) or not target.strip():
                return _err(
                    "'name' is required for action='kill'.",
                    kind="invalid_arguments",
                )
            force = bool(args.get("force", False))
            summary = await session.kill_member(caller, name=target.strip(), force=force)
            return _ok({"killed": target.strip(), "summary": summary})
        if action == "resume":
            target = args.get("name")
            if target is not None and not isinstance(target, str):
                return _err("'name' must be a string.", kind="invalid_arguments")
            note = args.get("brief")
            if note is not None and not isinstance(note, str):
                return _err("'brief' must be a string.", kind="invalid_arguments")
            resumed = await session.resume_members(caller, name=target, note=note)
            return _ok({"resumed": resumed})
        if action == "title":
            title = args.get("title")
            if not isinstance(title, str) or not title.strip():
                return _err(
                    "'title' is required for action='title'.",
                    kind="invalid_arguments",
                )
            updated = await session.set_title(caller, title)
            return _ok({"title": updated})
    except (ValueError, PermissionError, RuntimeError) as exc:
        return _err(str(exc))

    return _err(
        f"Unknown swarm action {action!r}. Expected one of: "
        "add, status, models, model, resume, kill, title.",
        kind="invalid_arguments",
    )


def _make_swarm_tool(session: SwarmToolHost, caller: str) -> AgentTool:
    async def execute(
        _call_id: str,
        args: dict[str, Any],
        _abort: AbortToken | None,
        _on_update: Callable[[ToolResultAgent], None],
    ) -> ToolResultAgent:
        return await _exec_swarm_action(session, caller, args)

    return AgentTool(
        name="swarm",
        description=tool_description("swarm"),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["add", "status", "models", "model", "resume", "kill", "title"],
                },
                "name": {"type": "string"},
                "brief": {"type": "string"},
                "model": {
                    "type": "string",
                    "description": (
                        "Optional model override. Omit to inherit the coordinator's "
                        "current model; only set when the user explicitly requests "
                        "a different model."
                    ),
                },
                "tier": {
                    "type": "string",
                    "enum": list(VALID_TIERS),
                    "description": (
                        "Task difficulty tier for Provider Router (fast: simple "
                        "lookup/edit; balanced: standard coding/tests; strong: "
                        "complex refactor/debugging). On action='add' routes the "
                        "new worker; on action='model' hot-switches a member."
                    ),
                },
                "workspace": {
                    "type": "string",
                    "enum": ["inherit", "share", "branch"],
                },
                "fork": {"type": "string"},
                "n": {"type": "integer", "minimum": 1},
                "tasks": {"type": "array", "items": {"type": "string"}},
                "title": {"type": "string"},
                "all": {"type": "boolean"},
                "force": {"type": "boolean"},
            },
            "required": ["action"],
        },
        execution_mode="sequential",
        execute=execute,
        approval="read",
    )


def _make_post_message_tool(session: SwarmToolHost, caller: str) -> AgentTool:
    async def execute(
        _call_id: str,
        args: dict[str, Any],
        _abort: AbortToken | None,
        _on_update: Callable[[ToolResultAgent], None],
    ) -> ToolResultAgent:
        text = args.get("text")
        if not isinstance(text, str) or not text.strip():
            return _err("'text' must be a non-empty string.", kind="invalid_arguments")
        try:
            msg = await session.post(caller, text)
        except (ValueError, RuntimeError) as exc:
            return _err(str(exc))
        return _ok(msg.to_json())

    return AgentTool(
        name="post_message",
        description=tool_description("post_message"),
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string"},
            },
            "required": ["text"],
        },
        execution_mode="sequential",
        execute=execute,
        approval="read",
    )


def _make_read_board_tool(session: SwarmToolHost) -> AgentTool:
    async def execute(
        _call_id: str,
        args: dict[str, Any],
        _abort: AbortToken | None,
        _on_update: Callable[[ToolResultAgent], None],
    ) -> ToolResultAgent:
        status = bool(args.get("status", False))
        since = args.get("since")
        if since is not None and (isinstance(since, bool) or not isinstance(since, int)):
            return _err("'since' must be an integer.", kind="invalid_arguments")
        limit = args.get("limit", 20)
        if isinstance(limit, bool) or not isinstance(limit, int):
            return _err("'limit' must be an integer.", kind="invalid_arguments")
        seqs = args.get("seqs")
        if seqs is not None and (
            not isinstance(seqs, list)
            or not all(isinstance(s, int) and not isinstance(s, bool) for s in seqs)
        ):
            return _err("'seqs' must be a list of integers.", kind="invalid_arguments")
        data = session.read_board(since=since, limit=limit, seqs=seqs, status=status)
        return _ok(data)

    return AgentTool(
        name="read_board",
        description=tool_description("read_board"),
        parameters={
            "type": "object",
            "properties": {
                "since": {"type": "integer"},
                "limit": {"type": "integer", "minimum": 1},
                "seqs": {"type": "array", "items": {"type": "integer"}},
                "status": {"type": "boolean"},
            },
        },
        execution_mode="parallel",
        execute=execute,
        approval="read",
    )


def _make_swarm_wait_tool(session: SwarmToolHost, caller: str) -> AgentTool:
    async def execute(
        _call_id: str,
        args: dict[str, Any],
        abort: AbortToken | None,
        _on_update: Callable[[ToolResultAgent], None],
    ) -> ToolResultAgent:
        since = args.get("since")
        if isinstance(since, bool) or not isinstance(since, int):
            return _err("'since' must be an integer.", kind="invalid_arguments")
        mentions_only = bool(args.get("mentions_only", True))
        try:
            messages = await session.wait_for_board(
                caller, since=since, mentions_only=mentions_only, abort=abort
            )
        except asyncio.CancelledError:
            raise
        except (ValueError, RuntimeError) as exc:
            return _err(str(exc))
        interrupted = (
            session.consume_coordinator_interrupted()
            if caller == "coordinator"
            else False
        )
        payload: dict[str, Any] = {
            "messages": [m.to_json() for m in messages],
            "interrupted": interrupted,
        }
        return _ok(payload)

    return AgentTool(
        name="swarm_wait",
        description=tool_description("swarm_wait"),
        parameters={
            "type": "object",
            "properties": {
                "since": {"type": "integer"},
                "mentions_only": {"type": "boolean"},
            },
            "required": ["since"],
        },
        execution_mode="sequential",
        execute=execute,
        approval="read",
        timeout_s=None,
    )


def build_swarm_tools(session: SwarmToolHost, *, caller: str) -> list[AgentTool]:
    """Build the 4 Swarm AgentTools bound to ``caller``."""
    return [
        _make_swarm_tool(session, caller),
        _make_post_message_tool(session, caller),
        _make_read_board_tool(session),
        _make_swarm_wait_tool(session, caller),
    ]
