"""Frontend-agnostic assembly of an agent run.

REPL, TUI and RPC all build their runtime here instead of duplicating the
catalog → model → tools → MCP → skills → extensions → Agent → Session wiring.
Nothing in this module imports a UI library or the CLI package.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from zenagent import project
from zenagent.agent import Agent
from zenagent.agent.artifacts import build_artifact_sink
from zenagent.agent.memory_store import MemoryStore
from zenagent.agent.registry import ToolRegistry
from zenagent.agent.session import (
    Session,
    latest_session,
    resolve_session_reference,
    unique_session_path,
)
from zenagent.agent.subagents_runtime import SubagentObserver
from zenagent.app import (
    limits_apply,
    plugin_wiring,
    records,
    skills_recompose,
)
from zenagent.app import session_lease as leases
from zenagent.app.agent_profile import AgentProfile
from zenagent.app.embedding import build_prompt
from zenagent.app.goal import GoalController
from zenagent.app.metrics import MetricsSession
from zenagent.app.modes import (
    DEFAULT_MODE,
    mode_prompt_note,
    normalize_mode,
)
from zenagent.app.permissions import PermissionBroker, PermissionGate
from zenagent.app.rewind import RewindState
from zenagent.app.session_meta import (
    mode_record,
)
from zenagent.app.support import (
    api_key_for,
)
from zenagent.app.title import AutoTitler
from zenagent.app.transcript_tail import TranscriptTail
from zenagent.app.views import last_request_usage
from zenagent.config import (
    ContextGuard,
    UserConfig,
)
from zenagent.i18n import t

_log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from zenagent.app.journal import SnapshotJournal
    from zenagent.tools.task import TaskTool
from zenagent.limits import Limits
from zenagent.llm_hints import HintCache
from zenagent.mcp.manager import McpManager
from zenagent.prompts import (
    RenderedBlock,
    RenderedPrompt,
)
from zenagent.providers.catalog import Model, ProviderConfig
from zenagent.providers.limits import estimate_text_tokens
from zenagent.providers.registry import StreamFn
from zenagent.templates import (
    PromptTemplate,
)
from zenagent.tools.ask import AskHandler, build_ask_tool
from zenagent.tools.lsp import release_clients
from zenagent.tools.todo import (
    TodoTool,
    load_todo_phases,
    save_todo_phases,
)
from zenagent.trace import TraceRecorder
from zenagent.types import SystemMessage

__all__ = ["Runtime", "RuntimeOptions"]

SwitchHook = Callable[[Path | None], Awaitable[bool]]


def _split_system(messages: list) -> tuple[SystemMessage | None, list]:
    """Split the loop's request into its system prefix and the transcript.

    ``transform_context`` receives ``[system, *state.messages]``; rewind
    positions are recorded against ``state.messages``, so the projection must
    run on the transcript half or every index drifts by one.
    """
    if messages and isinstance(messages[0], SystemMessage):
        return messages[0], list(messages[1:])
    return None, list(messages)


@dataclass
class RuntimeOptions:
    """Everything bootstrap needs; plain values so any frontend can build it."""

    #: Working/project directory this runtime is scoped to. ``None`` keeps the
    #: historical behaviour: discover from the process cwd.
    root: Path | str | None = None
    model_id: str | None = None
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
    #: config chain (``zenagent.app.memory_switch``); the resolved value and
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
    coding_scaffolding: bool = True


class Runtime:
    """Owns the agent, session, guard, MCP servers and discovery results."""

    def __init__(self) -> None:
        self.agent: Agent
        self._session: Session
        self.model: Model | None = None
        #: Directory tools resolve relative paths against and status reports.
        self.cwd: Path = Path.cwd()
        #: Project identity root (nearest ``.git``): sessions, config, MCP,
        #: skills, templates, memory and the permission policy hang off it.
        self.root: Path = self.cwd
        self.profile = AgentProfile()
        #: Env var the current model needs when the app started without a key.
        self.missing_api_key: str | None = None
        self.catalog: dict[str, ProviderConfig] = {}
        self.user_config = UserConfig()
        self.guard: ContextGuard
        self.mcp: McpManager | None = None
        #: In-flight MCP connections. The boot never waits for them: a server
        #: that spawns ``npx`` or answers over the network can take seconds,
        #: and the window waits on ``hello``, not on a dead endpoint.
        self._mcp_task: asyncio.Task | None = None
        #: False while connected tools still have to be composed into the
        #: agent (the swap happens at the next idle point).
        self._mcp_applied = True
        self.warnings: list[str] = []
        self.skills: list = []
        self.templates: list[PromptTemplate] = []
        #: Plugin id → ready / needs_credentials / disabled (Settings → Plugins).
        self.plugin_statuses: dict[str, str] = {}
        self._plugin_skill_roots: list[Path] = []
        self._plugin_extension_files: list[str] = []
        #: Raw tool names a builtin server kept hidden behind its proxy tool
        #: (``/desktop raw on`` re-exposes them for one session).
        self._builtin_hidden_tools: list[str] = []
        #: Per-session escape hatch: expose the builtin server's raw tools.
        self.desktop_raw: bool = False
        self.hooks: dict[str, list] = {}
        self.extension_files: list[str | Path] = []
        self.before_switch: SwitchHook | None = None
        self.gate: PermissionGate | PermissionBroker | None = None
        #: Pre-write snapshot log; set by bootstrap when backups are enabled.
        self.journal: SnapshotJournal | None = None
        #: The per-session todo tool; ``switch_session`` re-points its sidecar.
        self.todo_tool: TodoTool | None = None
        #: Spill sink for oversized tool results; follows the session.
        self.artifact_sink: Callable[[str, str], Path | None] | None = None
        #: Whether bootstrap acquired a background-job-manager reference.
        self._jobs_acquired = False
        #: Whether bootstrap acquired an LSP-client-cache reference.
        self._lsp_acquired = False
        #: Session files this process opened fresh (nothing was resumed). An
        #: unused one is removed at close instead of left in the listings.
        self._created_sessions: set[Path] = set()
        #: Per-session task/subagent tool (read-only children share this model).
        self.task_tool: TaskTool | None = None
        #: The frontend that answers ``ask`` calls, installed after bootstrap
        #: (REPL reader, RPC server, the mounted TUI). None degrades gracefully.
        self.ask_handler: AskHandler | None = None
        #: The live subagent viewer (the TUI's subagent view); None for headless.
        self.subagent_observer: SubagentObserver | None = None
        #: The ask tool instance bound to this Runtime's handler slot; the
        #: task tool's children receive it so subagents ask through the same
        #: frontend.
        self.ask_tool = build_ask_tool(lambda: self.ask_handler)
        self._mode: str = DEFAULT_MODE
        self._base_prompt: str = ""
        #: Block provenance of the last composed system prompt (ctx report).
        self._base_prompt_report: RenderedPrompt | None = None
        self.prompt_report: RenderedPrompt | None = None
        self._base_tools: list = []
        #: Desired set + activation policy for the model-visible tool list.
        self.tool_registry = ToolRegistry()
        #: Transcript write failures (audit P1-8): the in-memory transcript and
        #: the JSONL must not diverge silently. Listeners (chat) surface it.
        self.persist_failures = 0
        self.last_persist_error: str = ""
        self.error_notice_listeners: list[Callable[[str], None]] = []
        #: Checkpoint/rewind markers (context projection; transcript stays intact).
        self.rewind = RewindState()
        #: Session goal state; bound to the session by the setter below.
        self.goal = GoalController()
        #: ChatController installs this to resume an active goal after a switch.
        self.goal_resume: Callable[[], None] | None = None
        #: Background namer for a new conversation; prepare() installs it.
        self.auto_titler: AutoTitler | None = None
        #: Cached model-compressed skill hints; only on zen's own provider.
        self.hint_cache: HintCache | None = None
        #: Extra workspace roots tracked by /add-dir (display only for now).
        self.extra_dirs: list[Path] = []
        #: JSONL trace path when the frontend started with --trace.
        self.trace_path: str | None = None
        #: JSONL trace recorder; closed by :meth:`close`.
        self.tracer: TraceRecorder | None = None
        #: Automatic compaction toggle read by ChatController.
        self.auto_compact = True
        #: Per-run metrics JSONL and its live recorder.
        self.metrics_path: Path | None = None
        self._metrics: MetricsSession | None = None
        #: Explicit tool list (embedding/test seam); ``None`` = compose.
        self._custom_tools: list | None = None
        self._skill_entries = ""
        #: Project memory library (<root>/.zenagent/memory/); set per-recompose.
        self.memory_store: MemoryStore | None = None
        #: Resolved by bootstrap from flag/pref/project config; read by
        #: ``recompose`` (which tools exist) and ``build_prompt`` (the index
        #: block). Off is the default: a project opts in.
        self.memory_enabled: bool = False
        #: Which layer decided: "flag" | "pref" | "project" | "default".
        self.memory_source: str = "default"
        self._extension_prompt = ""
        #: Messages emitted this run but not yet written to the session file.
        #: ``message_end`` schedules their write; a rewind, a switch and
        #: ``close`` need the file current and flush in place.
        self._tail = TranscriptTail(
            session=lambda: self.session,
            on_failure=self.note_persist_failure,
        )
        #: Named extension prompt sections, set alongside ``_extension_prompt``.
        self._extension_sections: tuple[tuple[str, str], ...] = ()
        self._extension_tools: list = []
        #: Slash commands contributed by extensions (name → ExtensionCommand).
        self.extension_commands: dict = {}
        self._hook_unsubscribes: list = []
        self._options: RuntimeOptions | None = None

    @property
    def limits(self) -> Limits:
        """``[limits]`` in force: prompt/loop budgets from ``config.toml``."""
        return self.user_config.limits

    @property
    def session(self) -> Session:
        """The session in context; assigning one retargets the spill sink."""
        return self._session

    @session.setter
    def session(self, session: Session) -> None:
        leases.bind_session_lease(self, session.path)
        old = getattr(self, "_session", None)
        if old is not None:
            self.goal.on_session_leave(old)
        self._session = session
        self.goal.bind_session(session)
        if self.goal_resume is not None:
            try:
                asyncio.get_running_loop().call_soon(self.goal_resume)
            except RuntimeError:
                pass
        # A new transcript invalidates checkpoint/rewind indexes.
        self.rewind.clear()
        # Artifacts belong to the session in context. Hooking the assignment
        # (not just switch_session) keeps the TUI's retry/compaction paths,
        # which set ``runtime.session`` directly, spilling to the right place.
        self.artifact_sink = build_artifact_sink(session.path)
        if self.todo_tool is not None:
            self.todo_tool.bind_session(session.path)
        task_tool = getattr(self, "task_tool", None)
        if task_tool is not None:
            task_tool.bind_session(session.path)
        agent = getattr(self, "agent", None)
        if agent is not None:
            agent.artifact_sink = self.artifact_sink

    @property
    def mode(self) -> str:
        """The active plan/ask/auto mode."""
        return self._mode

    def set_mode(self, mode: str) -> str:
        """Switch mode; takes effect for the next tool call without a restart."""
        normalized = normalize_mode(mode)
        if normalized is None:
            raise ValueError(t("mode.unknown", mode=mode))
        self._mode = normalized
        # Side-channel: mode governs what tools may do, so the session keeps
        # an audit line for every switch.
        self.session.append_meta(mode_record(normalized))
        if self.gate is not None and hasattr(self.gate, "set_mode"):
            self.gate.set_mode(normalized)
        if hasattr(self, "agent") and self._base_prompt:
            self.agent.system_prompt = self._prompt_with_mode()
        return normalized

    def _prompt_with_mode(self) -> str:
        if self._options is not None and self._options.system_prompt is not None:
            return self._base_prompt
        note = mode_prompt_note(self._mode)
        report = self._base_prompt_report
        if report is not None:
            blocks = report.blocks
            if note:
                blocks = blocks + (
                    RenderedBlock(
                        id="mode_note",
                        chars=len(note),
                        cache_class="session",
                        version=report.version,
                        tokens=estimate_text_tokens(note),
                    ),
                )
            text = report.text if not note else f"{report.text}\n\n{note}"
            self.prompt_report = RenderedPrompt(
                text=text, blocks=blocks, version=report.version
            )
        if not note:
            return self._base_prompt
        return f"{self._base_prompt}\n\n{note}"

    def reload_api_key(self) -> bool:
        """Adopt a key the user saved from the app; true when the model has one.

        The Agent is handed its key at bootstrap, so a key pasted into the TUI's
        settings screen must be pushed into the live agent for the next turn to
        use it without a restart.
        """
        if self.model is None or not hasattr(self, "agent"):
            return False
        api_key = api_key_for(self.catalog, self.model)
        if not api_key:
            return False
        self.agent.api_key = api_key
        self.missing_api_key = None
        return True

    # -- construction -------------------------------------------------------

    @classmethod
    async def bootstrap(
        cls,
        options: RuntimeOptions,
        *,
        stream_fn: StreamFn | None = None,
        assume_yes: bool = False,
        gate: PermissionGate | PermissionBroker | None = None,
        allow_missing_key: bool = False,
    ) -> Runtime:
        from zenagent.app.bootstrap import (
            assemble,  # 循环回避：bootstrap 顶层 import 本模块
        )

        runtime = cls()
        await assemble(
            runtime,
            options,
            stream_fn=stream_fn,
            assume_yes=assume_yes,
            gate=gate,
            allow_missing_key=allow_missing_key,
        )
        return runtime

    def _open_session(self, resume: Path | str | None) -> Session:
        if resume is not None:
            path = (
                latest_session(root=self.root)
                if resume == "latest"
                else resolve_session_reference(resume)
            )
            if path is not None and Path(path).is_file():
                self._note_session_scope(Path(path))
                return records.open_session(Path(path), cwd=self.root)
            self.warnings.append(t("runtime.no_resume", resume=resume))
        self._touch_project()
        return self.use_new_session()

    def use_new_session(self) -> Session:
        """Attach a fresh, lazy session and remember that this process made it.

        Frontends that start a new conversation (bootstrap, /new, deleting the
        current session) go through here. The file appears only when the first
        message is written, so an idle launch or an abandoned switch leaves no
        ``(empty)`` transcript behind; :meth:`close` still cleans up for
        frontends that materialized one without messaging.
        """
        self.session = records.open_session(
            unique_session_path(root=self.root), lazy=True, cwd=self.root
        )
        # The project's session directory is cheap and keeps exports, task
        # sidecars and journals working before the first message; the file
        # itself stays absent until there is something to write.
        with contextlib.suppress(OSError):
            self.session.path.parent.mkdir(parents=True, exist_ok=True)
        self._created_sessions.add(self.session.path)
        return self.session

    def _touch_project(self) -> None:
        """Record the project root/last_used; never fail a run over metadata."""
        with contextlib.suppress(OSError):
            project.write_project_meta(root=self.root)

    def _note_session_scope(self, path: Path) -> None:
        """Warn when a resumed session belongs to another project (or legacy).

        This slice deliberately keeps the tools' cwd unchanged; omp switches
        project directories on cross-project resume, which we will layer on with
        config/context re-discovery rather than chdir'ing mid-run.
        """
        owner = project.project_key_for_session(path)
        current = project.project_key(self.root)
        if owner is not None and owner != current:
            self.warnings.append(
                f"session belongs to project {owner}; tools still run in {self.cwd}"
            )
        elif owner is None:
            self.warnings.append(
                f"legacy (unscoped) session; tools run in {self.cwd}"
            )

    def _build_prompt(self, tools: list) -> str:
        rendered = build_prompt(self, tools)
        self._base_prompt_report = rendered
        self.prompt_report = rendered
        return rendered.text

    async def _transform_context(self, messages: list) -> list:
        """Per-request context projection: an armed rewind, then overflow pruning.

        The loop hands the request with the system prompt first; rewind
        positions are transcript positions, so the projection is computed
        without that prefix and the prefix is restored afterwards.
        """
        system, transcript = _split_system(messages)
        report = (
            self.rewind.report_message()
            if self.rewind.armed and not self.rewind.recorded
            else None
        )
        projected = self.rewind.transform(transcript, report=report)
        await self._persist_rewind_branch(report)
        rebuilt = [system, *projected] if system is not None else list(projected)
        return await self.guard.transform(rebuilt)

    async def _persist_rewind_branch(self, report) -> None:
        """Persist an armed rewind once, so resume replays the rewound view.

        Order is the contract: the run's messages flushed so far land first
        (the branch positions must address the file, not a buffer the file has
        not received yet), then the record that skips the abandoned span, then
        the report. The live transcript is swapped for the same projection, so
        one coordinate space serves the loop, the file and a later resume.
        """
        state = self.rewind
        if not state.armed or state.recorded or report is None:
            return
        if state.checkpoint_index is None or state.rewind_index is None:
            return
        messages = list(self.agent.messages)
        if state.checkpoint_index > len(messages) or state.rewind_index > len(messages):
            return  # the indices moved underneath: transform() cleared them
        cut = state.head_end(messages)
        if cut is None:
            return
        skip = state.rewind_index - cut
        live_view = state.transform(messages, report=report)
        if not state.armed:  # transform gave up on stale positions
            return
        session = self.session
        if not await self._flush_unpersisted(session):
            return
        state.recorded = True
        if skip >= 1:
            # append_meta swallows its own failures: best-effort by contract.
            session.append_meta(
                records.branch(
                    cut,
                    skip,
                    call=state.rewind_call_id,
                    goal=state.goal,
                )
            )
        try:
            await session.append(report)
        except OSError as exc:
            # The report append is loud by nature, but a failing disk must
            # not kill the request — the persist subscriber's discipline.
            # Persistence is attempted once: the in-memory projection keeps
            # working, and no duplicate branch record is ever written.
            self.note_persist_failure(exc)
            return
        # Align the live transcript with the durable replay in this suspended
        # moment (the loop awaits transform_context). From here on one
        # coordinate space serves both, so a second rewind composes in the
        # space the replay actually uses instead of the abandoned-span space.
        self.agent.project_transcript(live_view)
        state.clear()

    async def _flush_unpersisted(self, session: Session) -> bool:
        """Write the messages the session file has not taken yet.

        ``message_end`` schedules the write, so most calls find nothing to do.
        A rewind flushes first because its branch record addresses the file by
        position; ``close`` flushes because it is the last chance. A refused
        write is surfaced and its remainder stays in the tail for the next
        writer, so the file never stops being a valid prefix of the transcript.
        """
        return await self._tail.flush(session)

    def _record_unpersisted(self, event) -> None:
        """Hand a message that just ended to the writer, off the event pump.

        ``new_messages`` cannot serve this: it keeps the messages a rewind has
        since projected away.
        """
        self._tail.record(event)

    def _recompose(self) -> None:
        skills_recompose.recompose(self)

    def reconcile(self) -> list[str]:
        return skills_recompose.reconcile(self)

    async def reconcile_async(self) -> list[str]:
        return await skills_recompose.reconcile_async(self)

    def _subscribe_hooks(self) -> None:
        """Attach the current extension hooks, replacing the previous generation.

        Reloading re-executes extension files, so without dropping the old
        listeners every reload would deliver each event one extra time.
        """
        for unsubscribe in self._hook_unsubscribes:
            unsubscribe()
        self._hook_unsubscribes = []
        for event_type, callbacks in self.hooks.items():

            def hook(event, _type=event_type, _callbacks=callbacks) -> None:
                if event.type != _type:
                    return
                for callback in _callbacks:
                    try:
                        callback(event)
                    except Exception as exc:  # noqa: BLE001 - extension hooks are isolated
                        self._note(t("runtime.hook_failed", error=exc))

            self._hook_unsubscribes.append(self.agent.subscribe(hook))

    def _note(self, message: str) -> None:
        """Record a warning once; repeated reloads must not stack duplicates."""
        if message not in self.warnings:
            self.warnings.append(message)

    @property
    def skills_enabled(self) -> bool:
        """Whether discovery ran with skills turned on (``--no-skills`` aside)."""
        return self.profile.skills

    def refresh_skills(self) -> list[str]:
        return skills_recompose.refresh_skills(self)

    def limit_overrides(self) -> dict[str, str]:
        return limits_apply.overrides(self)

    def apply_limits(self) -> None:
        return limits_apply.apply(self)

    def rediscover(self) -> list[str]:
        return skills_recompose.rediscover(self)

    async def reconfigure_plugins(self) -> list[str]:
        """Re-apply plugin contributions to the live runtime."""
        return await plugin_wiring.reconfigure(self)

    # -- lifecycle ----------------------------------------------------------

    def note_persist_failure(self, exc: OSError) -> None:
        """A transcript write failed: count it and surface it (audit P1-8).

        Best-effort logging hides this exact failure class — the run "succeeds"
        while the transcript silently loses the turn. The notice goes to every
        listener (chat wires ``set_last_error``) instead of stderr.
        """
        self.persist_failures += 1
        self.last_persist_error = t(
            "runtime.persist_failed", error=str(exc)
        )
        _log.warning("session persist failed: %s", exc)
        for listener in self.error_notice_listeners:
            with contextlib.suppress(Exception):
                listener(self.last_persist_error)

    async def close(self) -> None:
        if self.tracer is not None:
            tracer, self.tracer = self.tracer, None
            tracer.close()
        # The transcript comes first: the desktop shell grants a dying child
        # only ~3 seconds before SIGKILL, and this flush is the last chance
        # for a write the disk refused mid-run (best effort: a still-full disk
        # must not make close fail). The scheduled write may still be in
        # flight — join it first so ``_drop_unused_session`` cannot unlink a
        # file it is writing.
        await self._tail.join()
        if self._tail:
            with contextlib.suppress(OSError):
                await self._flush_unpersisted(self.session)
        # Refcounted like the job manager: closing a sibling slot must not stop a
        # live runtime's language-server clients (last close wins).
        if self._lsp_acquired:
            self._lsp_acquired = False
            await release_clients()
        # A connection still in flight is abandoned, not waited out: a dying
        # app must not stall on the server that was already too slow.
        task, self._mcp_task = self._mcp_task, None
        if task is not None and not task.done():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), 1.0)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if self.mcp is not None:
            manager, self.mcp = self.mcp, None
            await manager.close()
        # Background bash jobs belong to this app/session: do not leave orphan
        # process groups behind when the last runtime shuts down.
        if self._jobs_acquired:
            self._jobs_acquired = False
            from zenagent.tools.jobs import release_job_manager

            await release_job_manager()
        for background in (self.hint_cache, self.auto_titler):
            if background is not None:
                await background.finish()
        self.hint_cache = self.auto_titler = None
        self._drop_unused_session()
        leases.release_session_lease(self)
        # A mid-switch close (abort during session switch) may have left the
        # stashed pre-switch lease held; discard the pair symmetrically.
        leases.discard_switch_lease(self)

    @property
    def unused_session(self) -> bool:
        """True when close() will remove the session in context (nothing written)."""
        return self.session.path in self._created_sessions and not self.session.messages

    def _drop_unused_session(self) -> None:
        """Leave no file behind for a launch that produced no conversation.

        A file this process created and never appended a message to is not a
        transcript; a resumed session is never ours to remove.
        """
        for path in list(self._created_sessions):
            try:
                if path == self.session.path:
                    empty = not self.session.messages
                else:
                    empty = not Session(path).messages
                if empty:
                    path.unlink(missing_ok=True)
            except OSError:
                pass

    async def wait_mcp(self, timeout: float | None = None) -> bool:
        """Join in-flight MCP connections (bounded), then compose their tools.

        The boot hands its connections to :meth:`begin_mcp_start` and moves on;
        this is where a caller that needs the tools says so. ``timeout`` bounds
        the wait so a wedged server costs one prompt a short delay instead of
        hanging it — the connection keeps running and lands later.

        Returns True when the tool list changed (a caller may need to repaint).
        """
        task = self._mcp_task
        if task is not None and not task.done():
            if timeout is None:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            else:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(task), timeout)
        return self.apply_mcp_tools()

    def begin_mcp_start(self, manager: McpManager) -> None:
        """Connect ``manager`` in the background; the boot does not wait."""
        self._mcp_task = asyncio.create_task(self._connect_mcp(manager))

    async def _connect_mcp(self, manager: McpManager) -> None:
        try:
            warnings = await manager.start()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a dead server must not kill a runtime
            self._note(f"mcp start failed: {type(exc).__name__}")
            return
        for warning in warnings:
            self._note(f"mcp {warning}")
        # A server that connected successfully can still have been the only
        # one; either way the composed tool list is now stale.
        self._mcp_applied = False
        self.apply_mcp_tools()

    def apply_mcp_tools(self) -> bool:
        """Compose newly connected MCP tools into an idle agent.

        Deferred, never forced: a run that is already streaming keeps the tool
        list it was told about (the same invariant ``refresh_mcp`` enforces),
        and the swap happens at the next prompt instead.
        """
        if self._mcp_applied or self.mcp is None:
            return False
        agent = getattr(self, "agent", None)
        if agent is None:
            return False
        if agent.is_streaming:
            return False
        self._mcp_applied = True
        self._recompose()
        return True

    async def refresh_mcp(self, *, force: bool = False) -> list[str]:
        """Reconnect failed MCP servers and swap refreshed tools into the agent.

        Rebuilt through :meth:`_recompose` rather than appended to
        ``_base_tools``: that list already contains the MCP tools, so extending
        it would list every server tool twice.

        Raises ``RuntimeError`` while a run is streaming -- the same invariant
        as :meth:`rediscover`, since reconnecting may change ``agent.tools``
        under a request the model already composed.
        """
        if self.mcp is None:
            return []
        if hasattr(self, "agent") and self.agent.is_streaming:
            raise RuntimeError("cannot refresh tools while the agent is working")
        notes = await self.mcp.retry_failed(force=force)
        for warning in notes:
            self._note(warning)
        self._recompose()
        return notes

    async def switch_session(
        self, path: Path | None, *, carry_todos: bool = False
    ) -> None:
        """Abort any run, then load `path` (or a fresh session) into the agent.

        ``carry_todos`` copies the checklist: compaction continues the same
        work, while fork/new are new branches and start empty.
        """
        # Hold, don't peek: a busy target must be refused while this run is
        # still alive (audit P2). The stash is adopted by the session setter.
        leases.preflight_switch_lease(self, path)
        carried: list[dict] = []
        if carry_todos:
            carried = load_todo_phases(self.session.path)
        try:
            await self._switch_into(path, carry_todos, carried)
        finally:
            leases.discard_switch_lease(self)

    async def _switch_into(
        self, path: Path | None, carry_todos: bool, carried: list[dict]
    ) -> None:
        if self.before_switch is not None and not await self.before_switch(path):
            return
        self.agent.abort()
        await self.agent.wait_for_idle()
        if self._tail:
            # The tail belongs to the session it came from: land it there
            # before the retarget — a tail written after the switch would
            # append the old session's messages into the new file, and a later
            # repair could synthesize a duplicate tool result. Waiting for the
            # run first means the abort's own last message is in it. What
            # still fails stays dropped, like the inline handler always did.
            await self._flush_unpersisted(self.session)
            self._tail.clear()
        if path is not None:
            self._note_session_scope(Path(path))
            session = records.open_session(path, cwd=self.root)
        else:
            self._touch_project()
            session = self.use_new_session()
        messages = session.load()
        # A crash mid tool-run leaves the tail's calls unanswered; give the
        # file, the display and the model their unknown-outcome results.
        messages = await records.repair_interrupted_run(session, messages)
        self.agent.replace_messages(messages)
        self.session = session
        if self.todo_tool is not None:
            if carried:
                save_todo_phases(session.path, carried)
            # Todo state follows the session: the sidecar next to the file now
            # in context is the one the HUD shows (and the tool updates).
            self.todo_tool.bind_session(session.path)
        # Reseed from the loaded transcript: the last assistant turn is the
        # request that sized the context, and compaction/pruning read it.
        self.guard.last_usage = last_request_usage(messages)
        # A switch rebinds the loaded transcript and the per-session sidecars,
        # so rebuild rather than patch the previous binding.
        self._recompose()
