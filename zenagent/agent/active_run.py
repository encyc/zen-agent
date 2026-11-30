"""Which agent run a tool call belongs to.

Not to be confused with ``runtime.run_scope``: that dict records *who owns* a
run (kind, agent id) for the run ledger. This module answers a narrower
question — *which* run is executing right now — because the tools cannot see
it: ``ToolContext`` carries the call id and the tool, not the session.

A tool that keeps state across calls needs that identity. The read-before-write
fingerprints in :mod:`zenagent.tools.read_state` are the only user today: one
process serves several sessions (the desktop host keeps a slot per project),
and "this file was read" must not leak from one conversation into another.

The loop binds this for the duration of a run, so every task a tool batch
starts inside it inherits the value. Outside a run (a direct tool call in a
test or an SDK embedder) it is empty and behaves as before.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager

__all__ = ["bind", "current_id"]

_CURRENT: contextvars.ContextVar[str] = contextvars.ContextVar(
    "zenagent_active_run", default=""
)


def current_id() -> str:
    """The id of the run this call belongs to (``""`` outside a run)."""
    return _CURRENT.get()


@contextmanager
def bind(run_id: str) -> Iterator[None]:
    """Run the block as ``run_id``; nested binds restore the outer one."""
    token = _CURRENT.set(run_id or "")
    try:
        yield
    finally:
        _CURRENT.reset(token)
