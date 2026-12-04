"""Extensions: user Python modules that add tools, commands and prompt text.

An extension is a module exposing ``register(api)``:

    def register(api):
        api.register_tool(my_tool)
        api.register_command("hello", "say hi", handler)
        api.add_system_prompt("This project uses tabs.")
        api.on("agent_end", lambda event: ...)

Extensions load from ``~/.zenagent/extensions/*.py`` (name order, every frontend)
and from what the config or ``--extension`` names. A dropped file is how another
program integrates — a host that watches the run, for instance — without editing
the user's config. Loading is isolated: a broken module is skipped with a
warning instead of taking the session down.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from zenagent import project
from zenagent.agent.protocol import AgentTool

__all__ = [
    "ExtensionAPI",
    "ExtensionCommand",
    "LoadedExtensions",
    "discover_extension_paths",
    "extensions_directory",
    "load_extensions",
]


@dataclass
class ExtensionCommand:
    """A slash command contributed by an extension."""

    name: str
    description: str
    handler: Callable


class ExtensionAPI:
    """The surface handed to an extension's ``register(api)`` function.

    Deliberately narrow: extensions cannot reach into the agent loop, they can
    only contribute tools, commands, prompt text and event listeners.
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self.tools: list[AgentTool] = []
        self.commands: dict[str, ExtensionCommand] = {}
        self.prompt_fragments: list[str] = []
        #: Named prompt sections: re-registering a section replaces its text
        #: in place, so a reloaded extension updates instead of duplicating.
        self.sections: dict[str, str] = {}
        self.hooks: dict[str, list[Callable]] = {}

    def register_tool(self, tool: AgentTool) -> None:
        self.tools.append(tool)

    def register_command(self, name: str, description: str, handler: Callable) -> None:
        self.commands[name] = ExtensionCommand(name=name, description=description, handler=handler)

    def add_system_prompt(self, text: str, *, section: str | None = None) -> None:
        """Contribute system prompt text.

        Without ``section`` the text joins the anonymous fragments (legacy
        behavior). With ``section``, the text replaces that named section in
        place — same section, same slot — keeping the assembled prompt stable
        for everything registered before it.
        """
        cleaned = text.strip()
        if not cleaned:
            return
        if section is None:
            self.prompt_fragments.append(cleaned)
        else:
            self.sections[section] = cleaned

    def on(self, event_type: str, callback: Callable[[Any], None]) -> None:
        self.hooks.setdefault(event_type, []).append(callback)


@dataclass
class LoadedExtensions:
    """Everything the enabled extensions contributed."""

    tools: list[AgentTool] = field(default_factory=list)
    commands: dict[str, ExtensionCommand] = field(default_factory=dict)
    prompt_fragments: list[str] = field(default_factory=list)
    #: Named sections in first-registration order; a later file claiming an
    #: existing section keeps the first registration (with a warning), so the
    #: assembled prompt never reorders across reloads.
    sections: dict[str, str] = field(default_factory=dict)
    hooks: dict[str, list[Callable]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    #: Every file that actually loaded, in load order (discovered ones included).
    paths: list[Path] = field(default_factory=list)

    @property
    def prompt_text(self) -> str:
        """The anonymous prompt fragments joined. Named sections render
        through their own channel (:attr:`sections`) and must never be
        joined in here too, or the assembled prompt says everything twice."""
        if not self.prompt_fragments:
            return ""
        return "\n\n".join(self.prompt_fragments)

    def __bool__(self) -> bool:
        return bool(
            self.tools or self.commands or self.prompt_fragments or self.sections or self.hooks
        )


def extensions_directory() -> Path:
    """Where a host program drops its own extension (``~/.zenagent/extensions``)."""
    return project.zenagent_home() / "extensions"


def discover_extension_paths() -> list[Path]:
    """The extension files a run always loads, in name order.

    One directory, not a config key: another program can add and remove its file
    without rewriting a config the user owns.
    """
    directory = extensions_directory()
    if not directory.is_dir():
        return []
    return sorted(path for path in directory.glob("*.py") if path.is_file())


def load_extensions(paths: list[str | Path]) -> LoadedExtensions:
    """Import each extension module and merge what it registered."""
    loaded = LoadedExtensions()
    ordered: list[str | Path] = [*discover_extension_paths(), *paths]
    seen: set[Path] = set()
    for position, raw_path in enumerate(ordered):
        path = Path(raw_path).expanduser().resolve()
        if path in seen or not path.is_file():
            if path not in seen:
                loaded.warnings.append(f"{path}: not found")
            continue
        seen.add(path)
        module_name = f"zenagent_extension_{path.stem}_{position}"
        api = ExtensionAPI(path.stem)
        try:
            spec = importlib.util.spec_from_file_location(module_name, path)
            if spec is None or spec.loader is None:
                raise ImportError("cannot create a module spec")
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
            register = getattr(module, "register", None)
            if not callable(register):
                raise AttributeError(  # noqa: TRY004 - a missing attribute is not a type error
                    "extension has no register(api) function"
                )
            register(api)
            loaded.paths.append(path)
        except Exception as exc:  # noqa: BLE001 - one bad extension must not break the session
            sys.modules.pop(module_name, None)
            loaded.warnings.append(f"{path}: {type(exc).__name__}: {exc}")
            continue

        loaded.tools.extend(api.tools)
        for name, command in api.commands.items():
            if name in loaded.commands:
                loaded.warnings.append(
                    f"{path}: command {name!r} already registered (keeping the first)"
                )
                continue
            loaded.commands[name] = command
        loaded.prompt_fragments.extend(api.prompt_fragments)
        for section, text in api.sections.items():
            if section in loaded.sections:
                loaded.warnings.append(
                    f"{path}: section {section!r} already registered (keeping the first)"
                )
                continue
            loaded.sections[section] = text
        for event_type, callbacks in api.hooks.items():
            loaded.hooks.setdefault(event_type, []).extend(callbacks)
    return loaded
