"""REPL-specific helpers: follow-up/pending queue, subagent logs/stream, diff preview."""

from __future__ import annotations

from collections.abc import Callable

from zenagent.app.diff_preview import preview_diff
from zenagent.subagent.store import SubagentStore
from zenagent.types import (
    AssistantMessage,
    TextContent,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)

__all__ = [
    "handle_repl_local_slash",
    "make_subagent_observer",
    "print_approval_diff",
]

PrintFn = Callable[[str], None]


def print_approval_diff(
    tool_name: str, arguments: dict, print_fn: PrintFn, *, max_lines: int = 12
) -> None:
    """Print a bounded unified diff preview before a write/edit approval prompt."""
    if tool_name not in ("write_file", "edit_file"):
        return
    lines = preview_diff(tool_name, arguments, max_lines=max_lines)
    if not lines:
        return
    print_fn("\n".join(lines))


def make_subagent_observer(print_fn: PrintFn):
    """Build a ``runtime.subagent_observer`` callback that prints concise progress."""

    def _observe(call_id: str, kind: str, payload: object) -> None:
        if kind == "start" and isinstance(payload, dict):
            name = payload.get("name") or "subagent"
            model = payload.get("model") or ""
            suffix = f" ({model})" if model else ""
            print_fn(f"[subagent {call_id}] started {name}{suffix}")
        elif kind == "tool_execution_start":
            tool_name = getattr(payload, "tool_name", None)
            if isinstance(tool_name, str) and tool_name:
                print_fn(f"[subagent {call_id}] tool: {tool_name}")
        elif kind == "end" and isinstance(payload, dict):
            status = payload.get("status") or "ok"
            turns = payload.get("turns") or 0
            print_fn(f"[subagent {call_id}] finished ({status}, {turns} turn(s))")

    return _observe


def _format_subagent_message(message) -> str:
    if isinstance(message, UserMessage):
        text = message.content if isinstance(message.content, str) else "…"
        return f"user: {text.splitlines()[0][:120] if text else ''}"
    if isinstance(message, AssistantMessage):
        parts: list[str] = []
        for block in message.content:
            if isinstance(block, TextContent) and block.text.strip():
                parts.append(block.text.strip().splitlines()[0][:120])
            elif isinstance(block, ToolCall):
                parts.append(f"[tool {block.name}]")
        return "assistant: " + " | ".join(parts)
    if isinstance(message, ToolResultMessage):
        status = "error" if message.is_error else "ok"
        return f"tool({message.tool_name}): {status}"
    return str(type(message).__name__)


def _handle_subagents_logs(argument: str, runtime, print_fn: PrintFn) -> None:
    store = SubagentStore(runtime.session.path)
    target = argument.strip()
    if not target:
        metas = store.list()
        if not metas:
            print_fn("subagents logs: no subagent transcripts recorded in this session.")
            return
        print_fn("subagent transcripts:")
        for meta in metas[:20]:
            print_fn(
                f"  {meta.call_id}  {meta.name or 'subagent'}  "
                f"({meta.status or 'unknown'}, {meta.model or '-'})"
            )
        return
    messages = store.load(target)
    if messages is None:
        print_fn(f"subagents logs: unknown subagent id {target!r}")
        return
    print_fn(f"=== subagent {target} ({len(messages)} messages) ===")
    for msg in messages:
        print_fn(f"  {_format_subagent_message(msg)}")


async def _handle_queue(argument: str, chat, print_fn: PrintFn) -> None:
    parts = argument.strip().split(None, 1)
    sub = parts[0].lower() if parts else "list"
    rest = parts[1].strip() if len(parts) > 1 else ""

    if sub == "list":
        items = list(getattr(chat, "pending", []) or [])
        if not items:
            print_fn("queue: empty")
            return
        for item in items:
            preview = item.text.splitlines()[0][:80] if item.text else ""
            print_fn(f"  #{item.id} [{item.lane}] {preview}")
        return
    if sub == "clear":
        removed = chat.clear_pending()
        print_fn(f"queue: cleared {removed} pending item(s)")
        return
    if sub in ("promote", "drop", "interrupt"):
        if not rest.isdigit():
            print_fn(f"queue: usage /queue {sub} <id>")
            return
        pid = int(rest)
        if sub == "promote":
            outcome = chat.promote(pid)
            print_fn(f"queue: promote #{pid} -> {outcome}")
        elif sub == "drop":
            dropped = chat.dequeue_pending(pid)
            print_fn(
                f"queue: dropped #{pid}"
                if dropped is not None
                else f"queue: #{pid} not found"
            )
        else:
            ok = await chat.interrupt_pending(pid)
            print_fn(
                f"queue: interrupted with #{pid}"
                if ok
                else f"queue: #{pid} not found or not running"
            )
        return
    print_fn("queue: usage /queue [list|promote <id>|drop <id>|clear|interrupt <id>]")


async def handle_repl_local_slash(
    name: str,
    argument: str,
    *,
    chat,
    runtime,
    print_fn: PrintFn,
) -> bool:
    """Handle REPL-local slash commands; returns True if handled."""
    if name == "doctor":
        from zenagent.cli.doctor import run_doctor

        await run_doctor(print_fn=print_fn)
        return True
    if name in ("followup", "q"):
        text = argument.strip()
        if not text:
            print_fn("usage: /followup <text>")
            return True
        queued = chat.follow_up(text)
        print_fn(
            "queued follow-up for after the current turn."
            if queued
            else "follow-up requires an active turn (sent as normal prompt otherwise)."
        )
        return True
    if name == "queue":
        await _handle_queue(argument, chat, print_fn)
        return True
    if name == "subagents":
        parts = argument.strip().split(None, 1)
        if parts and parts[0].lower() == "logs":
            _handle_subagents_logs(parts[1] if len(parts) > 1 else "", runtime, print_fn)
            return True
    return False
