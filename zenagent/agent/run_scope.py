"""Which agent run a tool call belongs to.

The kernel owns the run and the tools cannot see it: ``ToolContext`` carries
the call id and the tool, not the session. A tool that keeps state across
calls (the read-before-write fingerprints in
:mod:`zenagent.tools.read_state`) needs the run's identity, though — one
process serves several sessions (the desktop host keeps a slot per project),
and "this file was read" must not leak from one conversation into another.

The loop opens this scope for the duration of a run, so every task a tool
batch starts inside it inherits the value. Outside a run (a direct tool call
in a test or an SDK embedder) the scope is empty and behaves as before.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager

__all__ = ["current_scope", "scope"]

_CURRENT: contextvars.ContextVar[str] = contextvars.ContextVar(
    "zenagent_run_scope", default=""
)


def current_scope() -> str:
    """The id of the run this call belongs to (``""`` outside a run)."""
    return _CURRENT.get()


@contextmanager
def scope(name: str) -> Iterator[None]:
    """Run the block under ``name``; nested scopes restore the outer one."""
    token = _CURRENT.set(name or "")
    try:
        yield
    finally:
        _CURRENT.reset(token)
