"""Background memory consolidation: one gated call per finished run.

The model can only write memory when it remembers to call ``memory_write``.
A second, cheaper path mirrors what the title generator already does: after a
run ends, a small provider call reads the round's transcript plus the current
index and answers with candidate entries as JSON — and the *host* validates
and applies them, so the model never touches the store directly.

Three properties the design insists on:

* **Gated.** Only a run that did real work fires the call: at least three
  assistant tool-call turns, or the user explicitly asked (``/remember``).
  Otherwise a chatty conversation would produce noise entries.
* **Non-blocking.** The call runs as a task after ``agent_end``; a slow
  gateway can never hold the session open (``finish`` cancels at shutdown).
* **Killable.** ``prefs.memory_consolidate`` (default on) turns the whole hook
  off; a corrupt reply, a bad candidate or a failed write is dropped, never
  raised.

``delete`` is refused unconditionally: pruning is a human decision (``/memory``
or the panel), not something a background sweep may do.
"""

from __future__ import annotations

import asyncio
import json
import weakref
from typing import TYPE_CHECKING

from zenagent.agent.memory_store import MemoryStore
from zenagent.clock import now_ms
from zenagent.events import AgentEvent
from zenagent.prompts import compose_memory_consolidate
from zenagent.providers.registry import safe_stream, stream_fn_for
from zenagent.providers.stream_options import StreamOptions
from zenagent.types import (
    AssistantMessage,
    Message,
    SystemMessage,
    TextContent,
    ToolCall,
    UserMessage,
)
from zenagent.usage_hook import usage_scope

if TYPE_CHECKING:
    from zenagent.app.runtime.types import RuntimeLike as Runtime

__all__ = [
    "CONSOLIDATE_MAX_TOKENS",
    "CONSOLIDATE_TIMEOUT_S",
    "MAX_CANDIDATES",
    "MemoryConsolidator",
    "apply_candidates",
    "attach_consolidator",
    "close_consolidator",
    "parse_candidates",
]

#: One consolidator per runtime, without a runtime slot (the Runtime class is
#: at its attribute budget; the listener only lives while the runtime does).
_LIVE: weakref.WeakKeyDictionary[object, MemoryConsolidator] = (
    weakref.WeakKeyDictionary()
)

#: Output budget: a handful of candidate entries, not an essay. 1600 leaves
#: room for eight entries' bodies plus the JSON envelope — 800 was measured
#: truncating (``stop_reason="length"``) most real rounds.
CONSOLIDATE_MAX_TOKENS = 1600

#: Wall clock for the call; a slow gateway must not keep the task alive.
CONSOLIDATE_TIMEOUT_S = 30.0

#: Hard cap on candidates applied from one reply.
MAX_CANDIDATES = 8

#: How much of the transcript goes into the prompt.
TRANSCRIPT_CHARS = 6000

#: A run that made fewer tool-call turns than this is chat, not work.
MIN_TOOL_TURNS = 3

#: Pref that turns the hook off (default on).
PREF_NAME = "memory_consolidate"


def parse_candidates(text: str) -> list[dict]:
    """A model reply -> candidate dicts; anything unusable becomes ``[]``.

    Tolerates a fenced block or a preamble before the array (models add both
    despite the instruction), accepts only ``add``/``update`` (a ``delete``
    from a background sweep is refused), and caps the list at
    :data:`MAX_CANDIDATES`. A reply cut at the token cap (``stop_reason
    ="length"``) is salvaged entry by entry: every complete object survives
    and the torn tail is dropped, instead of losing the whole round.
    """
    body = text.strip()
    if body.startswith("```"):
        body = body[3:]
        body = body.removeprefix("json")
        body = body.rsplit("```", 1)[0].strip()
    start = body.find("[")
    if start < 0:
        return []
    body = body[start:]
    parsed: object = None
    try:
        parsed = json.loads(body)
    except ValueError:
        parsed = _salvage_items(body)
    if not isinstance(parsed, list):
        return []
    out: list[dict] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        if item.get("op") not in ("add", "update"):
            continue
        out.append(item)
        if len(out) >= MAX_CANDIDATES:
            break
    return out


def _salvage_items(body: str) -> list[object]:
    """Parse the complete top-level objects of a possibly-truncated array.

    Scans for balanced ``{...}`` objects (string- and escape-aware) and keeps
    the ones that parse; the first torn object ends the walk, so a truncated
    body text never becomes a candidate.
    """
    items: list[object] = []
    depth = 0
    in_string = False
    escaped = False
    start = -1
    for index, char in enumerate(body):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0 and start >= 0:
                try:
                    items.append(json.loads(body[start : index + 1]))
                except ValueError:
                    return items
                start = -1
            elif depth < 0:
                return items
    return items


def apply_candidates(
    store: MemoryStore, candidates: list[dict], *, session: str | None
) -> list[str]:
    """Validate and apply candidates through the store; return applied ids.

    Every write carries ``source="agent"`` and the session, so the journal
    tells a consolidated note from a hand-written one.
    """
    applied: list[str] = []
    for candidate in candidates:
        op = candidate.get("op")
        title = str(candidate.get("title") or "").strip()
        body = str(candidate.get("body") or "").strip()
        reason = str(candidate.get("reason") or "").strip()
        if op == "add":
            if not title or not body:
                continue
            entry = store.write_entry(
                title=title, body=body, source="agent", reason=reason, session=session
            )
            applied.append(entry.id)
        elif op == "update":
            entry_id = candidate.get("id")
            if not isinstance(entry_id, str) or not entry_id.strip():
                continue
            if not title and not body:
                continue
            updated = store.update_entry(
                entry_id.strip(),
                title=title or None,
                body=body or None,
                reason=reason,
                session=session,
            )
            if updated is not None:
                applied.append(updated.id)
    return applied


def _transcript_text(messages: list[Message]) -> str:
    """A compact transcript: the human text and what the model did, flattened."""
    lines: list[str] = []
    for message in messages:
        if isinstance(message, UserMessage):
            text = _flat(message.content)
            if text:
                lines.append(f"user: {text}")
        elif isinstance(message, AssistantMessage):
            text = _flat(message.content)
            if text:
                lines.append(f"assistant: {text}")
            for block in message.content:
                if isinstance(block, ToolCall):
                    lines.append(f"  tool: {block.name}({_short(block.arguments)})")
    text = "\n".join(lines)
    return text[-TRANSCRIPT_CHARS:]


def _flat(content: object) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    return "".join(
        block.text for block in content if isinstance(block, TextContent)
    ).strip()


def _short(value: object) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text[:120]


class MemoryConsolidator:
    """One background provider call per finished run, gated on real work."""

    def __init__(self, runtime: Runtime, *, timeout_s: float = CONSOLIDATE_TIMEOUT_S) -> None:
        self._runtime = runtime
        self._timeout_s = timeout_s
        self._tasks: set[asyncio.Task[None]] = set()

    def __call__(self, event: AgentEvent) -> None:
        if event.type != "agent_end":
            return
        runtime = self._runtime
        if not getattr(runtime, "memory_enabled", False):
            return
        store = getattr(runtime, "memory_store", None)
        if store is None:
            return
        from zenagent import settings

        if not bool(settings.get_pref(PREF_NAME, True)):
            return
        # This run's messages only: gating on the whole session transcript
        # meant a long session re-fired on every later turn once it had ever
        # crossed three tool rounds.
        new_messages = list(event.new_messages or [])
        if not self._gated(new_messages):
            return
        task = asyncio.create_task(self._run(store, new_messages))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @staticmethod
    def _gated(messages: list[Message]) -> bool:
        """Whether this run did enough real work to be worth consolidating."""
        if any(
            isinstance(message, UserMessage) and _flat(message.content).startswith("/remember")
            for message in messages
        ):
            return True
        turns = sum(
            1
            for message in messages
            if isinstance(message, AssistantMessage)
            and any(isinstance(block, ToolCall) for block in message.content)
        )
        return turns >= MIN_TOOL_TURNS

    async def finish(self, timeout_s: float = 2.0) -> None:
        """Let an in-flight call land, then cancel it; shutdown never hangs."""
        pending = list(self._tasks)
        if not pending:
            return
        await asyncio.wait(pending, timeout=timeout_s)
        for task in pending:
            if not task.done():
                task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    async def run_once(self, messages: list[Message]) -> list[dict]:
        """One provider round trip; ``[]`` for anything but a clean answer."""
        store = self._runtime.memory_store
        if store is None:
            return []
        system, user = compose_memory_consolidate(
            store.format_index(), _transcript_text(messages)
        )
        agent = self._runtime.agent
        now = now_ms()
        request: list[Message] = [
            SystemMessage(content=system, timestamp=now),
            UserMessage(content=user, timestamp=now),
        ]
        options = StreamOptions(
            api_key=agent.api_key,
            thinking=None,
            max_tokens=CONSOLIDATE_MAX_TOKENS,
            session_id=agent.session_id,
        )
        stream = agent.stream_fn or stream_fn_for(agent.model)
        with usage_scope(source="memory_consolidate"):
            async for event in safe_stream(stream, agent.model, request, [], options):
                if event.type != "done":
                    continue
                return parse_candidates(_flat(event.partial.content))
        return []

    async def _run(self, store: MemoryStore, messages: list[Message]) -> None:
        try:
            candidates = await asyncio.wait_for(
                self.run_once(messages), self._timeout_s
            )
        except Exception:  # noqa: BLE001 - consolidation never disturbs the run
            return
        if not candidates:
            return
        session = (
            self._runtime.session.path.stem
            if getattr(self._runtime, "session", None) is not None
            else None
        )
        try:
            apply_candidates(store, candidates, session=session)
        except OSError:
            return  # a failed write must not surface as a run error


def attach_consolidator(runtime: object) -> MemoryConsolidator:
    """Subscribe a consolidator to ``runtime.agent``; replace any previous one."""
    consolidator = MemoryConsolidator(runtime)  # type: ignore[arg-type]
    _LIVE[runtime] = consolidator
    runtime.agent.subscribe(consolidator)  # type: ignore[attr-defined]
    return consolidator


async def close_consolidator(runtime: object) -> None:
    """Let an in-flight consolidation land, then cancel it (shutdown path)."""
    consolidator = _LIVE.pop(runtime, None)
    if consolidator is not None:
        await consolidator.finish()
