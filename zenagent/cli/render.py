"""Pure rendering: agent events in, rich renderables out.

Nothing here touches a terminal, so it is unit-testable: :class:`AssistantLiveRenderer`
turns the streaming events of one assistant message into a rich renderable, and
the helper functions turn a tool result / progress update / session into one
line of text.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from rich.console import Group, RenderableType
from rich.markdown import Markdown
from rich.panel import Panel
from rich.text import Text

from zenagent.agent.memory_store import split_title_body
from zenagent.agent.protocol import ToolResultAgent
from zenagent.agent.session import Session, sessions_dir
from zenagent.app.modes import describe_modes
from zenagent.app.views import usage_total
from zenagent.cli.editor import run_editor
from zenagent.cli.theme import DEFAULT_THEME, Theme
from zenagent.config import config_path
from zenagent.events import AssistantEvent
from zenagent.i18n import t
from zenagent.types import (
    AssistantMessage,
    TextContent,
    ThinkingContent,
    ToolCall,
    Usage,
)

#: Print callback shape shared by every CLI renderer.
PrintFn = Callable[..., None]

__all__ = [
    "AssistantLiveRenderer",
    "LiveUpdate",
    "aggregate_usage",
    "context_percent",
    "render_diff",
    "session_header",
    "status_line",
    "tool_progress_line",
    "tool_result_line",
]

#: Characters of tool output kept in a one-line preview.
_PREVIEW_CHARS = 100


@dataclass
class LiveUpdate:
    """What to draw now, and whether the message is finished."""

    renderable: RenderableType | None
    finished: bool


@dataclass
class AssistantLiveRenderer:
    """Accumulates one streamed assistant message into a live renderable.

    The adapter guarantees every event carries a complete ``partial`` snapshot,
    so the renderer just reads that snapshot instead of stitching deltas itself.
    """

    thinking: str = ""
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    reasoning_tokens: int | None = None

    def feed(self, event: AssistantEvent) -> LiveUpdate:
        partial: AssistantMessage = event.partial
        self.thinking = "".join(
            block.thinking for block in partial.content if isinstance(block, ThinkingContent)
        )
        self.text = "".join(
            block.text for block in partial.content if isinstance(block, TextContent)
        )
        self.tool_calls = [b for b in partial.content if isinstance(b, ToolCall)]
        self.reasoning_tokens = partial.usage.reasoning
        finished = event.type in ("done", "error")
        return LiveUpdate(renderable=self.render(), finished=finished)

    def render(self) -> RenderableType:
        parts: list[RenderableType] = []
        if self.thinking:
            tokens = self.reasoning_tokens
            if tokens is None:
                tokens = max(1, len(self.thinking) // 4)  # cheap estimate
            # Same renderer as the answer below: reasoning is model markdown
            # too, so fenced code and lists must not show their syntax.
            parts.append(
                Panel(
                    Markdown(self.thinking, style="grey62"),
                    title=f"thinking · ~{tokens} tokens",
                    border_style="grey35",
                    padding=(0, 1),
                )
            )
        if self.text:
            parts.append(Markdown(self.text))
        for call in self.tool_calls:
            parts.append(Text(f"⚙ {call.name}({_brief(call.arguments)})", style="cyan"))
        return Group(*parts) if len(parts) > 1 else parts[0] if parts else Text("")


def _brief(arguments: dict, limit: int = 60) -> str:
    rendered = ", ".join(f"{key}={value!r}" for key, value in arguments.items())
    return rendered if len(rendered) <= limit else rendered[: limit - 1] + "…"


def _sanitize(text: str) -> str:
    """Collapse to a single printable line (no ANSI, no control characters)."""
    cleaned = "".join(ch if ch.isprintable() else " " for ch in text)
    return cleaned.strip()


def _first_line(result: ToolResultAgent) -> str:
    for block in result.content:
        if isinstance(block, TextContent) and block.text.strip():
            return _sanitize(block.text.strip().splitlines()[0])
    return ""


def tool_result_line(
    tool_name: str,
    result: ToolResultAgent,
    duration_ms: int | None = None,
    *,
    status: str | None = None,
) -> str:
    """One-line summary of a finished tool call.

    ``status`` is the settled status from the view layer (``settle_tool_status``):
    ``ok`` renders like the old ✓/✗-by-is_error line; any other settled status
    (``timed_out``, ``interrupted``) renders ✗ with the reason — a command that
    exits non-zero is information (✗ with its preview), but a killed one is a
    distinct outcome the old mark could not show.
    """
    settled = status if status is not None else ("error" if result.is_error else "ok")
    mark = "✗" if settled != "ok" else "✓"
    reason = "" if settled in ("ok", "error") else f" ({settled})"
    timing = f" {duration_ms}ms" if duration_ms is not None else ""
    preview = _first_line(result)
    if len(preview) > _PREVIEW_CHARS:
        preview = preview[: _PREVIEW_CHARS - 1] + "…"
    return f"{mark} {tool_name}{reason}{timing}  {preview}".rstrip()


def tool_progress_line(tool_name: str, partial: ToolResultAgent) -> str:
    """One-line, overwrite-in-place progress for a running tool."""
    text = "".join(
        block.text for block in partial.content if isinstance(block, TextContent)
    )
    lines = text.splitlines()
    last = _sanitize(lines[-1]) if lines else ""
    if len(last) > _PREVIEW_CHARS:
        last = last[: _PREVIEW_CHARS - 1] + "…"
    return f"⚙ {tool_name} ({len(text)} bytes) {last}".rstrip()


def aggregate_usage(messages: list) -> Usage:
    """Sum the usage of every assistant message (the run's bill)."""
    return usage_total(messages)


def _human_tokens(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}k"
    return str(count)


def context_percent(usage: Usage, context_window: int) -> int | None:
    """How full the context is, as a rounded percentage (None without a window)."""
    if context_window <= 0:
        return None
    used = usage.input + usage.cache_read
    return round(100 * used / context_window)


def status_line(
    *,
    model_id: str,
    thinking: str | None,
    messages: int,
    usage: Usage,
    context_window: int,
    session_name: str | None = None,
) -> str:
    """One line of run state: model, level, size, context fill, spend."""
    used = usage.input + usage.cache_read
    context = f"ctx {_human_tokens(used)}/{_human_tokens(context_window)}"
    percent = context_percent(usage, context_window)
    if percent is not None:
        context += f" ({percent}%)"
    parts = [
        model_id,
        f"thinking {thinking or 'off'}",
        f"{messages} msgs",
        context,
        f"${usage.cost.total:.4f}",
    ]
    if session_name:
        parts.append(session_name)
    return " · ".join(parts)


def render_diff(diff: str, theme: Theme | None = None) -> RenderableType:
    """Colour a unified diff for the terminal using a theme."""
    palette = theme or DEFAULT_THEME
    text = Text()
    for line in diff.splitlines():
        if line.startswith(("+++", "---")):
            style = palette.diff_meta
        elif line.startswith("+"):
            style = palette.diff_add
        elif line.startswith("-"):
            style = palette.diff_del
        elif line.startswith("@@"):
            style = palette.diff_hunk
        else:
            style = palette.dim
        text.append(line + "\n", style=style)
    return text


def session_header(session: Session) -> str:
    """A one-line header for the current session."""
    count = len(session.messages)
    return f"session {session.path.name} · {count} messages"


# --- moved from repl.py (audit P2 Task 29): pure rendering shared by CLI ---

def _render_sessions(services, print_fn: PrintFn, scope: str) -> None:
    """The text form of the TUI's session picker."""
    entries = services.sessions.entries(scope=scope)
    if not entries:
        print_fn(t("repl.no_sessions"))
        if scope == "project":
            print_fn(t("repl.sessions_hint"))
        return
    for position, entry in enumerate(entries, start=1):
        mark = "*" if entry.current else " "
        label = (
            f"[{entry.project or t('repl.legacy_project')}] "
            if scope == "all"
            else ""
        )
        title = entry.title or t("repl.empty_title")
        print_fn(
            t(
                "repl.session_row",
                mark=mark,
                position=position,
                label=label,
                title=title,
                messages=entry.messages,
                path=entry.path.name,
            )
        )


def _render_todo(services, print_fn: PrintFn) -> None:
    rows = [
        f"[{task.get('status', 'pending')}] {task.get('content', '')}"
        for phase in services.chat.todos
        for task in (phase.get("tasks") or [])
        if isinstance(task, dict)
    ]
    print_fn("\n".join(rows) if rows else t("cmdmsg.todo_empty"))


def _render_memory_index(services, print_fn: PrintFn) -> None:
    store = services.runtime.memory_store
    entries = store.list_entries() if store else []
    if not entries:
        print_fn(t("cmdmsg.memory_empty"))
        return
    from zenagent.app.sessions.memory_usage import load_usage, memory_usage_path

    usage = load_usage(memory_usage_path(services.runtime.root))
    for entry in entries:
        stats = usage.get(entry.id)
        suffix = f"  r{stats['reads']} w{stats['writes']}" if stats else ""
        print_fn(f"{entry.id}  {entry.title}  {entry.updated}{suffix}")


def _render_secrets(
    services, print_fn: PrintFn, *, target: str | None = None
) -> None:
    """Provider key listing: configured/missing per row, values never shown."""
    from zenagent import settings
    from zenagent.tools.web.providers import KEY_ENVS, LABELS

    catalog = getattr(services.runtime, "catalog", None) or {}
    current = getattr(getattr(services.runtime, "model", None), "provider", None)
    want = (target or "").strip().lower()
    rows: list[str] = []
    if want in ("", "model", "models", "model-keys"):
        for provider in sorted(catalog.values(), key=lambda item: item.name.lower()):
            configured = settings.get_api_key(provider.api_key_env) is not None
            marker = "●" if configured else " "
            note = t("tui.secrets.current") if provider.id == current else ""
            rows.append(
                t(
                    "tui.secrets.row_model",
                    marker=marker,
                    name=provider.name,
                    env=provider.api_key_env,
                    status=(
                        t("tui.secrets.key_set")
                        if configured
                        else t("tui.secrets.needs", env=provider.api_key_env)
                    ),
                    count=len(provider.models),
                    note=note,
                )
            )
    if want in ("", "search", "search-keys"):
        for provider_id, env in KEY_ENVS.items():
            configured = settings.get_api_key(env) is not None
            rows.append(
                t(
                    "tui.secrets.row_search",
                    marker="●" if configured else " ",
                    name=LABELS.get(provider_id, provider_id),
                    env=env,
                    status=(
                        t("tui.secrets.key_set")
                        if configured
                        else t("tui.secrets.needs", env=env)
                    ),
                )
            )
    if not rows:
        print_fn(t("tui.secrets.empty"))
        return
    print_fn("\n".join(rows))
    print_fn(t("repl.secrets_footer"))


def _render_plugins(services, print_fn: PrintFn) -> None:
    """Installed plugins with enable state, then the builtin catalog."""
    from zenagent.plugins.catalog import builtin_catalog
    from zenagent.plugins.discovery import discover_plugins
    from zenagent.plugins.state import credentials_for, is_enabled

    manifests, warnings = discover_plugins()
    if warnings:
        for warning in warnings:
            print_fn(t("tui.plugins.warning", warning=warning))
    if not manifests:
        print_fn(t("repl.plugins_none"))
    else:
        for manifest in manifests:
            enabled = is_enabled(manifest.id)
            credentials = credentials_for(manifest.id)
            missing = sum(
                1 for spec in manifest.credentials if not credentials.get(spec.key)
            )
            marker = "●" if enabled else "○"
            print_fn(
                t(
                    "repl.plugins_row",
                    marker=marker,
                    name=f"{manifest.name} v{manifest.version}",
                    id=manifest.id,
                )
            )
            if missing:
                print_fn(t("tui.plugins.creds_missing", count=missing))
    print_fn(t("repl.plugins_catalog_header"))
    installed = {manifest.id for manifest in manifests}
    for entry in builtin_catalog():
        mark = t("tui.plugins.status_installed") if entry.id in installed else ""
        print_fn(f"  {entry.name} — {entry.description} {mark}".rstrip())
    print_fn(t("repl.plugins_footer"))


def _render_limits(services, print_fn: PrintFn) -> None:
    """The budget knobs with their effective values, grouped by table."""
    from zenagent.app.runtime.limits_apply import overrides
    from zenagent.config import config_path, load_user_config
    from zenagent.limits import ALL_KNOBS, read_managed

    explicit = {
        f"{table}.{name}"
        for table, rows in read_managed(config_path()).items()
        for name in rows
    }
    knob_overrides = overrides(services.runtime) if services.runtime else {}
    last_table = ""
    for knob in ALL_KNOBS:
        if knob.table != last_table:
            last_table = knob.table
            print_fn(t("repl.limits_group", table=knob.table))
        config = getattr(services.runtime, "user_config", None)
        if knob.table.startswith("limits"):
            source = config if config is not None else load_user_config(config_path())
            value = source.limits.value(knob.attr)
        else:
            value = getattr(load_user_config(config_path()), knob.attr)
        if knob.attr in knob_overrides:
            note = t("tui.limits.overridden", switch=knob_overrides[knob.attr])
        elif knob.key in explicit:
            note = ""
        else:
            note = t("repl.limits_default_note")
        print_fn(f"  {knob.key} = {value}  {note}".rstrip())
    print_fn(t("repl.limits_footer", path=config_path()))


def _render_runs(services, print_fn: PrintFn) -> None:
    """The run ledger, newest first; the same rows the TUI panel shows."""
    ledger = getattr(services.runtime, "run_ledger", None)
    if ledger is None:
        print_fn(t("tui.runs.empty"))
        return
    records = ledger.list(limit=100)
    if not records:
        print_fn(t("tui.runs.empty"))
        return
    from zenagent.app.sessions.runs import clock_text, duration_text, status_marks

    for record in records:
        print_fn(
            t(
                "tui.runs.row",
                mark=status_marks.get(record.status, "?"),
                clock=clock_text(record.started_at),
                kind=record.kind,
                label=record.label or record.agent_id or record.id,
                status=record.status,
                duration=duration_text(record.duration_ms),
                cost=record.cost,
            )
        )
    for warning in ledger.warnings:
        print_fn(t("tui.runs.warning", warning=warning))


def _render_worktrees(services, print_fn: PrintFn) -> None:
    """The worktree overview; switching is a restart, so the text says so."""
    from zenagent.app.workspace import worktree_overview

    overview = worktree_overview(services.runtime.root)
    if not overview["is_repo"]:
        print_fn(t("tui.worktrees.not_repo", root=overview["root"]))
        return
    print_fn(
        t(
            "tui.worktrees.head",
            branch=overview["branch"] or "—",
            main=overview["main"],
        )
    )
    for entry in overview["worktrees"]:
        mark = "▸" if entry["current"] else " "
        branch = entry["branch"] or (
            f"({t('tui.worktrees.detached')} {entry['head'][:7]})"
        )
        note = " ·bare" if entry["bare"] else ""
        print_fn(
            t(
                "tui.worktrees.row",
                mark=mark,
                branch=branch,
                path=entry["path"],
                note=note,
            )
        )
    print_fn(t("tui.worktrees.switch_note"))


def _memory_editor_flow(services, entry_id: str | None, title_prefill: str, print_fn: PrintFn) -> None:
    store = services.runtime.memory_store
    entry = store.read_entry(entry_id) if (store and entry_id) else None
    if entry_id and entry is None:
        print_fn(t("cmdmsg.memory_not_found", id=entry_id))
        return
    initial = f"title: {entry.title if entry else title_prefill}\n\n{entry.body if entry else ''}"
    text = run_editor(initial)
    if text is None:
        print_fn(t("repl.no_editor"))
        return
    title, body = split_title_body(text)
    saved = (
        store.update_entry(entry.id, title=title, body=body, reason="ui edit")
        if entry
        else store.write_entry(title=title, body=body, source="ui", reason="ui edit")
    )
    print_fn(t("cmdmsg.memory_saved", id=saved.id, title=saved.title))


def _render_settings(services, print_fn: PrintFn) -> None:
    from zenagent import settings as settings_store
    from zenagent.tools.sandbox import sandbox_status

    prefs = settings_store.describe()["prefs"]
    override = getattr(getattr(services.runtime, "_options", None), "sandbox_mode", None)
    sbx = sandbox_status(override_setting=override)
    sbx_val = f"{sbx['sandbox_mode']} (effective: {sbx['sandbox_effective']}, backend: {sbx['sandbox_backend'] or 'none'})"
    mem_on = "on" if getattr(services.runtime, "memory_enabled", False) else "off"
    mem_src = getattr(services.runtime, "memory_source", "default")
    print_fn(t("repl.settings_header"))
    for key, value in (
        (t("repl.settings.model"), services.runtime.agent.model.id),
        (t("repl.settings.thinking"), services.runtime.agent.thinking or "off"),
        (t("repl.settings.theme"), str(prefs.get("theme", "auto"))),
        (t("repl.settings.language"), str(prefs.get("language", "auto"))),
        (t("repl.settings.sandbox"), sbx_val),
        (t("repl.settings.memory"), f"{mem_on} ({mem_src})"),
    ):
        print_fn(t("repl.settings_row", key=key, value=value))
    print_fn(
        t(
            "repl.settings_paths",
            config=config_path(),
            settings=settings_store.settings_path(),
            sessions=sessions_dir(),
        )
    )


def _render_git_review(services, print_fn: PrintFn) -> None:
    """Text fallback for ``/review`` in the REPL: summarize working tree changes."""
    from zenagent.app import git_review

    data = git_review.changes(services.runtime.root)
    if not data.get("is_repo"):
        print_fn(f"review: not a git repository ({services.runtime.root})")
        return
    branch = data.get("branch") or "HEAD"
    staged = data.get("staged", [])
    unstaged = data.get("unstaged", [])
    untracked = data.get("untracked", [])
    print_fn(
        f"git ({branch}): staged={len(staged)} · unstaged={len(unstaged)} · untracked={len(untracked)}"
    )
    for label, rows in (("S", staged), ("M", unstaged), ("?", untracked)):
        for row in rows[:20]:
            path = row.get("path") if isinstance(row, dict) else str(row)
            if path:
                print_fn(f"  [{label}] {path}")


def _render_screen(
    screen: str | None,
    result,
    *,
    services,
    print_fn: PrintFn,
    keybindings: dict[str, str] | None,
    on_display_reset=None,
) -> None:
    if screen == "display-reset" or result.reset_transcript:
        if on_display_reset is not None:
            on_display_reset()
        return
    if screen in (None, "usage-dashboard", "mcp-add", "search-settings"):
        return
    simple = {
        "model-picker": lambda: print_fn(
            t("repl.current_model", model=services.models.current_ref())
        ),
        "mode-picker": lambda: print_fn(
            t("cmdmsg.mode_set", mode=services.runtime.mode, modes=describe_modes())
        ),
        "thinking-picker": lambda: print_fn(
            t("repl.thinking_info", level=services.runtime.agent.thinking or "off")
        ),
        "theme-picker": lambda: print_fn(t("repl.theme_usage")),
        "language-picker": lambda: print_fn(t("repl.lang_usage")),
        "session-picker": lambda: _render_sessions(services, print_fn, "project"),
        "session-picker-all": lambda: _render_sessions(services, print_fn, "all"),
        "todo-edit": lambda: _render_todo(services, print_fn),
        "memory-manager": lambda: _render_memory_index(services, print_fn),
        "secrets-manager": lambda: _render_secrets(
            services, print_fn, target=result.target
        ),
        "plugins-manager": lambda: _render_plugins(services, print_fn),
        "limits-manager": lambda: _render_limits(services, print_fn),
        "runs-screen": lambda: _render_runs(services, print_fn),
        "worktrees-screen": lambda: _render_worktrees(services, print_fn),
        "memory-add": lambda: _memory_editor_flow(
            services, None, result.target or "", print_fn
        ),
        "memory-edit": lambda: _memory_editor_flow(
            services, result.target, "", print_fn
        ),
        "settings": lambda: _render_settings(services, print_fn),
        "git-review": lambda: _render_git_review(services, print_fn),
    }
    handler = simple.get(screen)
    if handler is not None:
        handler()
        return
    if screen == "hotkeys":
        if keybindings:
            for action, key in sorted(keybindings.items()):
                print_fn(f"{action}: {key}")
        else:
            print_fn(t("repl.no_keybindings"))
    elif screen == "plan-review":
        plan = services.chat.last_assistant_text()
        print_fn(plan if plan else t("cmdmsg.no_plan"))
        if plan:
            print_fn(t("repl.plan_review_hint"))


def render_command_result(
    result,
    *,
    name: str,
    services,
    print_fn: PrintFn,
    keybindings: dict[str, str] | None,
    set_theme,
    set_language,
    on_display_reset=None,
) -> str | None:
    """Render one ``CommandResult`` as terminal text; ``"exit"`` means stop.

    The TUI turns these results into pickers and overlays. The REPL has no
    widgets, so every screen gets a text form instead of silently doing
    nothing: a picker prints its current value, a list prints its rows.
    """
    if result.quit:
        return "exit"
    if result.model:
        switch = services.models.switch(result.model)
        if switch.ok:
            print_fn(t("repl.model_switch", model=services.models.current_ref()))
        else:
            print_fn(switch.reason or t("repl.unknown_model", model=result.model))
    if result.appearance:
        set_theme(result.appearance)
    if result.language:
        set_language(result.language)
    if result.message:
        print_fn(result.message)

    _render_screen(
        result.screen,
        result,
        services=services,
        print_fn=print_fn,
        keybindings=keybindings,
        on_display_reset=on_display_reset,
    )
    return None


def render_help(commands, template_list, print_fn: PrintFn) -> None:
    """The REPL's ``/help``: the shared registry plus prompt templates."""
    entries = [(f"/{command.name}", command.description) for command in commands.names()]
    width = max(len(name) for name, _ in entries)
    rows = [f"  {name:<{width}}  {description}" for name, description in entries]
    print_fn(
        t("repl.help.header")
        + "\n"
        + "\n".join(rows)
        + "\n"
        + t("repl.help.footer")
    )
    if template_list:
        print_fn(t("repl.templates_header"))
        for template in template_list:
            print_fn(
                t(
                    "repl.template_row",
                    name=template.name,
                    description=template.description,
                )
            )


