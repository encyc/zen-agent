"""Leaf data types shared by slash-command modules.

Keeping ``CommandResult`` in a zero-dependency leaf lets sibling command
modules (such as ``desktop_commands``) build results without importing
``app.commands`` back in a cycle.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["CommandResult"]


@dataclass
class CommandResult:
    """What the UI should do after a command runs."""

    message: str | None = None
    screen: str | None = None
    quit: bool = False
    show_help: bool = False
    reset_transcript: bool = False
    #: When set, the frontend switches to this appearance (auto|dark|light).
    appearance: str | None = None
    #: When set, the frontend switches to this interface language.
    language: str | None = None
    #: When set, the frontend switches models (the picker and the argument path
    #: share one implementation, so both heal the same state).
    model: str | None = None
    #: Screen payload: "memory-edit" carries the entry id, "memory-add" the title prefill.
    target: str | None = None
