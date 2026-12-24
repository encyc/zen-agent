"""Chat-surface declarations: request models, shapes, OPS, PARTIAL, events."""

from __future__ import annotations

from typing import Any, ClassVar

from zenagent.cli.rpc.protocol._core import (
    ANY,
    BOOL,
    BOOL_LAX,
    FLOAT,
    INT,
    NUMBER_LAX,
    STRING,
    STRING_LAX,
    Field,
    NoFields,
    OpSpec,
    WireError,
    WireRequest,
    list_of,
    one_of,
    record,
    ref,
    refs,
)

# --- request models ---------------------------------------------------------

class GitChangesRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"worktree": Field(STRING)}


class GitLogRequest(WireRequest):
    """`limit`/`skip` accept ``int | float | str`` — the handler's ``int(x)``
    coercion surface — and refuse everything else, ``bool`` included."""

    FIELDS: ClassVar[dict[str, Field]] = {
        "limit": Field(NUMBER_LAX),
        "skip": Field(NUMBER_LAX),
    }

    @classmethod
    def from_payload(cls, payload: dict) -> WireRequest:
        values: dict[str, Any] = {}
        for name, field in cls.FIELDS.items():
            value = payload.get(name)
            if value is None:
                if field.required:
                    raise WireError(f"{name} is required", field=name)
                values[name] = None
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                raise WireError(f"{name} must be a number", field=name)
            values[name] = value
        return cls(values)


class GitShowRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"commit": Field(STRING, required=True)}


class GitDiffRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "path": Field(STRING, required=True),
        "staged": Field(BOOL_LAX),
        "worktree": Field(STRING),
    }


class GitPathRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"path": Field(STRING, required=True)}


class GitDiscardRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "path": Field(STRING, required=True),
        "untracked": Field(BOOL_LAX),
    }


class GitCommitRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"message": Field(STRING, required=True)}


class FsPathRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"path": Field(STRING)}


class TextRequest(WireRequest):
    """follow_up / steer: one non-empty (handler-checked) text."""

    FIELDS: ClassVar[dict[str, Field]] = {"text": Field(STRING, required=True)}


class FollowUpRequest(WireRequest):
    """follow_up: text plus optional attachments (paths or clipboard data URLs).

    The engine's continuation channel is text-only, so a follow_up naming
    images takes the controller's queue lane instead — the lane that carries
    attachments into the next turn. Without images the meaning is unchanged.
    """

    FIELDS: ClassVar[dict[str, Field]] = {
        "text": Field(STRING, required=True),
        "images": Field(list_of(STRING)),
    }


class PromptRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "text": Field(STRING, required=True),
        "images": Field(list_of(STRING)),
    }


class ModelSwitchRequest(WireRequest):
    """A model selection: ``provider/model-id`` (a bare id only when unique)."""

    FIELDS: ClassVar[dict[str, Field]] = {"model_id": Field(STRING, required=True)}


class ModeSwitchRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"mode": Field(STRING)}


class SetPrefRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "name": Field(STRING, required=True),
        "value": Field(ANY),
    }


class SessionPathRequest(WireRequest):
    """resume / delete / import: one non-empty (handler-checked) path."""

    FIELDS: ClassVar[dict[str, Field]] = {"path": Field(STRING, required=True)}


class SessionExportRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "format": Field(STRING_LAX),  # junk falls into the handler's `or "md"`
        "path": Field(STRING),
    }


class SessionPendingIdRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"pending_id": Field(INT, required=True)}


class SessionPromoteRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "pending_id": Field(INT, required=True),
        "to": Field(one_of("steer", "continue")),
    }


class SessionDequeueRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"pending_id": Field(INT)}


class SessionScopeRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "scope": Field(STRING_LAX),
        # exclude (default) | include | only; junk falls back to the
        # handler's default — a filter is an optimization, not a contract.
        "archived": Field(STRING_LAX),
    }


class SessionArchiveRequest(WireRequest):
    """archive / restore: one saved session and the resulting state."""

    FIELDS: ClassVar[dict[str, Field]] = {
        "path": Field(STRING, required=True),
        "archived": Field(BOOL, required=True),
    }


class SessionForkRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"path": Field(STRING)}


class SessionRenameRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "path": Field(STRING, required=True),
        "title": Field(STRING, required=True),
    }


class SessionPinRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "path": Field(STRING, required=True),
        "pinned": Field(BOOL, required=True),
    }


class _TranscriptPaging(WireRequest):
    """`limit`/`before` page the snapshot; a malformed cursor is ignored
    (paging is an optimization — the handler's _optional_count), not an
    error, so the model tolerates junk here."""

    FIELDS: ClassVar[dict[str, Field]] = {
        "limit": Field(INT),
        "before": Field(INT),
    }


class SecretsSetRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "name": Field(STRING, required=True),
        "value": Field(STRING, required=True),
    }


class SecretsClearRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"name": Field(STRING, required=True)}


class SecretsTestRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "scope": Field(one_of("model", "search")),
        "target": Field(STRING, required=True),
    }


class ProvidersSaveRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "kind": Field(one_of("builtin", "custom"), required=True),
        "provider_id": Field(STRING),
        "name": Field(STRING),
        "base_url": Field(STRING, required=True),
        "adapter": Field(STRING),
        "api_key": Field(STRING),
        "clear_api_key": Field(BOOL),
        "models": Field(list_of(ref("ProviderModelInput")), required=True),
    }


class ProvidersDeleteRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "provider_id": Field(STRING, required=True),
    }


class ProvidersResetRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "provider_id": Field(STRING, required=True),
        "clear_key": Field(BOOL),
    }


class ProvidersRouterSaveRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "enabled": Field(BOOL),
        "fast": Field(STRING),
        "balanced": Field(STRING),
        "strong": Field(STRING),
    }


class ProvidersFetchModelsRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "base_url": Field(STRING, required=True),
        "adapter": Field(STRING),
        "provider_id": Field(STRING),
        "api_key": Field(STRING),
    }


class SkillsNameRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"name": Field(STRING, required=True)}


class SkillsToggleRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "name": Field(STRING, required=True),
        "enabled": Field(BOOL, required=True),
    }


class LimitsSetRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "key": Field(STRING, required=True),
        "value": Field(ANY),  # coerce_value semantics: per-kind coercion
    }


class LimitsResetRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"key": Field(STRING, required=True)}


class SshIdRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"host_id": Field(STRING, required=True)}


class SshToggleRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "host_id": Field(STRING, required=True),
        "enabled": Field(BOOL, required=True),
    }


class SshImportRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "aliases": Field(list_of(STRING)),
        "enable": Field(BOOL),
    }


class SshSaveRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "host": Field(record(ANY), required=True),
    }


class PluginsIdRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"plugin": Field(STRING, required=True)}


class PluginsConfigureRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "plugin": Field(STRING, required=True),
        "values": Field(record(STRING)),
    }


class PluginsInstallRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "path": Field(STRING),
        "plugin": Field(STRING),
    }


class McpNameRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"name": Field(STRING, required=True)}


class McpAddRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "name": Field(STRING, required=True),
        "layer": Field(one_of("global", "project")),
        "command": Field(STRING),
        "url": Field(STRING),
        "transport": Field(one_of("stdio", "http")),
        "env": Field(record(STRING)),
        "headers": Field(record(STRING)),
    }


class McpLayerRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "name": Field(STRING, required=True),
        "layer": Field(one_of("global", "project")),
    }


class McpBuiltinRequest(WireRequest):
    #: ``name``, never ``id``: the envelope's ``id`` is the request correlation
    #: id and the client overwrites it on every send (see plugin's ``plugin``
    #: field for the same reason).
    FIELDS: ClassVar[dict[str, Field]] = {
        "name": Field(STRING, required=True),
        "enabled": Field(BOOL, required=True),
    }


class McpTestRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "name": Field(STRING, required=True),
        "layer": Field(STRING_LAX),
    }


class McpToggleRequest(WireRequest):
    """Switch one server on/off for the current project."""

    FIELDS: ClassVar[dict[str, Field]] = {
        "name": Field(STRING, required=True),
        "enabled": Field(BOOL, required=True),
    }


class McpScopeRequest(WireRequest):
    """Move a server's definition between the global and project layers."""

    FIELDS: ClassVar[dict[str, Field]] = {
        "name": Field(STRING, required=True),
        "layer": Field(one_of("global", "project"), required=True),
    }


class ApprovalResolutionRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "request_id": Field(STRING_LAX),  # handler str()s it
        "decision": Field(one_of("allow", "always", "deny")),
    }


class AskResolutionRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "request_id": Field(STRING_LAX),  # handler str()s it
        "answers": Field(ANY),  # (string[] | null)[]; handler validates
    }


class _JobOutputRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "job_id": Field(STRING, required=True),
    }


class _SubagentTranscriptRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "call_id": Field(STRING, required=True),
        "after": Field(INT),
        #: Whether to stream this child's live row patches (default true);
        #: ``false`` releases the watch when the panel closes.
        "watch": Field(BOOL),
    }


class MemoryCreateRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "title": Field(STRING, required=True),
        "body": Field(STRING, required=True),
    }


class MemoryUpdateRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "entry_id": Field(STRING, required=True),
        "title": Field(STRING, required=True),
        "body": Field(STRING, required=True),
    }


class MemoryDeleteRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"entry_id": Field(STRING, required=True)}


class MemoryStateRequest(WireRequest):
    """``memory_state``: read the switch, for the open project or a named one."""

    FIELDS: ClassVar[dict[str, Field]] = {"project": Field(STRING)}


class MemorySetRequest(WireRequest):
    """``memory_set``: flip this project's local override on or off."""

    FIELDS: ClassVar[dict[str, Field]] = {
        "enabled": Field(BOOL, required=True),
        "project": Field(STRING),
    }


class MetricsHistoryRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"limit": Field(INT)}


class RestoreApplyRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"run": Field(STRING)}


class BrowserInputRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "events": Field(list_of(record(ANY)), required=True),
    }


class BrowserKeyRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "event_type": Field(one_of("down", "up"), required=True),
        "key": Field(STRING, required=True),
        "code": Field(STRING),
        "modifiers": Field(ANY),
    }


class BrowserTextRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"text": Field(STRING, required=True)}


class BrowserTakeoverRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"on": Field(BOOL, required=True)}


class BrowserDialogRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "accept": Field(BOOL, required=True),
        "text": Field(STRING),
    }


class ExtRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "ns": Field(STRING, required=True),
        "op": Field(STRING, required=True),
        "params": Field(record(ANY)),
    }


# --- op registry ------------------------------------------------------------

OPS: dict[str, OpSpec] = {
    "hello": OpSpec("hello", NoFields, {"protocol_version": Field(INT)}),
    "shutdown": OpSpec("shutdown", NoFields, {}),
    "cancel": OpSpec("cancel", NoFields, {"cancelled": Field(BOOL)}),
    "tools": OpSpec("tools", NoFields, {"tools": Field(list_of(ref("ToolSummary")))}),
    "usage": OpSpec("usage", NoFields, {"usage": Field(ref("Usage"))}),
    "fs_list": OpSpec("fs_list", FsPathRequest, {
"path": Field(STRING),
"entries": Field(list_of(ref("FsEntry"))),
"truncated": Field(BOOL),
    }),
    "fs_read": OpSpec("fs_read", FsPathRequest, {"file": Field(ref("FilePayload"))}),
    "fs_exists": OpSpec("fs_exists", FsPathRequest, {
"path": Field(STRING),
"exists": Field(BOOL),
    }),
    "fs_index": OpSpec("fs_index", NoFields, {
"entries": Field(list_of(ref("IndexEntry"))),
"truncated": Field(BOOL),
    }),
    "git_worktrees": OpSpec("git_worktrees", NoFields, {
"worktree": Field(ref("WorktreeOverview")),
    }),
    "git_changes": OpSpec("git_changes", GitChangesRequest, {
"changes": Field(ref("ChangesOverview")),
    }),
    "git_log": OpSpec("git_log", GitLogRequest, {"log": Field(ref("CommitPage"))}),
    "git_show": OpSpec("git_show", GitShowRequest, {"show": Field(ref("CommitDetail"))}),
    "git_diff": OpSpec("git_diff", GitDiffRequest, {"diff": Field(ref("DiffPayload"))}),
    "git_stage": OpSpec("git_stage", GitPathRequest, {}),
    "git_unstage": OpSpec("git_unstage", GitPathRequest, {}),
    "git_discard": OpSpec("git_discard", GitDiscardRequest, {}),
    "git_commit": OpSpec(
        "git_commit",
        GitCommitRequest,
        {"hash": Field(STRING), "subject": Field(STRING)},
    ),
    "memory": OpSpec("memory", NoFields, {}, subs={
"list": OpSpec("memory", NoFields, {"entries": Field(list_of(ref("MemoryEntry")))}),
"create": OpSpec("memory", MemoryCreateRequest, {"entry": Field(ref("MemoryEntry"))}),
"update": OpSpec("memory", MemoryUpdateRequest, {"entry": Field(ref("MemoryEntry"))}),
"delete": OpSpec("memory", MemoryDeleteRequest, {"deleted": Field(BOOL)}),
"usage": OpSpec("memory", NoFields, {"usage": Field(record(ANY))}),
    }),
    "memory_state": OpSpec("memory_state", MemoryStateRequest, {
"root": Field(STRING),
"enabled": Field(BOOL),
"source": Field(STRING),
"entries": Field(INT),
    }),
    "memory_set": OpSpec("memory_set", MemorySetRequest, {
"root": Field(STRING),
"enabled": Field(BOOL),
"source": Field(STRING),
"entries": Field(INT),
    }),
    "models": OpSpec("models", NoFields, {"models": Field(list_of(ref("ModelEntry")))}),
    "status": OpSpec("status", NoFields, {
"running": Field(BOOL),
"messages": Field(INT),
"model": Field(STRING),
"model_ref": Field(STRING, optional=True),
"usage": Field(ref("Usage")),
"termination": Field(STRING, nullable=True),
"detail": Field(STRING, optional=True),
"session": Field(STRING, optional=True),
"mode": Field(one_of("plan", "ask", "auto"), optional=True),
"tools": Field(INT, optional=True),
"busy": Field(BOOL, optional=True),
"compacting": Field(BOOL, optional=True),
"follow_ups": Field(INT, optional=True),
"steering": Field(INT, optional=True),
"continuing": Field(INT, optional=True),
"cost": Field(FLOAT, optional=True),
"thinking": Field(STRING, optional=True, nullable=True),
"context_used": Field(INT, optional=True, nullable=True),
"context_window": Field(INT, optional=True, nullable=True),
"context": Field(ref("ContextReport"), optional=True, nullable=True),
"cache_hit_ratio": Field(FLOAT, optional=True, nullable=True),
"turn_ms": Field(INT, optional=True, nullable=True),
"todos": Field(list_of(record(ANY)), optional=True),
"last_error": Field(STRING, optional=True),
"pending": Field(list_of(ref("PendingMessage")), optional=True),
"jobs": Field(list_of(ref("JobView")), optional=True),
"subagents": Field(list_of(ref("SubagentView")), optional=True),
"active_subagent": Field(STRING, optional=True, nullable=True),
"subagent_cost": Field(FLOAT, optional=True),
"subagent_tokens": Field(INT, optional=True),
"goal": Field(ref("GoalView"), optional=True, nullable=True),
"status": Field(ref("RunStatusWire"), optional=True),
    }),
    "transcript": OpSpec("transcript", _TranscriptPaging, {
"transcript": Field(list_of(refs("MessageView", "ToolCallView", "DividerView"))),
"notices": Field(list_of(ref("TranscriptNotice"))),
"compactions": Field(list_of(ref("CompactionRecord")), optional=True),
"trace": Field(ref("TracePayload"), optional=True),
"hasMoreBefore": Field(BOOL, optional=True),
"total": Field(INT, optional=True),
"resident": Field(BOOL, optional=True),
    }),
    "job_output": OpSpec("job_output", _JobOutputRequest, {
        "job_id": Field(STRING),
        "status": Field(STRING),
        "command": Field(STRING),
        "output": Field(STRING),
        "exit_code": Field(INT, nullable=True),
        "duration_ms": Field(INT, nullable=True),
    }),
    "subagent_transcript": OpSpec("subagent_transcript", _SubagentTranscriptRequest, {
"available": Field(BOOL),
"transcript": Field(list_of(refs("MessageView", "ToolCallView"))),
"total": Field(INT, optional=True),
#: The last row patch this slot pushed for the call: a panel that took the
#: snapshot drops the buffered patches the snapshot already contains.
"patch_seq": Field(INT, optional=True),
    }),
    "commands": OpSpec("commands", NoFields, {
"commands": Field(list_of(ref("CommandSummary"))),
    }),
    "prompt": OpSpec("prompt", PromptRequest, {
"text": Field(STRING),
"usage": Field(ref("Usage")),
"termination": Field(STRING, nullable=True),
"detail": Field(STRING, optional=True),
"error": Field(STRING, optional=True),
"session": Field(STRING, optional=True),
    }, ok_mutable=True),
    "follow_up": OpSpec("follow_up", FollowUpRequest, {}),
    "steer": OpSpec("steer", TextRequest, {}),
    "model": OpSpec("model", ModelSwitchRequest, {
"model": Field(STRING),
"model_ref": Field(STRING, optional=True),
"reason": Field(STRING, nullable=True),
    }, ok_mutable=True),
    "mode": OpSpec("mode", ModeSwitchRequest, {
"mode": Field(STRING, optional=True),
"reason": Field(STRING, optional=True),
    }, ok_mutable=True),
    "prefs": OpSpec("prefs", NoFields, {
        "prefs": Field(record(BOOL)),
        "sandbox_mode": Field(one_of("auto", "workspace-write", "read-only", "off"), optional=True),
        "sandbox_effective": Field(one_of("off", "workspace-write", "read-only"), optional=True),
        "sandbox_backend": Field(STRING, optional=True),
        "sandbox_env_override": Field(STRING, optional=True, nullable=True),
    }),
    "set_pref": OpSpec("set_pref", SetPrefRequest, {
        "prefs": Field(record(BOOL)),
        "sandbox_mode": Field(one_of("auto", "workspace-write", "read-only", "off"), optional=True),
        "sandbox_effective": Field(one_of("off", "workspace-write", "read-only"), optional=True),
        "sandbox_backend": Field(STRING, optional=True),
        "sandbox_env_override": Field(STRING, optional=True, nullable=True),
        "apply_pending": Field(BOOL, optional=True),
    }),
    "approval": OpSpec("approval", ApprovalResolutionRequest, {}),
    "ask": OpSpec("ask", AskResolutionRequest, {}),
    "secrets": OpSpec("secrets", NoFields, {}, subs={
"list": OpSpec("secrets", NoFields, {
    "model_providers": Field(list_of(ref("SecretProviderRow"))),
    "search_providers": Field(list_of(ref("SecretProviderRow"))),
}),
"set": OpSpec("secrets", SecretsSetRequest, {}),
"clear": OpSpec("secrets", SecretsClearRequest, {}),
"test": OpSpec("secrets", SecretsTestRequest, {
    "connected": Field(BOOL),
    "message": Field(STRING),
}),
    }),
    "providers": OpSpec("providers", NoFields, {}, subs={
'router_get': OpSpec("providers", NoFields, {
    "router": Field(ref("RouterConfigView")),
}),
'router_save': OpSpec("providers", ProvidersRouterSaveRequest, {
    "router": Field(ref("RouterConfigView")),
    "apply_pending": Field(BOOL),
}),
"list": OpSpec("providers", NoFields, {
    "configured": Field(list_of(ref("ProviderItem"))),
    "available_builtins": Field(list_of(ref("ProviderPreset"))),
}),
"save": OpSpec("providers", ProvidersSaveRequest, {
    "configured": Field(list_of(ref("ProviderItem"))),
    "available_builtins": Field(list_of(ref("ProviderPreset"))),
    "model_ref": Field(STRING),
}),
"delete": OpSpec("providers", ProvidersDeleteRequest, {
    "configured": Field(list_of(ref("ProviderItem"))),
    "available_builtins": Field(list_of(ref("ProviderPreset"))),
    "model_ref": Field(STRING),
}),
"reset": OpSpec("providers", ProvidersResetRequest, {
    "configured": Field(list_of(ref("ProviderItem"))),
    "available_builtins": Field(list_of(ref("ProviderPreset"))),
    "model_ref": Field(STRING),
}),
"fetch_models": OpSpec("providers", ProvidersFetchModelsRequest, {
    "supported": Field(BOOL),
    "models": Field(list_of(STRING)),
    "message": Field(STRING),
}),
    }),
    "limits": OpSpec("limits", NoFields, {}, subs={
"get": OpSpec("limits", NoFields, {
    "path": Field(STRING),
    "project_path": Field(STRING),
    "groups": Field(list_of(STRING)),
    "knobs": Field(list_of(ref("LimitKnob"))),
    "error": Field(STRING, optional=True),
}, ok_mutable=True),
"set": OpSpec("limits", LimitsSetRequest, {}),
"reset": OpSpec("limits", LimitsResetRequest, {}),
    }),
    "skills": OpSpec("skills", NoFields, {}, subs={
"list": OpSpec("skills", NoFields, {
    "skills": Field(list_of(ref("SkillRow"))),
    "warnings": Field(list_of(STRING)),
    "notes": Field(list_of(STRING)),
}),
"rescan": OpSpec("skills", NoFields, {
    "skills": Field(list_of(ref("SkillRow"))),
    "warnings": Field(list_of(STRING)),
    "notes": Field(list_of(STRING)),
}),
"read": OpSpec("skills", SkillsNameRequest, {
    "name": Field(STRING),
    "path": Field(STRING),
    "body": Field(STRING),
    "truncated": Field(BOOL),
}),
"toggle": OpSpec("skills", SkillsToggleRequest, {
    "name": Field(STRING),
    "enabled": Field(BOOL),
    "notes": Field(list_of(STRING)),
}),
    }),
    "plugins": OpSpec("plugins", NoFields, {}, subs={
"list": OpSpec("plugins", NoFields, {
    "plugins": Field(list_of(ref("PluginRow"))),
    "catalog": Field(list_of(ref("PluginCatalogRow"))),
    "problem": Field(STRING, nullable=True),
    "apply_pending": Field(BOOL),
}),
"install": OpSpec("plugins", PluginsInstallRequest, {
    "plugins": Field(list_of(ref("PluginRow"))),
    "catalog": Field(list_of(ref("PluginCatalogRow"))),
    "problem": Field(STRING, nullable=True),
    "apply_pending": Field(BOOL),
}),
"uninstall": OpSpec("plugins", PluginsIdRequest, {
    "plugins": Field(list_of(ref("PluginRow"))),
    "catalog": Field(list_of(ref("PluginCatalogRow"))),
    "problem": Field(STRING, nullable=True),
    "apply_pending": Field(BOOL),
}),
"enable": OpSpec("plugins", PluginsIdRequest, {
    "plugins": Field(list_of(ref("PluginRow"))),
    "catalog": Field(list_of(ref("PluginCatalogRow"))),
    "problem": Field(STRING, nullable=True),
    "apply_pending": Field(BOOL),
}),
"disable": OpSpec("plugins", PluginsIdRequest, {
    "plugins": Field(list_of(ref("PluginRow"))),
    "catalog": Field(list_of(ref("PluginCatalogRow"))),
    "problem": Field(STRING, nullable=True),
    "apply_pending": Field(BOOL),
}),
"configure": OpSpec("plugins", PluginsConfigureRequest, {
    "plugins": Field(list_of(ref("PluginRow"))),
    "catalog": Field(list_of(ref("PluginCatalogRow"))),
    "problem": Field(STRING, nullable=True),
    "apply_pending": Field(BOOL),
}),
    }),
    "mcp": OpSpec("mcp", NoFields, {}, subs={
"list": OpSpec("mcp", NoFields, {
    "servers": Field(list_of(ref("McpServerRow"))),
    "builtin": Field(list_of(ref("BuiltinMcpRow"))),
    "problem": Field(STRING, nullable=True),
}),
"add": OpSpec("mcp", McpAddRequest, {
    "servers": Field(list_of(ref("McpServerRow"))),
    "problem": Field(STRING, nullable=True),
    "apply_pending": Field(BOOL),
}),
"remove": OpSpec("mcp", McpLayerRequest, {
    "servers": Field(list_of(ref("McpServerRow"))),
    "problem": Field(STRING, nullable=True),
    "apply_pending": Field(BOOL),
}),
"toggle": OpSpec("mcp", McpToggleRequest, {
    "servers": Field(list_of(ref("McpServerRow"))),
    "problem": Field(STRING, nullable=True),
    "apply_pending": Field(BOOL),
}),
"scope": OpSpec("mcp", McpScopeRequest, {
    "servers": Field(list_of(ref("McpServerRow"))),
    "problem": Field(STRING, nullable=True),
    "apply_pending": Field(BOOL),
}),
"test": OpSpec("mcp", McpTestRequest, {
    "connected": Field(BOOL),
    "tools": Field(list_of(STRING)),
    "message": Field(STRING),
}),
"builtin": OpSpec("mcp", McpBuiltinRequest, {
    "servers": Field(list_of(ref("McpServerRow"))),
    "builtin": Field(list_of(ref("BuiltinMcpRow"))),
    "problem": Field(STRING, nullable=True),
    "apply_pending": Field(BOOL),
}),
    }),
    "ssh": OpSpec("ssh", NoFields, {}, subs={
"list": OpSpec("ssh", NoFields, {
    "hosts": Field(list_of(ref("SshHostRow"))),
    "ssh_config_path": Field(STRING),
    "ssh_available": Field(BOOL),
    "problem": Field(STRING, nullable=True),
}),
"scan": OpSpec("ssh", NoFields, {
    "candidates": Field(list_of(ref("SshScanCandidate"))),
    "ssh_config_path": Field(STRING),
}),
"import": OpSpec("ssh", SshImportRequest, {
    "added": Field(list_of(STRING)),
    "skipped": Field(list_of(STRING)),
    "hosts": Field(list_of(ref("SshHostRow"))),
    "ssh_config_path": Field(STRING),
    "ssh_available": Field(BOOL),
    "problem": Field(STRING, nullable=True),
}),
"save": OpSpec("ssh", SshSaveRequest, {
    "hosts": Field(list_of(ref("SshHostRow"))),
    "ssh_config_path": Field(STRING),
    "ssh_available": Field(BOOL),
    "problem": Field(STRING, nullable=True),
}),
"toggle": OpSpec("ssh", SshToggleRequest, {
    "hosts": Field(list_of(ref("SshHostRow"))),
    "ssh_config_path": Field(STRING),
    "ssh_available": Field(BOOL),
    "problem": Field(STRING, nullable=True),
}),
"remove": OpSpec("ssh", SshIdRequest, {
    "hosts": Field(list_of(ref("SshHostRow"))),
    "ssh_config_path": Field(STRING),
    "ssh_available": Field(BOOL),
    "problem": Field(STRING, nullable=True),
}),
"test": OpSpec("ssh", SshIdRequest, {
    "connected": Field(BOOL),
    "latency_ms": Field(INT),
    "message": Field(STRING),
    "error_kind": Field(STRING, nullable=True),
}),
    }),
    "project": OpSpec("project", NoFields, {}, subs={
"relocate": OpSpec("project", NoFields, {
    "old_root": Field(STRING),
    "new_root": Field(STRING),
    "old_key": Field(STRING),
    "new_key": Field(STRING),
    "sessions": Field(INT),
    "moved": Field(INT),
}),
    }),
    "session": OpSpec("session", NoFields, {}, subs={
"current": OpSpec("session", NoFields, {"path": Field(STRING), "name": Field(STRING)}),
"list": OpSpec("session", SessionScopeRequest, {
    "scope": Field(STRING),
    "sessions": Field(list_of(ref("SessionSummary"))),
}),
"new": OpSpec("session", NoFields, {"path": Field(STRING)}),
"fork": OpSpec("session", SessionForkRequest, {
    "path": Field(STRING),
    "opened": Field(BOOL),
}),
"rename": OpSpec("session", SessionRenameRequest, {
    "path": Field(STRING),
    "title": Field(STRING),
}),
"pin": OpSpec("session", SessionPinRequest, {
    "path": Field(STRING),
    "pinned": Field(BOOL),
}),
"resume": OpSpec("session", SessionPathRequest, {"path": Field(STRING)}),
"import": OpSpec("session", SessionPathRequest, {"path": Field(STRING)}),
"undo": OpSpec("session", NoFields, {
    "dropped": Field(INT),
    "path": Field(STRING, nullable=True),
}),
"delete": OpSpec("session", SessionPathRequest, {"path": Field(STRING)}),
"archive": OpSpec("session", SessionArchiveRequest, {
    "path": Field(STRING),
    "archived": Field(BOOL),
    "archived_at": Field(FLOAT),
}),
"compact": OpSpec("session", NoFields, {
    "compacted": Field(BOOL),
    "path": Field(STRING, optional=True),
}),
"retry": OpSpec("session", NoFields, {
    "retried": Field(BOOL),
    "text": Field(STRING, optional=True),
}),
"export": OpSpec("session", SessionExportRequest, {"path": Field(STRING)}),
"promote": OpSpec("session", SessionPromoteRequest, {
    "outcome": Field(one_of("ok", "blocked_images", "not_running", "missing")),
}),
"dequeue": OpSpec("session", SessionDequeueRequest, {
    "dequeued": Field(BOOL),
    "text": Field(STRING, nullable=True),
}),
"interrupt_pending": OpSpec("session", SessionPendingIdRequest, {"sent": Field(BOOL)}),
"pending_drop": OpSpec("session", SessionPendingIdRequest, {"dropped": Field(BOOL)}),
"clear_continuations": OpSpec("session", NoFields, {"cleared": Field(INT)}),
"clear_pending": OpSpec("session", NoFields, {"cleared": Field(INT)}),
"clear_todos": OpSpec("session", NoFields, {"cleared": Field(INT)}),
    }),
    "metrics": OpSpec("metrics", NoFields, {}, subs={
        "current": OpSpec("metrics", NoFields, {
            "path": Field(STRING, nullable=True),
            "metrics": Field(record(ANY), nullable=True),
        }),
        "history": OpSpec("metrics", MetricsHistoryRequest, {
            "path": Field(STRING),
            "runs": Field(list_of(record(ANY))),
        }),
    }),
    "rewind": OpSpec("rewind", NoFields, {}, subs={
        "status": OpSpec("rewind", NoFields, {"state": Field(record(ANY))}),
        "branches": OpSpec("rewind", NoFields, {
            "branches": Field(list_of(ref("RewindBranchRow"))),
        }),
        "clear": OpSpec("rewind", NoFields, {
            "cleared": Field(BOOL),
            "state": Field(record(ANY)),
        }),
    }),
    "restore": OpSpec("restore", NoFields, {}, subs={
        "list": OpSpec("restore", MetricsHistoryRequest, {
            "runs": Field(list_of(ref("RestoreRunRow"))),
        }),
        "apply": OpSpec("restore", RestoreApplyRequest, {
            "run": Field(STRING, nullable=True),
            "restored": Field(list_of(STRING)),
            "skipped": Field(list_of(record(ANY))),
        }),
    }),
    "browser_watch": OpSpec("browser_watch", NoFields, {
        "state": Field(record(ANY)),
    }),
    "browser_unwatch": OpSpec("browser_unwatch", NoFields, {}),
    "browser_input": OpSpec("browser_input", BrowserInputRequest, {}),
    "browser_key": OpSpec("browser_key", BrowserKeyRequest, {}),
    "browser_text": OpSpec("browser_text", BrowserTextRequest, {}),
    "browser_takeover": OpSpec("browser_takeover", BrowserTakeoverRequest, {
        "state": Field(record(ANY)),
    }),
    "browser_dialog": OpSpec("browser_dialog", BrowserDialogRequest, {}),
    "ext": OpSpec("ext", ExtRequest, {
        "data": Field(record(ANY)),
    }),
}


# --- declared-but-unwired kinds (the shrink-me frontier) --------------------
#: Kinds server.py dispatches that OPS does not fully declare yet. Each entry
#: carries the reason it is still a stub; the frontier test fails if a kind
#: lands in neither map, and the generator never emits stubs.

PARTIAL: dict[str, str] = {
    "command": "dynamic slash-command result (skill submissions, command output)",
}

# --- events (flat wire truth) ----------------------------------------------
#: What `codec.serialize_event` puts on the wire: one flat object per event,
#: `type` discriminates, every other key is conditional on that type. The TS
#: side refines this into a discriminated union; the generated flat interface
#: is the wire truth it must stay compatible with.

EVENT_FIELDS: dict[str, Field] = {
    "type": Field(STRING, required=True),
    "tool_name": Field(STRING, optional=True),
    "tool_call_id": Field(STRING, optional=True),
    "is_error": Field(BOOL, optional=True),
    "assistant_event": Field(record(ANY), optional=True),
    "attempt": Field(INT, optional=True),
    "max_retries": Field(INT, optional=True),
    "delay_ms": Field(INT, optional=True),
    "model": Field(STRING, optional=True),
    "error": Field(STRING, optional=True),
    "message": Field(record(ANY), optional=True),
    "new_messages": Field(list_of(record(ANY)), optional=True),
    "args": Field(STRING, optional=True),
    "result_text": Field(STRING, optional=True),
    "result_images": Field(list_of(ref("ResultImage")), optional=True),
    "details": Field(STRING, optional=True),
    "tool_stats": Field(record(ANY), optional=True),
    "partial_result": Field(STRING, optional=True),
    "duration_ms": Field(INT, optional=True),
    "started_at": Field(INT, optional=True),
    "first_token_at": Field(INT, optional=True),
    "turns": Field(INT, optional=True),
    "compaction_reason": Field(STRING, optional=True),
    "dropped_messages": Field(INT, optional=True),
    "before_messages": Field(INT, optional=True),
    "after_messages": Field(INT, optional=True),
    # ``agent_end`` only: why the run closed and the reason behind it.
    "termination": Field(STRING, optional=True),
    "detail": Field(STRING, optional=True),
}

#: Event type literals (AgentEvent.type), for the generator's union.
EVENT_TYPES: tuple[str, ...] = (
    "agent_start",
    "agent_end",
    "turn_start",
    "turn_end",
    "message_start",
    "message_update",
    "message_end",
    "tool_execution_start",
    "tool_execution_update",
    "tool_execution_end",
    "retry_attempt",
    "context_compacted",
)


