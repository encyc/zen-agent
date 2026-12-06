"""Bounded unified-diff preview shared by TUI approval dialogs and REPL stdin."""

from __future__ import annotations

from pathlib import Path

from zenagent.tools.fs import unified_diff

__all__ = ["preview_diff"]

#: Above this size a diff preview is noise (and reading it would stall the UI).
_MAX_PREVIEW_BYTES = 256 * 1024


def preview_diff(
    tool_name: str, arguments: dict, *, max_lines: int = 12
) -> list[str]:
    """Bounded unified-diff preview for a write/edit approval, or ``[]``.

    Reads the target itself (the tool has not run yet); a missing or binary
    file, a non-matching edit, or any other tool yields no preview rather than
    a misleading one.
    """
    raw_path = arguments.get("path")
    if not isinstance(raw_path, str) or not raw_path:
        return []
    target = Path(raw_path).expanduser()
    try:
        if not target.is_file():
            return []
        if target.stat().st_size > _MAX_PREVIEW_BYTES:
            return []
        data = target.read_bytes()
    except OSError:
        return []
    if b"\x00" in data[:8192]:
        return []
    before = data.decode("utf-8", errors="replace")
    if tool_name == "write_file":
        content = arguments.get("content")
        if not isinstance(content, str):
            return []
        after = content
    elif tool_name == "edit_file":
        old = arguments.get("old_string")
        new = arguments.get("new_string")
        if not isinstance(old, str) or not isinstance(new, str) or not old:
            return []
        if old not in before:
            return []
        after = before.replace(old, new, 1)
    else:
        return []
    lines = unified_diff(str(target), before, after).splitlines()
    if not lines:
        return []
    shown = lines[:max_lines]
    if len(lines) > max_lines:
        shown.append("…")
    return shown
