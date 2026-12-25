"""model / mode / project / command wire handlers (mixin of RpcServer).

The domain neighbours live in their own mixins: secrets and limits in
``ops_secrets.py``, skills and mcp in ``ops_skills.py``. This module keeps
the model catalog, mode switching, project relocation and the slash-command
dispatch.
"""

from __future__ import annotations

import logging

from zenagent.app.commands.skill import SKILL_COMMAND_PREFIX, build_skill_submission
from zenagent.app.support import model_id_of, model_ref_of
from zenagent.cli.rpc import protocol
from zenagent.cli.rpc.errors import Refusal, error_frame, failure_frame
from zenagent.project import (
    project_key,
    project_key_for_session,
    relocate_project,
)
from zenagent.providers.catalog import model_ref

#: Server-side diagnostics; raw exception detail never crosses the wire.
logger = logging.getLogger(__name__)

__all__ = ["ConfigOps"]


_BOOL_PREFS: dict[str, bool] = {
    "goal_pause_on_session_switch": False,
    "keep_awake": True,
    "builtin_browser": True,
    "desktop_charts": True,
}
_SANDBOX_VALUES = ("auto", "workspace-write", "read-only", "off")

#: Prefs whose flip must reach the live runtimes. The dispatch stays a module
#: function so the branch weight never lands on ``RpcServer`` (the shape
#: budget pins that class; see docs/architecture/budget.json).
_PREF_BROADCASTS = {
    "builtin_browser": "broadcast_browser_pref_reconfigure",
    "desktop_charts": "broadcast_pref_recompose",
}


async def _broadcast_pref_change(server, request: dict, frame: dict) -> None:
    """Fan one tool-gating pref flip out to the resident slots.

    Writes ``apply_pending`` into the result frame when at least one slot is
    mid-turn and deferred the rebuild to idle. Non-set_pref frames and
    headless servers (no runtime) pass straight through.
    """
    if frame.get("type") != "result" or request.get("type") != "set_pref":
        return
    broadcast_name = _PREF_BROADCASTS.get(request.get("name"))
    if broadcast_name is None or getattr(server, "runtime", None) is None:
        return
    from zenagent.cli.rpc import ops_browser

    broadcast = getattr(ops_browser, broadcast_name)
    frame["apply_pending"] = await broadcast(server)


def _handle_prefs(request: dict, request_id) -> dict:
    """Module-level prefs/set_pref handler (keeps RpcServer WMC lean)."""
    from zenagent import settings
    from zenagent.tools.sandbox import sandbox_status

    if request.get("type") == "set_pref":
        try:
            name = protocol.SetPrefRequest.from_payload(request).name
        except protocol.WireError:
            name = request.get("name")
        if name in _BOOL_PREFS:
            settings.set_pref(str(name), bool(request.get("value")))
        elif name == "sandbox_mode":
            raw_val = request.get("value")
            if not isinstance(raw_val, str) or raw_val not in _SANDBOX_VALUES:
                return {
                    "type": "error",
                    "id": request_id,
                    "message": f"invalid sandbox_mode: {raw_val!r}",
                }
            settings.set_pref("sandbox_mode", raw_val)
        else:
            return {
                "type": "error",
                "id": request_id,
                "message": f"unknown pref: {name}",
            }
    return {
        "type": "result",
        "id": request_id,
        "ok": True,
        "prefs": {
            name: bool(settings.get_pref(name, default))
            for name, default in _BOOL_PREFS.items()
        },
        **sandbox_status(),
    }


def _switch_model(models, runtime, chat, model_id: str):
    """Switch models and clear any setup banner when recovery succeeds.

    Two boot states put a setup banner up: a model without its API key, and
    (desktop ``--no-default-model``) no model at all. A successful switch
    resolves either, so the stale banner must not outlive the fix.
    """
    had_missing_key = bool(getattr(runtime, "missing_api_key", None))
    was_modelless = getattr(runtime, "model", None) is None
    result = models.switch(model_id)
    if result.ok and (had_missing_key or was_modelless) and chat is not None:
        chat.clear_last_error()
    return result


def _build_commands_catalog(commands, runtime) -> list[dict]:
    from zenagent.app.commands.slash_args import argument_values

    catalog = []
    seen: set[str] = set()
    if commands is not None:
        for command in commands.names():
            seen.add(command.name)
            entry: dict = {
                "name": command.name,
                "description": command.description,
                "source": "builtin",
            }
            vals = [value for value, _ in argument_values(command.name)]
            if vals:
                entry["args"] = vals
            catalog.append(entry)
    if runtime is not None:
        for tpl in getattr(runtime, "templates", None) or ():
            if tpl.name in seen:
                continue
            seen.add(tpl.name)
            catalog.append(
                {
                    "name": tpl.name,
                    "description": tpl.description or "Prompt template",
                    "source": "template",
                }
            )
        for ext in (getattr(runtime, "extension_commands", None) or {}).values():
            if ext.name in seen:
                continue
            seen.add(ext.name)
            catalog.append(
                {
                    "name": ext.name,
                    "description": ext.description or "Extension command",
                    "source": "extension",
                }
            )
    return catalog


async def _dispatch_rpc_command(server, request: dict, request_id) -> bool:
    from zenagent.app.commands.dispatch import resolve_slash_input

    name = request.get("name")
    if not isinstance(name, str) or not name.strip():
        server._send(
            {
                "type": "error",
                "id": request_id,
                "code": "command_failed",
                "message": "command needs name",
            }
        )
        return True
    name = name.strip()
    argument = str(request.get("argument") or "")
    if name.startswith(SKILL_COMMAND_PREFIX):
        await server._skill_command(name, argument, request_id)
        return True
    if server.commands is None or server.runtime is None:
        server._send(
            {
                "type": "error",
                "id": request_id,
                "code": "command_failed",
                "message": "commands need a runtime",
            }
        )
        return True

    res = await resolve_slash_input(
        f"/{name} {argument}".strip(),
        runtime=server.runtime,
        commands=server.commands,
    )
    resolution_type = res.kind
    if resolution_type == "none":
        server._send(
            {
                "type": "error",
                "id": request_id,
                "code": "command_failed",
                "message": f"unknown command: {name}",
            }
        )
        return True
    if resolution_type == "prompt":
        if server.chat is None:
            server._send(
                {
                    "type": "error",
                    "id": request_id,
                    "code": "command_failed",
                    "message": "templates need a runtime",
                }
            )
            return True
        await server.chat.submit(res.prompt_text)
        server._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "command": name,
                "submitted": True,
            }
        )
        return True
    if resolution_type == "extension":
        if res.is_error:
            server._send(
                {
                    "type": "error",
                    "id": request_id,
                    "code": "command_failed",
                    "message": res.message or "command failed",
                }
            )
            return True
        server._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "command": name,
                "message": res.message,
            }
        )
        return True
    if res.is_error or res.command_result is None:
        server._send(
            failure_frame(
                request_id,
                code="command_failed",
                message="command failed",
                exc=RuntimeError(res.message or "command failed"),
                op="command",
            )
        )
        return True
    result = res.command_result
    applied_model = None
    applied_model_ref = None
    switch_error = None
    if result.model and server.models is not None:
        switch = _switch_model(server.models, server.runtime, server.chat, result.model)
        if switch.ok:
            applied_model = server.agent.model.id
            applied_model_ref = model_ref(server.agent.model)
        else:
            switch_error = switch.reason
    if result.language:
        from zenagent.i18n import set_locale

        set_locale(result.language)
    server._send(
        {
            "type": "result",
            "id": request_id,
            "ok": True,
            "command": name,
            "message": switch_error or result.message,
            "screen": result.screen,
            "target": result.target,
            "show_help": result.show_help,
            "reset_transcript": result.reset_transcript,
            "quit": result.quit,
            "appearance": result.appearance,
            "language": result.language,
            "model": applied_model,
            "model_ref": applied_model_ref,
        }
    )
    if result.quit:
        server._closed = True
        return False
    return True


class ConfigOps:
    """Mixin: see server.py for the composed RpcServer."""

    def _models_result(self, request_id) -> dict:
        """The model catalog the TUI picker renders from, over the wire."""
        entries = []
        if self.models is not None:
            from dataclasses import asdict

            entries = [asdict(entry) for entry in self.models.entries()]
        return {"type": "result", "id": request_id, "ok": True, "models": entries}

    def _commands_result(self, request_id) -> dict:
        """The built-in slash-command, template, and extension catalog."""
        return {
            "type": "result",
            "id": request_id,
            "ok": True,
            "commands": _build_commands_catalog(self.commands, self.runtime),
        }

    def _model(self, request: dict, request_id) -> bool:
        try:
            model_id = protocol.ModelSwitchRequest.from_payload(request).model_id
        except protocol.WireError:
            model_id = None
        if not isinstance(model_id, str) or not model_id.strip():
            self._send(
                {"type": "error", "id": request_id, "message": "model needs model_id"}
            )
            return True
        if self.models is None:
            self._send(
                {
                    "type": "error",
                    "id": request_id,
                    "message": "model switching needs a runtime",
                }
            )
            return True
        result = _switch_model(self.models, self.runtime, self.chat, model_id)
        switched = self.agent.model
        self._send(
            {
                "type": "result",
                "id": request_id,
                "ok": result.ok,
                "model": model_id_of(switched),
                "model_ref": model_ref_of(switched),
                "reason": result.reason,
            }
        )
        return True

    def _mode(self, request: dict, request_id) -> bool:
        try:
            mode = protocol.ModeSwitchRequest.from_payload(request).mode
        except protocol.WireError:
            mode = None
        if self.runtime is None:
            self._send(
                {
                    "type": "error",
                    "id": request_id,
                    "message": "mode switching needs a runtime",
                }
            )
            return True
        try:
            applied = self.runtime.set_mode(str(mode or ""))
        except ValueError as exc:
            # Mode validation is authored text, so keep the original result
            # shape. The raw exception (which may quote a path) is logged;
            # the reason is re-rendered from the request instead.
            logger.warning("mode switch refused: %s", exc, exc_info=True)
            from zenagent.i18n import t

            self._send(
                {
                    "type": "result",
                    "id": request_id,
                    "ok": False,
                    "reason": t("mode.unknown", mode=str(mode or "")),
                }
            )
            return True
        self._send({"type": "result", "id": request_id, "ok": True, "mode": applied})
        return True

    # -- run ----------------------------------------------------------------

    async def _project(self, request: dict, request_id) -> None:
        op = request.get("op")
        label = str(op or "")
        try:
            if op != "relocate":
                raise Refusal(f"unknown project op: {op}")
            old_root = request.get("from")
            if not isinstance(old_root, str) or not old_root.strip():
                raise Refusal("relocate needs from")
            new_root = request.get("to")
            if not isinstance(new_root, str) or not new_root.strip():
                raise Refusal("relocate needs to")
            if self.runtime is not None and project_key_for_session(
                self.runtime.session.path
            ) == project_key(old_root):
                raise Refusal(
                    "cannot relocate the open project; switch to another project first",
                    code="project_busy",
                )
            relocation = relocate_project(old_root, new_root)
        except Refusal as exc:
            # Authored validation text is safe; the code separates a busy
            # open project from a malformed relocate request.
            self._send(
                error_frame(
                    request_id,
                    str(exc),
                    exc.code or "project_invalid",
                    {"op": label},
                )
            )
            return
        except Exception as exc:  # noqa: BLE001 - a bad project op is a result, not a crash
            self._send(
                failure_frame(
                    request_id,
                    code="project_failed",
                    message="project failed",
                    exc=exc,
                    op=label,
                )
            )
            return
        self._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "old_root": relocation.old_root,
                "new_root": relocation.new_root,
                "old_key": relocation.old_key,
                "new_key": relocation.new_key,
                "sessions": relocation.sessions,
                "moved": relocation.moved,
            }
        )

    async def _prefs(self, request: dict, request_id) -> None:
        """Read or update the small allowlist of runtime preferences."""
        frame = _handle_prefs(request, request_id)
        await _broadcast_pref_change(self, request, frame)
        self._send(frame)

    # -- sessions and commands ---------------------------------------------

    async def _command(self, request: dict, request_id) -> bool:
        """Dispatch one slash command; False means ``quit`` asked to shut down."""
        return await _dispatch_rpc_command(self, request, request_id)

    async def _skill_command(self, name: str, argument: str, request_id) -> None:
        """Inject ``/skill:<name>`` as the next user turn, like the TUI does."""
        if self.runtime is None or self.chat is None:
            self._send(
                {"type": "error", "id": request_id, "message": "skills need a runtime"}
            )
            return
        templates = {template.name for template in (self.runtime.templates or [])}
        extensions = set(self.runtime.extension_commands or {})
        resolution = build_skill_submission(
            f"/{name} {argument}".strip(),
            list(self.runtime.skills or []),
            reserved_names={*templates, *extensions},
            max_body_bytes=self.runtime.limits.max_body_bytes,
        )
        if resolution is None:
            self._send(
                {
                    "type": "error",
                    "id": request_id,
                    "message": f"unknown command: {name}",
                }
            )
            return
        if resolution.error is not None:
            self._send({"type": "error", "id": request_id, "message": resolution.error})
            return
        submission = resolution.submission
        if submission is None:
            self._send(
                {
                    "type": "error",
                    "id": request_id,
                    "message": f"unknown command: {name}",
                }
            )
            return
        await self.chat.submit(submission.prompt)
        self._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "command": name,
                "message": None,
            }
        )
