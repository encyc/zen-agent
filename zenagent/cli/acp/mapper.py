"""Pure projections from ZenAgent values to ACP update shapes.

Everything here is side-effect free and importable without a runtime, so the
projection table is testable on its own and the session only orchestrates.
"""

from __future__ import annotations

from pathlib import Path

from zenagent.types import ImageContent, TextContent

#: Tool name → ACP ToolKind. Unknown tools fall back to ``other``.
_KINDS = {
    "read_file": "read",
    "read_image": "read",
    "list_dir": "read",
    "write_file": "edit",
    "edit_file": "edit",
    "bash": "execute",
    "grep": "search",
    "glob": "search",
    "web_search": "fetch",
    "fetch": "fetch",
    "todo": "think",
    "subagent": "other",
    "subagent_control": "other",
}

_PATH_KEYS = ("path", "file")


def tool_kind(name: str) -> str:
    return _KINDS.get(name, "other")


def tool_title(name: str, arguments: dict) -> str:
    """A short human title; the command/path is more useful than the tool name."""
    if name == "bash":
        command = arguments.get("command")
        if isinstance(command, str) and command.strip():
            return command.strip().splitlines()[0][:80]
    for key in _PATH_KEYS:
        value = arguments.get(key)
        if isinstance(value, str) and value:
            return f"{name} {value}"
    return name


def tool_locations(name: str, arguments: dict, cwd: Path) -> list[dict]:
    """Absolute paths the editor may follow; empty for non-path tools."""
    raw: list[str] = []
    for key in _PATH_KEYS:
        value = arguments.get(key)
        if isinstance(value, str) and value:
            raw.append(value)
    paths = arguments.get("paths")
    if isinstance(paths, list):
        raw.extend(value for value in paths if isinstance(value, str) and value)
    seen: set[str] = set()
    locations: list[dict] = []
    for value in raw:
        resolved = str((cwd / value).resolve()) if not Path(value).is_absolute() else value
        if resolved not in seen:
            seen.add(resolved)
            locations.append({"path": resolved})
    return locations


def content_blocks(result: object) -> list[dict]:
    """ACP ``content`` entries for a tool result (including structured diffs)."""
    blocks: list[dict] = []
    details = getattr(result, "details", None)
    if isinstance(details, dict):
        path = details.get("path")
        new_text = details.get("new_text")
        if isinstance(path, str) and path and isinstance(new_text, str):
            old_text = details.get("old_text")
            blocks.append(
                {
                    "type": "diff",
                    "path": path,
                    "oldText": old_text if isinstance(old_text, str) else None,
                    "newText": new_text,
                }
            )
    for block in getattr(result, "content", []) or []:
        if isinstance(block, TextContent):
            blocks.append(
                {"type": "content", "content": {"type": "text", "text": block.text}}
            )
        elif isinstance(block, ImageContent):
            blocks.append(
                {
                    "type": "content",
                    "content": {
                        "type": "image",
                        "data": block.data,
                        "mimeType": block.mime_type,
                    },
                }
            )
    return blocks


def turn_usage(before: object, after: object) -> dict | None:
    """Delta token usage between turn start and end in ACP v1 shape.

    Returns ``None`` when no tokens were recorded (e.g. test stubs with zero
    usage) so responses stay minimal and backward-compatible.
    """
    inp = max(0, int(getattr(after, "input", 0)) - int(getattr(before, "input", 0)))
    out = max(0, int(getattr(after, "output", 0)) - int(getattr(before, "output", 0)))
    cache_read = max(
        0, int(getattr(after, "cache_read", 0)) - int(getattr(before, "cache_read", 0))
    )
    cache_write = max(
        0,
        int(getattr(after, "cache_write", 0)) - int(getattr(before, "cache_write", 0)),
    )
    total = inp + out + cache_read + cache_write
    if total <= 0:
        return None
    payload: dict[str, int] = {
        "inputTokens": inp,
        "outputTokens": out,
        "totalTokens": total,
    }
    if cache_read > 0:
        payload["cachedReadTokens"] = cache_read
    if cache_write > 0:
        payload["cachedWriteTokens"] = cache_write
    return payload


def plan_update(result: object) -> dict | None:
    """ACP ``plan`` update from a todo tool result, or None when there is none."""
    details = getattr(result, "details", None)
    if not isinstance(details, dict):
        return None
    phases = details.get("phases")
    if not isinstance(phases, list):
        return None
    entries: list[dict] = []
    for phase in phases:
        tasks = phase.get("tasks") if isinstance(phase, dict) else None
        if not isinstance(tasks, list):
            continue
        for task in tasks:
            if not isinstance(task, dict):
                continue
            content = task.get("content")
            if not isinstance(content, str) or not content:
                continue
            status = task.get("status")
            if status not in ("pending", "in_progress", "completed"):
                status = "pending"
            entries.append(
                {"content": content, "priority": "medium", "status": status}
            )
    if not entries:
        return None
    return {"sessionUpdate": "plan", "entries": entries}


def stop_reason(termination: str | None) -> str:
    """ZenAgent termination → ACP StopReason (the five values ACP defines).

    ``error`` is deliberately *not* ``refusal``. ACP has no error stop reason,
    and clients render ``refusal`` as "the model refused on content-policy
    grounds" — which is wrong and misleading for a 402, a timeout or a 5xx.
    A failed turn ends the turn, and the session tells the reader what went
    wrong as a message chunk instead.
    """
    if termination == "length":
        return "max_tokens"
    if termination == "aborted":
        return "cancelled"
    return "end_turn"


#: ZenAgent modes, in the order the client should show them. ACP's own
#: ``SessionModeId`` vocabulary is free-form, so these stay the runtime's names.
MODES = ("plan", "ask", "auto")

#: ZenAgent thinking levels as ACP option values. ``off`` comes first because
#: it is the state a non-reasoning model is stuck in.
THINKING_CHOICES = ("off", "low", "medium", "high", "max")

#: ZenAgent OS sandbox modes as ACP configOption values.
SANDBOX_CHOICES = ("auto", "on", "off")


def select_option(
    config_id: str,
    name: str,
    category: str,
    current: str,
    choices: list[tuple[str, str]],
    description: str | None = None,
) -> dict:
    """One ACP ``SessionConfigOption`` of kind ``select``.

    Zed only puts ``Select`` options into its toolbar, and only for the
    ``model``/``thought_level``/``mode`` categories (a ``speed`` toggle must be
    boolean). Anything else is still sent, but the client shows it elsewhere.
    """
    option: dict = {
        "id": config_id,
        "name": name,
        "category": category,
        "type": "select",
        "currentValue": current,
        "options": [{"value": value, "name": label} for value, label in choices],
    }
    if description:
        option["description"] = description
    return option


def model_choice_label(provider: str, model_id: str, entry) -> str:
    """How a model row reads in the picker.

    The value is always ``provider/model-id``: zen refuses a bare id (two
    providers can ship the same name), so a label that hid the provider would
    make an ambiguous choice look unambiguous.
    """
    marks = []
    if getattr(entry, "reasoning", False):
        marks.append("thinking")
    if getattr(entry, "supports_vision", False):
        marks.append("vision")
    suffix = f" ({', '.join(marks)})" if marks else ""
    return f"{provider}/{model_id}{suffix}"

