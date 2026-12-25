"""Shared slash commands, skills, and single-turn ``/goal`` for ACP.

ACP sessions own a fixed ``sessionId`` and run inside an external editor UI, so:
- Session-switching or process-exit commands (``/new``, ``/clear``, ``/fork``,
  ``/quit``, ``/exit``) and local-TUI-only screens (``/hotkeys``, ``/theme``,
  ``/desktop``, ``/review``) are filtered out of ``available_commands_update``.
- ``/undo`` truncates the current transcript in place without replacing the
  session file, so it remains available.
- ``/skill:<name>`` expands through ``build_skill_submission`` and runs as a
  normal turn.
- ``/goal <objective>`` and ``/goal resume`` drive ``GoalRunner`` synchronously
  inside the active ``session/prompt`` so the client sees every turn and
  ``session/cancel`` aborts the whole goal cleanly.
"""

from __future__ import annotations

from dataclasses import dataclass

from zenagent.app.commands.dispatch import resolve_slash_input
from zenagent.app.commands.goal import run_goal_command
from zenagent.app.commands.skill import SKILL_COMMAND_PREFIX
from zenagent.app.commands.slash_args import ARG_VALUES
from zenagent.app.goal.runner import GoalRunner
from zenagent.app.goal.state import parse_goal_args
from zenagent.app.runtime.bootstrap import PreparedFrontend
from zenagent.cli.acp.mapper import stop_reason

__all__ = [
    "BLOCKED_SESSION_COMMANDS",
    "LOCAL_UI_COMMANDS",
    "UNSUPPORTED_ACP_COMMANDS",
    "SlashOutcome",
    "available_commands",
    "handle_slash_prompt",
]

#: Commands that would replace the underlying session file or exit the process.
BLOCKED_SESSION_COMMANDS = frozenset({"new", "clear", "fork", "quit", "exit"})

#: Commands that only open a local terminal UI screen with no headless text view.
LOCAL_UI_COMMANDS = frozenset({"hotkeys", "theme", "desktop", "review"})

#: Commands that require a local multi-pane/board view unavailable over ACP.
UNSUPPORTED_ACP_COMMANDS = frozenset({"swarm"})

_FILTERED_COMMANDS = (
    BLOCKED_SESSION_COMMANDS | LOCAL_UI_COMMANDS | UNSUPPORTED_ACP_COMMANDS
)


@dataclass(frozen=True)
class SlashOutcome:
    """Result of inspecting a prompt for a leading ``/`` command.

    ``handled=False`` means the caller should submit ``prompt_text`` normally.
    ``handled=True`` means the slash command already produced all updates and
    the caller should return ``response`` directly.
    """

    handled: bool
    prompt_text: str = ""
    response: dict | None = None


def available_commands(prepared: PreparedFrontend) -> list[dict]:
    """Build ACP ``available_commands_update`` command descriptors."""
    entries: list[dict] = []
    seen: set[str] = set()
    registry = prepared.commands
    if registry is not None:
        for cmd in registry.names():
            if cmd.name in _FILTERED_COMMANDS:
                continue
            seen.add(cmd.name)
            item: dict = {
                "name": cmd.name,
                "description": cmd.description,
            }
            arg_hints = [value for value, _ in ARG_VALUES.get(f"/{cmd.name}", [])]
            if arg_hints:
                item["input"] = {"hint": " | ".join(arg_hints[:6])}
            entries.append(item)
    for tpl in getattr(prepared.runtime, "templates", None) or ():
        if tpl.name in _FILTERED_COMMANDS or tpl.name in seen:
            continue
        seen.add(tpl.name)
        entries.append(
            {
                "name": tpl.name,
                "description": tpl.description or f"Template {tpl.name}",
            }
        )
    for ext in (getattr(prepared.runtime, "extension_commands", None) or {}).values():
        if ext.name in _FILTERED_COMMANDS or ext.name in seen:
            continue
        seen.add(ext.name)
        entries.append(
            {
                "name": ext.name,
                "description": ext.description or f"Extension command {ext.name}",
            }
        )
    for skill in getattr(prepared.runtime, "skills", []) or []:
        name = getattr(skill, "name", None)
        if not isinstance(name, str) or not name:
            continue
        desc = getattr(skill, "description", "") or f"Run skill {name}"
        entries.append(
            {
                "name": f"{SKILL_COMMAND_PREFIX}{name}",
                "description": desc,
                "input": {"hint": "optional arguments"},
            }
        )
    return entries


def _parse_slash(text: str) -> tuple[str, str] | None:
    stripped = text.strip()
    if not stripped.startswith("/") or len(stripped) < 2:
        return None
    body = stripped[1:]
    parts = body.split(None, 1)
    name = parts[0].strip()
    if not name:
        return None
    arg = parts[1].strip() if len(parts) > 1 else ""
    return name, arg


def _emit_text(session, text: str) -> None:
    if not text:
        return
    session._emit(
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": text},
        }
    )


async def _handle_goal(session, arg: str, images) -> dict:
    try:
        parsed = parse_goal_args(arg)
    except ValueError as exc:
        _emit_text(session, f"goal usage error: {exc}")
        return {"stopReason": "end_turn"}

    if parsed.action in ("status", "pause", "clear"):
        msg = run_goal_command(
            arg,
            session.runtime.goal,
            start_goal=lambda *a, **kw: "",
            resume_goal=lambda: None,
        )
        _emit_text(session, msg)
        return {"stopReason": "end_turn"}

    runner = GoalRunner(session.runtime)
    if parsed.action == "resume":
        view = await runner.run_to_completion(
            resume_existing=True,
            trust_persisted_check=True,
            images=images,
        )
    else:
        view = await runner.run_to_completion(
            objective=parsed.objective,
            check=parsed.check,
            images=images,
        )

    termination = session.runtime.agent.termination
    if view is not None:
        summary = f"\n\n[goal {view.status}: {view.turns_used} turn(s)]"
        detail = getattr(view, "detail", None) or getattr(view, "last_check_output", None)
        if detail:
            summary += f" {detail}"
        _emit_text(session, summary)
    if session._cancel_requested or termination == "aborted":
        return {"stopReason": "cancelled"}
    return {"stopReason": stop_reason(termination)}


async def handle_slash_prompt(
    session, text: str, images=None
) -> SlashOutcome:
    """Handle leading ``/`` commands, ``/skill:<name>``, templates, and extensions."""
    parsed = _parse_slash(text)
    if parsed is not None and parsed[0] == "goal":
        response = await _handle_goal(session, parsed[1], images)
        return SlashOutcome(handled=True, response=response)

    before_mode = session.runtime.mode
    before_model = session.services.models.current_ref()
    before_thinking = session.runtime.agent.thinking

    res = await resolve_slash_input(
        text,
        runtime=session.runtime,
        commands=session.prepared.commands,
        blocked_names=_FILTERED_COMMANDS,
    )
    if res.kind == "none":
        return SlashOutcome(handled=False, prompt_text=text)
    if res.kind == "prompt":
        return SlashOutcome(handled=False, prompt_text=res.prompt_text)
    if res.kind == "blocked":
        name = res.command_name
        if name in BLOCKED_SESSION_COMMANDS:
            _emit_text(
                session,
                f"/{name} is managed by the ACP client. Use your editor's session "
                "controls (session/new, session/fork, or session/close) instead.",
            )
        elif name in LOCAL_UI_COMMANDS:
            _emit_text(
                session,
                f"/{name} is only available in the interactive terminal UI.",
            )
        elif name in UNSUPPORTED_ACP_COMMANDS:
            _emit_text(
                session,
                f"/{name} requires a local swarm board and is unavailable over ACP. "
                "Use Desktop, TUI, or REPL instead.",
            )
        else:
            _emit_text(session, res.message)
        return SlashOutcome(handled=True, response={"stopReason": "end_turn"})
    if res.kind == "extension":
        if res.is_error:
            _emit_text(session, f"/{res.command_name}: {res.message or 'failed'}")
        else:
            _emit_text(session, res.message or f"/{res.command_name} completed.")
        return SlashOutcome(handled=True, response={"stopReason": "end_turn"})

    name = res.command_name
    result = res.command_result
    if res.is_error or result is None:
        _emit_text(session, res.message or f"/{name} failed.")
        return SlashOutcome(handled=True, response={"stopReason": "end_turn"})
    if result.model:
        switch = session.services.models.switch(result.model)
        if switch.ok:
            _emit_text(session, f"Switched model to {switch.ref}.")
        else:
            _emit_text(session, switch.reason or f"Failed to switch to {result.model}")
    elif result.show_help:
        lines = [
            f"/{cmd['name']} — {cmd['description']}"
            for cmd in available_commands(session.prepared)
        ]
        _emit_text(session, "\n".join(lines))
    elif result.message:
        _emit_text(session, result.message)
    elif result.screen:
        _emit_text(
            session,
            f"/{name} opens an interactive panel ({result.screen}) not available over ACP.",
        )
    else:
        _emit_text(session, f"/{name} completed.")

    if session.runtime.mode != before_mode:
        session._emit(
            {
                "sessionUpdate": "current_mode_update",
                "currentModeId": session.runtime.mode,
            }
        )
    if (
        session.runtime.mode != before_mode
        or session.services.models.current_ref() != before_model
        or session.runtime.agent.thinking != before_thinking
        or name == "sandbox"
    ):
        session._emit(
            {
                "sessionUpdate": "config_option_update",
                "configOptions": session.config_options(),
            }
        )
    return SlashOutcome(handled=True, response={"stopReason": "end_turn"})
