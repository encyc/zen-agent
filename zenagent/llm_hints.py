"""Model-compressed skill hints: a JSON cache, one background call per skill.

The routing hint in the system prompt is what the model reads to decide whether
a skill applies. :func:`zenagent.skills.routing_hint` produces a deterministic
preview from the description itself — cheap, offline, always available — but it
is still the author's prose cut short. A small model call can say the same thing
in fewer words focused on *when*, which is what omp does with its
``compress-description`` step.

This module owns that cache and the background call:

* **The preview is the fallback, never the blocker.** A session start uses
  whatever is cached and fires the missing calls in the background; the next
  session (or an in-flight ``/reload``) picks up the results. A provider error
  leaves the preview in place — compression is a quality improvement, so it may
  never break or delay a run.
* **Keyed by content, not by path.** A description edit must invalidate its own
  entry; two skills with the same text share one hint.
* **One file, atomically replaced.** ``~/.zenagent/skill-hints.json`` is a cache:
  a corrupt file is discarded rather than repaired, and a failed write is
  ignored.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import tempfile
from pathlib import Path
from typing import Protocol

from zenagent.clock import now_ms
from zenagent.prompts import compose_skill_hint
from zenagent.providers.registry import safe_stream, stream_fn_for
from zenagent.providers.stream_options import StreamOptions
from zenagent.skills import Skill, routing_hint
from zenagent.types import Message, SystemMessage, TextContent, UserMessage
from zenagent.usage_hook import usage_scope


class _AgentHost(Protocol):
    @property
    def agent(self): ...

_log = logging.getLogger(__name__)

__all__ = [
    "HINT_MAX_TOKENS",
    "HINT_TIMEOUT_S",
    "HintCache",
    "cache_path",
    "clean_hint",
    "hint_for",
]

#: Output budget for one compression: a hint, not a paragraph.
HINT_MAX_TOKENS = 96

#: Wall clock per call. A slow gateway must not pile up background tasks.
HINT_TIMEOUT_S = 20.0

#: Longest description worth sending; longer ones are cut (the hint is short).
_DESCRIPTION_LIMIT = 4000

#: Labels and wrappers a model may still emit despite the prompt.
_PREFIXES = ("hint:", "routing hint:", "提示：", "技能提示：", "描述：")
_WRAPPERS = "\"'“”‘’「」『』`*"


def cache_path(home: Path | None = None) -> Path:
    """Where the cache lives: machine-wide, next to the other zen state."""
    if home is not None:
        return home / "skill-hints.json"
    from zenagent.project import zenagent_home

    return zenagent_home() / "skill-hints.json"


def clean_hint(raw: str, limit: int) -> str:
    """One model reply -> a single hint line; ``""`` means give up."""
    lines = [line.strip() for line in raw.strip().splitlines() if line.strip()]
    if not lines:
        return ""
    text = lines[0]
    lowered = text.lower()
    for prefix in _PREFIXES:
        if lowered.startswith(prefix):
            text = text[len(prefix) :].strip()
            break
    text = text.strip(_WRAPPERS).strip().rstrip("。．.！!?？,，;；")
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;，；-—") + "…"
    return text


def _fingerprint(description: str, limit: int) -> str:
    digest = hashlib.sha256(description.encode("utf-8")).hexdigest()[:16]
    return f"{limit}:{digest}"


class HintCache:
    """The on-disk hint table, plus the calls that fill it.

    Scoped to one runtime because the calls go through its provider: the cache
    file is shared, the credentials are not.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._entries: dict[str, str] | None = None
        self._inflight: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        #: Descriptions a compression already tried and failed on this process.
        #:
        #: Without it a dead provider re-queues the whole library on every
        #: ``recompose`` (every prompt, every reload) — the cache still looks
        #: empty because nothing was stored, so the "missing" check alone can
        #: never tell "not tried yet" from "tried and failed".
        self._failed: set[str] = set()

    # -- storage ------------------------------------------------------------

    @property
    def path(self) -> Path:
        if self._path is None:
            self._path = cache_path()
        return self._path

    def _load(self) -> dict[str, str]:
        if self._entries is not None:
            return self._entries
        entries: dict[str, str] = {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # A cache: absent, unreadable, or corrupt all mean "empty".
            self._entries = entries
            return entries
        if isinstance(raw, dict):
            hints = raw.get("hints")
            if isinstance(hints, dict):
                entries = {
                    str(key): str(value)
                    for key, value in hints.items()
                    if isinstance(value, str) and value
                }
        self._entries = entries
        return entries

    def _save(self) -> None:
        entries = self._load()
        payload = json.dumps(
            {"version": 1, "updated_at": now_ms(), "hints": entries},
            ensure_ascii=False,
            indent=0,
            sort_keys=True,
        )
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle, name = tempfile.mkstemp(
                dir=self.path.parent, prefix=f".{self.path.name}."
            )
            with open(handle, "w", encoding="utf-8") as stream:
                stream.write(payload)
            Path(name).replace(self.path)
        except OSError:
            # Losing the cache costs one re-compression, never correctness.
            pass

    # -- lookup -------------------------------------------------------------

    def get(self, description: str, limit: int) -> str:
        """The cached hint, or ``""`` when there is none yet."""
        return self._load().get(_fingerprint(description, limit), "")

    def store(self, description: str, limit: int, hint: str) -> None:
        if not hint:
            return
        self._load()[_fingerprint(description, limit)] = hint
        self._save()

    def prune(self, live: set[str]) -> None:
        """Drop entries whose description is no longer installed."""
        entries = self._load()
        stale = [key for key in entries if key not in live]
        if not stale:
            return
        for key in stale:
            del entries[key]
        self._save()

    # -- background fill ----------------------------------------------------

    def schedule(self, runtime: _AgentHost, skills: list[Skill], limit: int) -> int:
        """Start compression for the skills that need one; returns the count.

        Only skills with no cached hint *and* no failed attempt are scheduled, so
        an unreachable provider costs one round of calls per process rather than
        one per prompt. Callers reach here from synchronous code (``recompose``
        runs inside a prompt handler), so no loop means no scheduling instead of
        an exception out of the prompt path.
        """
        if not skills:
            return 0
        missing = [
            skill
            for skill in skills
            if self.get(skill.description, limit) == ""
            and (key := _fingerprint(skill.description, limit)) not in self._inflight
            and key not in self._failed
        ]
        if not missing:
            return 0
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            # No loop: nothing may be started, and nothing is marked, so a later
            # call from async context still gets its turn.
            return 0
        # Claim the keys *before* the task starts: ``create_task`` does not run
        # it until the loop yields, so two synchronous schedules in one tick
        # would otherwise both see the same work as missing.
        keys = {_fingerprint(skill.description, limit) for skill in missing}
        self._inflight |= keys
        task = asyncio.create_task(self._run(runtime, missing, limit, keys))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return len(missing)

    async def finish(self, timeout_s: float = 2.0) -> None:
        """Let queued calls land, then cancel them; shutdown never hangs."""
        pending = list(self._tasks)
        if not pending:
            return
        await asyncio.wait(pending, timeout=timeout_s)
        for task in pending:
            if not task.done():
                task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    async def _run(
        self, runtime: _AgentHost, skills: list[Skill], limit: int, keys: set[str]
    ) -> None:
        try:
            for skill in skills:
                key = _fingerprint(skill.description, limit)
                hint = await self._compress(runtime, skill, limit)
                if hint:
                    self.store(skill.description, limit, hint)
                else:
                    # Remember the failure for this process: retrying a dead
                    # provider on every prompt buys nothing and costs latency.
                    self._failed.add(key)
        except Exception:  # noqa: BLE001 - a hint is never worth failing a run
            # The task is fire-and-forget, so an escaping exception would be
            # reported as "never retrieved" and lost. Compressing nothing is the
            # whole failure mode, and the preview stays in place. The remaining
            # keys are marked failed for the same reason as a per-skill miss.
            self._failed |= keys
            _log.debug("skill hint compression failed", exc_info=True)
        finally:
            self._inflight -= keys

    async def _compress(self, runtime: _AgentHost, skill: Skill, limit: int) -> str:
        agent = runtime.agent
        system, user = compose_skill_hint(
            skill.name, skill.description[:_DESCRIPTION_LIMIT]
        )
        now = now_ms()
        request: list[Message] = [
            SystemMessage(content=system, timestamp=now),
            UserMessage(content=user, timestamp=now),
        ]
        options = StreamOptions(
            api_key=agent.api_key,
            thinking=None,
            max_tokens=HINT_MAX_TOKENS,
            session_id=agent.session_id,
        )
        stream = agent.stream_fn or stream_fn_for(agent.model)

        async def collect() -> str:
            with usage_scope(source="llm_hints"):
                async for event in safe_stream(stream, agent.model, request, [], options):
                    if event.type != "done":
                        continue
                    text = "".join(
                        block.text
                        for block in event.partial.content
                        if isinstance(block, TextContent)
                    )
                    return clean_hint(text, limit)
            return ""

        try:
            return await asyncio.wait_for(collect(), HINT_TIMEOUT_S)
        except Exception:  # noqa: BLE001 - a hint is never worth failing a run
            return ""


def hint_for(
    skill: Skill, cache: HintCache | None, limit: int
) -> str:
    """The best hint available *now*: the model's, else the deterministic one."""
    if cache is not None:
        cached = cache.get(skill.description, limit)
        if cached:
            return cached
    return routing_hint(skill.description, limit)
