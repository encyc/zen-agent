"""Kernel-level result budget (safety net above the per-tool caps).

Every tool — built-in, MCP or extension — runs its result through this policy
before it is written back to the transcript:
- a single overlong line is capped (logs/minified files would otherwise blow
  up one line at a time);
- a result whose text payload exceeds ``MAX_RESULT_BYTES`` keeps its head and
  tail and gets one uniform truncation notice;
- image blocks are preserved untouched;
- when a spill sink is supplied (v0.4.1), the *complete* text is saved first
  and the notice points at the saved artifact, so the model can read back what
  was truncated. A failed spill degrades to the plain truncation.

The module deliberately does not import the loop at runtime (the loop imports
this), so the result object is handled structurally.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from zenagent.types import ImageContent, TextContent

if TYPE_CHECKING:  # pragma: no cover - typing only
    from zenagent.agent.protocol import ToolResultAgent

__all__ = [
    "HEAD_BYTES",
    "LINE_TRUNCATION_MARKER",
    "MAX_LINE_CHARS",
    "MAX_RESULT_BYTES",
    "TAIL_BYTES",
    "apply_result_budget",
]

#: A single line longer than this (in characters) is capped.
MAX_LINE_CHARS = 2_000

#: Total text bytes above which the result keeps only head and tail.
MAX_RESULT_BYTES = 40_000

#: Bytes kept from the head / tail of an oversized result.
HEAD_BYTES = 20_000
TAIL_BYTES = 12_000

#: Marker inserted where an overlong line was middle-truncated.
LINE_TRUNCATION_MARKER = " …[line truncated]"
_LINE_MARKER = LINE_TRUNCATION_MARKER


def _cap_long_lines(text: str) -> tuple[str, int]:
    """Middle-truncate overlong lines; returns the text and changed-line count.

    Keeping both ends of the line matters: after the byte budget has kept the
    head and tail of the whole payload, a naive prefix cut on the head line
    would throw the tail away again.
    """
    truncated = 0
    out: list[str] = []
    keep = MAX_LINE_CHARS // 2
    for line in text.split("\n"):
        if len(line) > MAX_LINE_CHARS:
            out.append(line[:keep] + _LINE_MARKER + line[-keep:])
            truncated += 1
        else:
            out.append(line)
    return "\n".join(out), truncated


def _split_for(total_bytes: int) -> tuple[int, int]:
    """Head/tail split for a budget: half the head, 30% the tail.

    ``HEAD_BYTES``/``TAIL_BYTES`` are the split at the default budget; scaling
    keeps a small ``max_result_bytes`` from asking for more head than it has.
    """
    head = max(1, total_bytes // 2)
    tail = max(1, total_bytes * 3 // 10)
    return head, tail


def _truncate_bytes(
    text: str,
    total_bytes: int,
    *,
    artifact: str = "",
    head_bytes: int = HEAD_BYTES,
    tail_bytes: int = TAIL_BYTES,
) -> str:
    """Keep the head and tail of ``text`` and mark the removed middle."""
    raw = text.encode("utf-8")
    head = raw[:head_bytes].decode("utf-8", "ignore")
    tail = raw[-tail_bytes:].decode("utf-8", "ignore")
    removed = total_bytes - head_bytes - tail_bytes
    notice = (
        f"\n\n… [truncated {removed} of {total_bytes} bytes: kept the first "
        f"{head_bytes} and last {tail_bytes} (long lines trimmed); narrow the "
        "tool call (read with offset/limit, or grep) for the rest] …"
    )
    if artifact:
        notice += f"\n[full output saved: {artifact}]"
        if "\n" not in text:
            notice += (
                " (the artifact is one long line; use bash with sed/fold to "
                "read a slice)"
            )
    return head + notice + "\n\n" + tail


def apply_result_budget(
    result: ToolResultAgent,
    *,
    tool_name: str = "",
    save_artifact: Callable[[str, str], Path | None] | None = None,
    max_bytes: int = MAX_RESULT_BYTES,
) -> ToolResultAgent:
    """Cap one tool result's text payloads; image blocks pass through.

    ``save_artifact`` (``(tool_name, full_text) -> Path | None``) is the
    v0.4.1 artifact sink: when the result is over budget the complete text is
    handed to it first, and on success the truncation notice gains the saved
    path plus ``details["artifact"]``. A None return or a raising sink keeps
    today's plain truncation (spilling must never break a run).
    """
    texts = [block.text for block in result.content if isinstance(block, TextContent)]
    if not texts:
        return result
    # Idempotent: a second pass must not re-wrap or double-count.
    if result.details.get("budget", {}).get("truncated") is True:
        return result

    text = "\n".join(texts)
    original_bytes = len(text.encode("utf-8"))
    if original_bytes <= max_bytes:
        # Under budget the payload is returned untouched. Capping a single
        # long line here would destroy one-line payloads (minified HTML/JSON,
        # compact `jq -c` output) that are small enough to keep whole.
        return result

    artifact = ""
    if save_artifact is not None:
        try:
            saved = save_artifact(tool_name, text)
        except Exception:  # noqa: BLE001 - spilling is best effort, never fatal
            saved = None
        if saved is not None:
            artifact = str(saved)

    budget: dict = {"truncated": True, "original_bytes": original_bytes}
    # Byte-budget first: a single overlong line must not swallow the head and
    # tail that make the truncation recoverable.
    head_bytes, tail_bytes = _split_for(max_bytes)
    capped = _truncate_bytes(
        text,
        original_bytes,
        artifact=artifact,
        head_bytes=head_bytes,
        tail_bytes=tail_bytes,
    )
    capped, truncated_lines = _cap_long_lines(capped)
    if truncated_lines:
        budget["truncated_lines"] = truncated_lines

    images = [block for block in result.content if isinstance(block, ImageContent)]
    details = dict(result.details)
    details["budget"] = budget
    if artifact:
        details["artifact"] = artifact
    # ``type(result)`` avoids importing the loop at module load time (it imports
    # us); the loop's contract is that a tool returns that dataclass, and using
    # the actual class keeps any subclass intact when it has the same fields.
    return type(result)(
        content=[TextContent(text=capped), *images],
        details=details,
        is_error=result.is_error,
        terminate=result.terminate,
        error_kind=result.error_kind,
    )
