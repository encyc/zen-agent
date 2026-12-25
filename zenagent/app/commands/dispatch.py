"""Unified slash-command, skill, template, and extension resolution across surfaces."""

from __future__ import annotations

import inspect
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, Literal

from zenagent.app.commands.skill import build_skill_submission
from zenagent.app.commands.types import CommandResult
from zenagent.templates import expand

__all__ = [
    "SlashResolution",
    "execute_extension_command",
    "parse_slash",
    "resolve_slash_input",
]


@dataclass(frozen=True)
class SlashResolution:
    """Normalized outcome of resolving user input across TUI, REPL, RPC, and ACP."""

    kind: Literal["none", "prompt", "command", "extension", "blocked"]
    prompt_text: str = ""
    command_name: str = ""
    argument: str = ""
    command_result: CommandResult | None = None
    message: str = ""
    is_error: bool = False


def parse_slash(text: str) -> tuple[str, str] | None:
    """Parse leading ``/<name> [argument]``, or ``None`` if not a slash line."""
    stripped = text.strip()
    if not stripped.startswith("/") or len(stripped) < 2:
        return None
    name, _, argument = stripped[1:].partition(" ")
    name = name.strip()
    if not name:
        return None
    return name, argument.strip()


async def execute_extension_command(
    command: Any, argument: str, runtime: Any
) -> tuple[str, bool]:
    """Run an extension slash command safely, returning ``(message, is_error)``."""
    try:
        result = command.handler(runtime.agent, argument)
        if inspect.isawaitable(result):
            result = await result
    except Exception as exc:  # noqa: BLE001 - an extension must not kill the host
        return str(exc), True
    return (str(result) if result else ""), False


async def resolve_slash_input(
    text: str,
    *,
    runtime: Any,
    commands: Any | None = None,
    blocked_names: Collection[str] = (),
    prompt_only: bool = False,
    templates_first: bool = False,
) -> SlashResolution:
    """Resolve user input with deterministic priority across all interactive surfaces.

    Priority:
    1. Mid-sentence or leading ``/skill:<name>`` (respecting ``reserved_names``).
    2. Non-``/`` text -> ``kind="none"``.
    3. Leading ``/<name> [arg]``:
       - ``blocked_names`` (unless ``prompt_only``) -> ``kind="blocked"``
       - ``commands`` (unless ``prompt_only``) -> ``kind="command"``
       - ``runtime.templates`` -> ``kind="prompt"`` (expanded)
       - ``runtime.extension_commands`` (unless ``prompt_only``) -> ``kind="extension"``
       - Unmatched -> ``kind="none"``
    """
    templates = {tpl.name: tpl for tpl in (getattr(runtime, "templates", None) or [])}
    extension_commands = getattr(runtime, "extension_commands", None) or {}
    cmd_names = (
        {cmd.name for cmd in commands.names()}
        if commands is not None and hasattr(commands, "names")
        else set()
    )

    if "/skill:" in text:
        limits = getattr(runtime, "limits", None)
        max_bytes = getattr(limits, "max_body_bytes", None)
        kwargs: dict[str, Any] = {
            "reserved_names": {*cmd_names, *templates, *extension_commands},
        }
        if isinstance(max_bytes, int) and max_bytes > 0:
            kwargs["max_body_bytes"] = max_bytes
        skill_res = build_skill_submission(
            text,
            list(getattr(runtime, "skills", None) or []),
            **kwargs,
        )
        if skill_res is not None:
            if skill_res.error is not None:
                return SlashResolution(
                    kind="blocked",
                    message=skill_res.error,
                    is_error=True,
                )
            if skill_res.submission is not None:
                return SlashResolution(
                    kind="prompt",
                    prompt_text=skill_res.submission.prompt,
                )

    parsed = parse_slash(text)
    if parsed is None:
        return SlashResolution(kind="none", prompt_text=text)
    name, argument = parsed

    if not prompt_only and name in blocked_names:
        return SlashResolution(
            kind="blocked",
            command_name=name,
            argument=argument,
            message=f"/{name} is not available on this surface.",
        )

    if templates_first:
        template = templates.get(name)
        if template is not None:
            return SlashResolution(
                kind="prompt",
                command_name=name,
                argument=argument,
                prompt_text=expand(template.body, argument),
            )

    if not prompt_only and commands is not None and commands.get(name) is not None:
        try:
            result = await commands.dispatch(name, argument)
        except Exception as exc:  # noqa: BLE001 - surface handles error cleanly
            return SlashResolution(
                kind="command",
                command_name=name,
                argument=argument,
                message=str(exc),
                is_error=True,
            )
        return SlashResolution(
            kind="command",
            command_name=name,
            argument=argument,
            command_result=result,
        )

    template = templates.get(name)
    if template is not None:
        return SlashResolution(
            kind="prompt",
            command_name=name,
            argument=argument,
            prompt_text=expand(template.body, argument),
        )

    if not prompt_only:
        extension = extension_commands.get(name)
        if extension is not None:
            message, is_error = await execute_extension_command(
                extension, argument, runtime
            )
            return SlashResolution(
                kind="extension",
                command_name=name,
                argument=argument,
                message=message,
                is_error=is_error,
            )

    return SlashResolution(
        kind="none",
        command_name=name,
        argument=argument,
        prompt_text=text,
    )
