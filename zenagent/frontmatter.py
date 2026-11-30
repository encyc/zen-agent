"""Minimal ``---`` frontmatter parser shared by skills and prompt templates.

The ecosystem convention (``.zenagent``, ``.agents``, ``.claude``) is YAML in
practice, but the kernel keeps no YAML dependency: this reader understands the
subset real SKILL.md files actually use —

* flat ``key: value`` pairs;
* folded (``>`` / ``>-``) and literal (``|`` / ``|-``) block scalars, which is
  how a multi-line description is written;
* nested mappings and lists, which are *skipped* rather than rejected: a skill
  carrying ``compatibility:`` / ``triggers:`` metadata is still a skill, and
  its ``description`` is what the index needs.

A top-level line that is not ``key: value`` is still a ``problem``, so a
malformed file is reported instead of silently half-read.
"""

from __future__ import annotations

import re

__all__ = ["parse_frontmatter"]

#: A block scalar header: ``>``, ``>-``, ``|``, ``|+2``.
_BLOCK = re.compile(r"^[>|][+-]?\d*$")

#: A nested key (``  requires:``) — belongs to a value this parser skips.
_NESTED_KEY = re.compile(r"^\s+[A-Za-z0-9_.-]+\s*:")

#: A list item (``  - architecture``) — likewise skipped with its parent.
_LIST_ITEM = re.compile(r"^\s*-\s")


def _indented(lines: list[str], index: int, end: int) -> bool:
    line = lines[index]
    return bool(line.strip()) and line.startswith((" ", "\t"))


def _skip_value(lines: list[str], start: int, end: int) -> int:
    """Advance past a nested value: indented lines and list items.

    Returns the index of the first line that is neither. A blank line belongs
    to the skipped block only when indented content follows it, so the blank
    line before the closing ``---`` is not swallowed.
    """
    index = start
    while index < end:
        if _indented(lines, index, end) or _LIST_ITEM.match(lines[index]):
            index += 1
            continue
        if not lines[index].strip():
            probe = index
            while probe < end and not lines[probe].strip():
                probe += 1
            if probe < end and _indented(lines, probe, end):
                index = probe
                continue
        break
    return index


def _read_block_scalar(
    lines: list[str], start: int, end: int, folded: bool
) -> tuple[str, int]:
    """Join an indented block into one string: ``(value, next_index)``.

    Folded (``>``) joins with spaces, literal (``|``) with newlines — the YAML
    distinction that matters for a description.
    """
    parts: list[str] = []
    index = start
    while index < end:
        line = lines[index]
        if not line.strip():
            parts.append("")
        elif not line.startswith((" ", "\t")):
            break
        else:
            parts.append(line.strip())
        index += 1
    while parts and not parts[-1]:
        parts.pop()
    joined = (
        " ".join(part for part in parts if part)
        if folded
        else "\n".join(parts)
    )
    return " ".join(joined.split()), index


def _split(text: str) -> tuple[list[str], int, str | None]:
    """``(lines, fence_index, problem)`` for the leading ``---`` block.

    ``(lines, -1, None)`` means there is no block at all. An *opened* block that
    never closes is the one structural error a reader must not paper over, so it
    comes back as a ``problem``.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return lines, -1, None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            return lines, index, None
    return lines, -1, "frontmatter is not closed with ---"


def parse_frontmatter(text: str) -> tuple[dict[str, str], str, str | None]:
    """Split ``---`` frontmatter from the body.

    Returns ``(meta, body, problem)``. ``problem`` is set when the block opens
    but never closes, or when a top-level line has no ``:`` — callers decide
    whether to skip the file or tolerate it.
    """
    lines, end, problem = _split(text)
    if problem is not None:
        return {}, text, problem
    if end < 0:
        return {}, text, None
    meta: dict[str, str] = {}
    index = 1
    while index < end:
        line = lines[index]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            index += 1
            continue
        if _indented(lines, index, end) or _LIST_ITEM.match(line):
            # An indented line with no parent key: tolerable, never fatal.
            index += 1
            continue
        key, separator, value = line.partition(":")
        if not separator or not key.strip():
            return {}, text, f"bad frontmatter line: {stripped!r}"
        value = value.strip()
        index += 1
        if _BLOCK.match(value):
            value, index = _read_block_scalar(
                lines, index, end, folded=value.startswith(">")
            )
        elif not value or (index < end and _NESTED_KEY.match(lines[index])):
            # The value lives below: a nested mapping, a list, indented text.
            # None of it is metadata the index needs.
            index = _skip_value(lines, index, end)
        meta[key.strip()] = value.strip().strip('"').strip("'")
    return meta, "\n".join(lines[end + 1 :]).lstrip("\n"), None
