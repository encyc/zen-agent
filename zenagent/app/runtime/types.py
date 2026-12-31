"""Leaf data types and structural protocols shared across ``zenagent.app``.

Keeping ``RuntimeOptions`` and the narrow structural protocols here lets helper
slices (``embedding``, ``limits_apply``, ``plugin_wiring``, ``skills_recompose``,
``title``, ``compaction_chat``, ``goal_chat``, ``runtime_assembly``) stay
strictly acyclic with respect to ``app.runtime`` and ``app.chat``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from zenagent.app.runtime.agent_profile import AgentProfile

if TYPE_CHECKING:
    from zenagent.app.runtime.app_spec import ZenAppSpec

__all__ = ["ChatLike", "RuntimeLike", "RuntimeOptions"]


@dataclass
class RuntimeOptions:
    """Everything bootstrap needs; plain values so any frontend can build it."""

    #: Working/project directory this runtime is scoped to. ``None`` keeps the
    #: historical behaviour: discover from the process cwd.
    root: Path | str | None = None
    model_id: str | None = None
    #: Desktop opt-in: when no model was chosen explicitly (``--model``, the
    #: saved ``default_model``, a profile override), boot with **no model
    #: selected** instead of falling back to the catalog default. A send then
    #: fails with the no-model notice until ``/model`` (or the picker) picks
    #: one; frontends without this flag keep the historical default fallback.
    #: Constraint: the agent loop resolves the stream from the selected model
    #: (``stream_fn_for``), which raises the typed no-model error. An embedder
    #: that also pins ``Agent.stream_fn`` bypasses that resolution and would
    #: receive ``None`` — embed a real model instead.
    no_default_model: bool = False
    thinking: str | None = None
    resume: Path | str | None = None
    #: Role-side assembly: identity and capability policy. Generic run knobs
    #: stay on this dataclass; the profile owns what used to be role flags.
    profile: AgentProfile = field(default_factory=AgentProfile)
    mcp_file: Path | None = None
    mcp_servers: list[str] | None = None
    extension_paths: list[str] = field(default_factory=list)
    read_only: bool = False
    allow_dangerous: bool = False
    allow_outside: list[str] = field(default_factory=list)
    allow_destructive: bool = False
    allow_protected: bool = False
    #: Process-level OS sandbox override (``--sandbox``): ``None`` defers to
    #: ``ZENAGENT_SANDBOX`` / ``settings.json`` ``prefs.sandbox_mode`` / ``auto``.
    sandbox_mode: str | None = None
    mode: str | None = None
    retries: int = 0
    #: Explicit key override (REPL/SDK embedders); skips the catalog lookup.
    api_key: str | None = None
    #: JSONL trace of turns/tool calls (``--trace``).
    trace: Path | str | None = None
    #: Per-run metrics JSONL (``--metrics``).
    metrics: Path | None = None
    #: Automatic compaction toggle (``--no-auto-compact``).
    auto_compact: bool = True
    #: Explicit tool list (embedding/test seam); ``None`` = compose the default.
    tools: list | None = None
    #: Retry cadence for late MCP servers.
    mcp_retry_interval_s: float = 10.0
    #: Host-supplied system prompt: replaces the base blocks entirely
    #: (``AgentProfile.extra_prompt`` still appends). ``None`` keeps the
    #: coding-agent prompt.
    system_prompt: str | None = None
    #: Project memory for this run. ``None`` defers to the pref / project
    #: config chain (``zenagent.app.runtime.memory_switch``); the resolved value and
    #: its provenance land on the Runtime so the tool list and the prompt
    #: cannot disagree about whether memory is on.
    memory: bool | None = None
    #: Host-pinned session file. Existing → resume; missing → a lazy new
    #: session at this path (a leading ``~`` expands). Mutually exclusive
    #: with ``resume``.
    session_path: Path | str | None = None
    #: ``False`` skips the coding-agent scaffolding an unattended host never
    #: uses: journal backups, the task tool and the auto-titler/skill-hint
    #: caches. The refcounted job manager and LSP clients stay acquired — the
    #: bash/lsp tools create them lazily, so skipping the acquire would leave
    #: them unreleased.
    coding_scaffolding: bool | None = None
    #: Desktop-only opt-in: claim a default Playwright MCP server and mirror
    #: its headless Chrome inside the right panel.
    builtin_browser: bool = False
    #: Desktop-only opt-in: register the ``render_chart`` tool so the model can
    #: hand the desktop UI a chart spec. The persisted pref
    #: (``prefs.desktop_charts``) is the second gate; every non-desktop entry
    #: stays ``False`` here and never sees the tool.
    desktop_charts: bool = False
    #: Downstream application assembly specification (None = default coding agent).
    app: ZenAppSpec | None = None


class RuntimeLike(Protocol):
    """Structural type for ``app.runtime.Runtime`` used by helper slices."""

    root: Path
    cwd: Path
    profile: AgentProfile
    user_config: Any
    catalog: Any
    model: Any
    missing_api_key: str | None
    gate: Any
    agent: Any
    session: Any
    guard: Any
    goal: Any
    rewind: Any
    mcp: Any
    journal: Any
    tracer: Any
    trace_path: str | None
    metrics_path: Path | None
    hint_cache: Any
    auto_titler: Any
    ask_tool: Any
    todo_tool: Any
    subagent_tools: Any
    tool_registry: Any
    artifact_sink: Any
    subagent_observer: Any
    memory_enabled: bool
    memory_source: str
    memory_store: Any
    skills: list[Any]
    templates: list[Any]
    hooks: Any
    extension_files: list[Any]
    extension_commands: dict[str, Any]
    plugin_statuses: dict[str, str]
    warnings: list[str]
    auto_compact: bool
    _mode: str
    _options: Any
    _base_prompt: Any
    prompt_report: Any
    _base_tools: list[Any]
    _custom_tools: list[Any] | None
    _extension_tools: list[Any]
    _extension_prompt: str
    _extension_sections: tuple[Any, ...]
    _builtin_hidden_tools: list[Any]
    _plugin_extension_files: list[Any]
    _plugin_skill_roots: list[Any]
    _skill_entries: str
    _jobs_acquired: bool
    _lsp_acquired: bool
    _metrics: Any

    @property
    def limits(self) -> Any: ...
    @property
    def mode(self) -> str: ...
    @property
    def skills_enabled(self) -> bool: ...

    def _build_prompt(self, tools: list[Any]) -> Any: ...
    def _prompt_with_mode(self) -> str: ...
    def _recompose(self) -> None: ...
    def _subscribe_hooks(self) -> None: ...
    async def _transform_context(self, messages: list[Any]) -> Any: ...
    async def _persist_rewind_branch(self, report: Any) -> None: ...
    def _record_unpersisted(self, event: Any) -> None: ...
    async def _flush_unpersisted(self, session: Any) -> bool: ...
    def _open_session(self, resume: Path | str | None) -> Any: ...
    def _touch_project(self) -> None: ...
    def _note(self, message: str) -> None: ...
    def begin_mcp_start(self, *args: Any, **kwargs: Any) -> None: ...
    def apply_mcp_tools(self) -> Any: ...
    async def refresh_mcp(self, *args: Any, **kwargs: Any) -> Any: ...
    def rediscover(self) -> Any: ...
    async def close(self) -> None: ...


class ChatLike(Protocol):
    """Structural type for ``app.chat.ChatController`` used by chat helper slices."""

    runtime: Any
    _running: bool
    _compacting: bool
    _compact_abort: Any
    _frontend_ready: bool
    _goal_checking: bool
    _goal_run_id: str | None
    _goal_started_at: float | None
    _goal_subagent_tokens_at_start: int
    _goal_turn: bool
    _goal_usage_at_start: Any
    _last_error: str
    _pending_queue: Any
    _subagents: Any
    _task: Any
    _turn_tool_calls: int

    @property
    def busy(self) -> bool: ...
    def _before_tokens(self) -> int: ...
    def _notify(self) -> None: ...
    async def _run(self, *args: Any, **kwargs: Any) -> Any: ...
    def reload_transcript(self) -> None: ...
