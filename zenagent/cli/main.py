"""Headless CLI: one prompt in, streamed plain text out, exit code out.

``zenagent -p "..."`` assembles an :class:`~zenagent.agent.agent.Agent`, prints the
assistant text as it streams (no ANSI, so it can be piped), summarises tool
results on one line each, and exits 0 on a clean run or 1 when the provider
failed. The interactive REPL lives in ``repl.py`` (Task 17).

Model resolution order: ``-m/--model``, then ``~/.zenagent/config.toml``'s
default (Task 21), then the catalog entry marked ``default: true``. The API key
comes from the environment variable named by the model's provider.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from zenagent import __version__
from zenagent.agent.session import list_sessions
from zenagent.app.commands.compact import maybe_auto_compact
from zenagent.app.modes import resolve_mode
from zenagent.app.runtime.agent_profile import AgentProfile
from zenagent.app.runtime.bootstrap import prepare
from zenagent.app.runtime.core import RuntimeOptions
from zenagent.app.support import resolve_model
from zenagent.app.views import usage_total
from zenagent.attachments import read_image_argument
from zenagent.cli.doctor import run_doctor
from zenagent.cli.exportcmd import run_export
from zenagent.cli.mcpcmd import run_mcp_command
from zenagent.cli.usagecmd import run_usage
from zenagent.events import AgentEvent
from zenagent.i18n import LANGUAGE_CHOICES
from zenagent.providers.registry import StreamFn
from zenagent.types import AssistantMessage, ImageContent, Message

__all__ = ["build_parser", "main", "resolve_model", "run_headless"]

from zenagent.cli.flags import add_runtime_flags  # the single home


@dataclass
class _PlainOutput:
    """Streams assistant text to stdout and prints one line per tool result."""

    out: object = None  # type: ignore[assignment]
    collected: list[str] = field(default_factory=list)
    _wrote_text: bool = False
    sandbox_denials: int = 0

    def __post_init__(self) -> None:
        if self.out is None:  # resolved at construction, not import time
            self.out = sys.stdout

    def __call__(self, event: AgentEvent) -> None:
        if event.type == "message_start":
            self._wrote_text = False
            return
        if event.type == "message_update" and event.assistant_event is not None:
            assistant_event = event.assistant_event
            if assistant_event.type == "text_delta" and assistant_event.delta:
                self.collected.append(assistant_event.delta)
                self.out.write(assistant_event.delta)
                self.out.flush()
                self._wrote_text = True
            return
        if event.type == "context_compacted" and event.compaction is not None:
            info = event.compaction
            print(
                f"zenagent: compacted context ({info.before_messages} -> "
                f"{info.after_messages} messages)",
                file=sys.stderr,
            )
            return
        if event.type == "tool_execution_end":
            details = getattr(getattr(event, "result", None), "details", None)
            sandbox_denied = isinstance(details, dict) and bool(
                details.get("sandbox_denied")
            )
            if sandbox_denied:
                self.sandbox_denials += 1
                status = "sandbox-denied"
            else:
                status = "error" if event.is_error else "ok"
            self._newline_if_needed()
            self.out.write(f"[{event.tool_name}: {status}]\n")
            self.out.flush()
            return
        # ``tool_execution_update`` (streamed partial output) is deliberately
        # ignored here: headless output is one scriptable transcript, and
        # in-place progress lines would corrupt a pipe/redirected capture.
        if event.type == "message_end" and isinstance(event.message, AssistantMessage):
            self._newline_if_needed()
            self.out.flush()

    def _newline_if_needed(self) -> None:
        """Terminate a streamed line, but never emit blank spacer lines."""
        if self._wrote_text:
            self.out.write("\n")
            self._wrote_text = False

    @property
    def text(self) -> str:
        return "".join(self.collected).strip()


#: Seconds a one-shot run waits for MCP tools before starting anyway.
BOOT_MCP_WAIT_S = 2.0

def _usage_and_counts(messages: list[Message]) -> tuple[dict, int]:
    total = usage_total(messages)
    usage = {
        "input": total.input,
        "output": total.output,
        "cache_read": total.cache_read,
        "cache_write": total.cache_write,
        "cost": total.cost.total,
    }
    return usage, len(messages)


def _emit_headless_error(message: str, *, json_output: bool) -> int:
    """Emit a headless pre-run error as JSON (stdout) or plain text (stderr)."""
    if json_output:
        print(
            json.dumps(
                {
                    "ok": False,
                    "text": "",
                    "usage": {
                        "input": 0,
                        "output": 0,
                        "cache_read": 0,
                        "cache_write": 0,
                        "cost": 0.0,
                    },
                    "messages": 0,
                    "error": message,
                    "termination": "error",
                    "detail": None,
                },
                ensure_ascii=False,
            )
        )
    else:
        print(f"zenagent: {message}", file=sys.stderr)
    return 1


def _read_images(
    model, images, *, json_output: bool = False
) -> list[ImageContent] | None:
    """Load ``--image`` paths; None (after an error output) means the run cannot start."""
    blocks: list[ImageContent] = []
    for image_path in images or []:
        if not model.supports_vision:
            _emit_headless_error(
                f"{model.id} does not accept images (pick a vision-capable model)",
                json_output=json_output,
            )
            return None
        try:
            blocks.append(read_image_argument(Path(image_path)))
        except ValueError as exc:
            _emit_headless_error(str(exc), json_output=json_output)
            return None
    return blocks


def _resolve_headless_prompt(raw: str | None) -> tuple[str | None, str | None]:
    """Resolve ``-p -`` from stdin; returns ``(prompt, error_message)``."""
    if raw != "-":
        return raw, None
    data = sys.stdin.read()
    if not data.strip():
        return None, "prompt from stdin is empty"
    return data, None


def _goal_json_summary(view) -> dict | None:
    if view is None:
        return None
    return {
        "status": view.status,
        "turns_used": view.turns_used,
        "tokens_used": view.tokens_used,
        "wall_seconds": round(float(view.wall_seconds), 3),
        "reason": view.last_reason or "",
    }


async def run_headless(
    prompt: str | None,
    model_id: str | None = None,
    assume_yes: bool = False,
    thinking: str | None = None,
    *,
    allow_dangerous: bool = False,
    allow_outside: list[str] | None = None,
    allow_destructive: bool = False,
    allow_protected: bool = False,
    json_output: bool = False,
    retries: int = 0,
    context_files: bool = True,
    metrics: Path | None = None,
    stream_fn: StreamFn | None = None,
    tools: list | None = None,
    resume: str | Path | None = None,
    auto_compact: bool = True,
    images: list[Path] | None = None,
    trace: Path | str | None = None,
    mcp: bool = True,
    mcp_servers: list[str] | None = None,
    mcp_file: Path | str | None = None,
    skills: bool = True,
    extension_paths: list[str] | None = None,
    read_only: bool = False,
    mode: str | None = None,
    memory: bool | None = None,
    sandbox_mode: str | None = None,
    lang: str | None = None,
    goal_mode: bool = False,
    goal_check: str | None = None,
    app=None,
) -> int:
    """Run one prompt to completion; returns the process exit code.

    Assembly is delegated to :meth:`Runtime.bootstrap`, so the one-shot run
    shares the Runtime's policy, tool registry, memory, subagents and session
    wiring (and its catalog/model resolution, which raises ``KeyError`` for an
    unknown model and ``RuntimeError`` for a missing key). This wrapper keeps
    only the headless output contract: image loading, streaming/JSON printing,
    post-run auto-compaction, stderr diagnostics and the exit code.
    """
    if lang is not None:
        from zenagent.i18n import resolve_language, set_locale

        set_locale(resolve_language(lang))
    # A typo'd image path fails before assembly: bootstrapping first would
    # leave an empty session file behind, which shows up in --list-sessions.
    for image_path in images or []:
        if not Path(image_path).is_file():
            return _emit_headless_error(
                f"cannot read image {image_path}: no such file",
                json_output=json_output,
            )

    from dataclasses import replace

    base_profile = app.main_profile if app is not None else AgentProfile()
    effective_profile = replace(
        base_profile,
        mcp=base_profile.mcp and mcp,
        skills=base_profile.skills and skills,
        templates=False,
        context_files=base_profile.context_files and context_files,
    )
    options = RuntimeOptions(
        model_id=model_id,
        thinking=thinking,
        resume=resume,
        mcp_file=Path(mcp_file) if mcp_file else None,
        mcp_servers=mcp_servers,
        profile=effective_profile,
        coding_scaffolding=app.coding_scaffolding_default if app is not None else True,
        app=app,
        extension_paths=list(extension_paths or []),
        read_only=read_only,
        allow_dangerous=allow_dangerous,
        allow_outside=list(allow_outside or []),
        allow_destructive=allow_destructive,
        allow_protected=allow_protected,
        sandbox_mode=sandbox_mode,
        mode=mode,
        retries=retries,
        trace=trace,
        metrics=Path(metrics) if metrics else None,
        auto_compact=auto_compact,
        tools=tools,
        memory=memory,
    )
    try:
        prepared = await prepare(
            options, stream_fn=stream_fn, assume_yes=assume_yes, views=False
        )
    except KeyError as exc:
        return _emit_headless_error(f"unknown model: {exc}", json_output=json_output)
    except (RuntimeError, LookupError, ValueError) as exc:
        return _emit_headless_error(str(exc), json_output=json_output)
    runtime = prepared.runtime
    # A one-shot run has no later chance to compose tools, so it waits for the
    # MCP boot — but only briefly: a wedged server used to hold the whole run
    # for its own 30s timeout. The connection keeps going in the background and
    # lands on the next prompt; this cap costs at most one turn without tools.
    await runtime.wait_mcp(timeout=BOOT_MCP_WAIT_S)
    for warning in runtime.warnings:
        print(f"zenagent: {warning}", file=sys.stderr)

    agent = runtime.agent
    image_blocks = _read_images(agent.model, images, json_output=json_output)
    if image_blocks is None:
        await runtime.close()
        return 1

    # --json must not stream plain text; collect it into a buffer instead.
    printer = _PlainOutput(out=io.StringIO() if json_output else None)
    agent.subscribe(printer)
    goal_view = None
    try:
        if goal_mode:
            from zenagent.app.goal.runner import DEFAULT_HEADLESS_MAX_TURNS, GoalRunner

            runner = GoalRunner(runtime)
            goal_view = await runner.run_to_completion(
                prompt or None,
                check=goal_check,
                resume_existing=bool(resume and not prompt),
                trust_persisted_check=assume_yes,
                default_max_turns=DEFAULT_HEADLESS_MAX_TURNS,
                images=image_blocks or None,
            )
        else:
            await agent.prompt(prompt or "", images=image_blocks or None)
        if auto_compact:
            await maybe_auto_compact(
                agent,
                runtime.session,
                threshold=runtime.limits.compact_threshold,
                print_fn=lambda message: print(message, file=sys.stderr),
                usage_api=runtime.guard.last_usage_api or None,
            )
    finally:
        # Runtime.close releases MCP, the cached LSP clients and this run's
        # background bash jobs, closes the tracer and flushes metrics. Teardown
        # must never turn a finished run into a failure.
        with contextlib.suppress(Exception):
            await runtime.close()

    if goal_mode:
        ok = goal_view is not None and goal_view.status == "complete"
    else:
        ok = agent.error_message is None and agent.termination in (
            "stop",
            "tool_terminate",
        )
    if json_output:
        usage, count = _usage_and_counts(agent.messages)
        payload: dict = {
            "ok": ok,
            "text": printer.text,
            "usage": usage,
            "messages": count,
            "error": agent.error_message,
            "termination": agent.termination,
            "detail": agent.termination_detail,
            "sandbox_denials": printer.sandbox_denials,
        }
        if goal_mode:
            payload["goal"] = _goal_json_summary(goal_view)
        print(json.dumps(payload, ensure_ascii=False))
    elif agent.error_message is not None:
        print(f"zenagent: {agent.error_message}", file=sys.stderr)
    elif not ok:
        # The reason behind the stop (a guard kill names the repeated batch)
        # rides along — the bare termination token is not self-explanatory.
        detail = agent.termination_detail
        suffix = f": {detail}" if detail else ""
        print(
            f"zenagent: run stopped early ({agent.termination}{suffix})",
            file=sys.stderr,
        )
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zenagent", description="A minimal coding agent (streaming, tool-using)."
    )
    parser.add_argument(
        "command",
        nargs="?",
        help="optional subcommand: doctor, sessions, mcp, usage, export, rpc, acp, bot",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"zenagent {__version__}",
        help="print the version and exit",
    )
    parser.add_argument(
        "-p",
        "--prompt",
        help="run one prompt headlessly and exit (pass '-' to read from stdin)",
    )
    parser.add_argument(
        "--goal",
        action="store_true",
        help="run headlessly as a multi-turn goal loop until verified or budgeted",
    )
    parser.add_argument(
        "--goal-check",
        metavar="CMD",
        default=None,
        help="shell command that verifies --goal completion",
    )
    parser.add_argument("session", nargs="?", help="session path for: export")
    # After "session": argparse fills optional positionals in definition
    # order, so export's path must not be stealable by the mcp slot.
    parser.add_argument(
        "mcp_server",
        nargs="?",
        help="server name for: mcp trust|enable|disable|scope <name>",
    )
    parser.add_argument(
        "mcp_extra",
        nargs="?",
        help="target layer (global|project) for: mcp scope <name> <layer>",
    )
    parser.add_argument(
        "--format", choices=("md", "html"), default="md", help="export format (default md)"
    )
    parser.add_argument(
        "--since", metavar="YYYY-MM-DD", help="usage: only newer sessions"
    )
    parser.add_argument(
        "--days", type=int, metavar="N", help="usage: aggregate last N days from ledger"
    )
    parser.add_argument(
        "-o", "--output", type=Path, help="export output path (default: next to the session)"
    )
    add_runtime_flags(parser)
    parser.add_argument(
        "--lang",
        choices=LANGUAGE_CHOICES,
        default=None,
        help="interface language: auto (system) | en | zh",
    )
    parser.add_argument("--json", action="store_true", help="emit a JSON result")
    parser.add_argument(
        "--image",
        action="append",
        dest="images",
        metavar="PATH",
        help="attach an image (repeatable; needs a vision-capable model)",
    )
    parser.add_argument(
        "--report",
        action="store_true",
        help="with doctor: print a redacted diagnostics report",
    )
    parser.add_argument(
        "--report-out",
        type=Path,
        help="with doctor --report: write the report to this file",
    )
    parser.add_argument(
        "--theme",
        metavar="NAME",
        help="colour theme: auto|dark|light (repl also accepts default|mono|solarized|<path.json>)",
    )
    parser.add_argument(
        "--no-tui",
        action="store_true",
        help="use the line-based REPL even in a terminal",
    )
    parser.add_argument(
        "--no-completion",
        action="store_true",
        help="disable slash-command and @path completion in the repl",
    )
    parser.add_argument(
        "--list-sessions",
        action="store_true",
        help="list this project's saved sessions and exit",
    )
    parser.add_argument(
        "--all-projects",
        action="store_true",
        help="with --list-sessions: include every project and legacy sessions",
    )
    return parser


def _tui_app_class():
    """Import the Textual app lazily so a missing extra is a clear error."""
    from zenagent.cli.tui.app import ZenAgentApp

    return ZenAgentApp


_CLI_EXTRAS_HINT = (
    "zenagent: the {frontend} needs the CLI extras ({missing} is missing).\n"
    "  in the repo:  uv sync --extra cli\n"
    '  from PyPI:    uv tool install --force "zenagent-py[cli]"'
)


def _missing_extra(*modules: str) -> str | None:
    """The first CLI-extra dependency that is not installed, if any.

    Checked before importing a frontend so a kernel-only install
    (``pip install zenagent-py``) gets a hint instead of a traceback.
    """
    import importlib.util

    for module in modules:
        if importlib.util.find_spec(module) is None:
            return module
    return None


def _missing_extras(frontend: str, missing: str) -> int:
    print(_CLI_EXTRAS_HINT.format(frontend=frontend, missing=missing), file=sys.stderr)
    return 2


def _install_crash_hook() -> None:
    """Best-effort crash-log excepthook; never blocks startup."""
    from zenagent.crash import install_excepthook

    install_excepthook()


def _launch_tui(args, mode: str, *, app=None) -> int:
    from dataclasses import replace

    missing = _missing_extra("textual", "rich")
    if missing:
        return _missing_extras("TUI", missing)

    base_profile = app.main_profile if app is not None else AgentProfile()
    options = RuntimeOptions(
        model_id=args.model,
        resume=args.resume,
        mcp_servers=args.mcp_servers,
        mcp_file=args.mcp_file,
        profile=replace(
            base_profile,
            mcp=base_profile.mcp and not args.no_mcp,
            skills=base_profile.skills and not args.no_skills,
            templates=base_profile.templates and not args.no_templates,
            context_files=base_profile.context_files and not args.no_context_files,
        ),
        coding_scaffolding=app.coding_scaffolding_default if app is not None else True,
        app=app,
        extension_paths=args.extension_paths or [],
        read_only=args.read_only,
        allow_dangerous=args.allow_dangerous,
        allow_outside=args.allow_outside or [],
        allow_destructive=args.allow_destructive,
        allow_protected=args.allow_protected,
        sandbox_mode=args.sandbox,
        mode=mode,
        retries=args.retries,
        thinking=args.thinking,
        memory=args.memory,
        trace=args.trace,
        metrics=args.metrics,
        auto_compact=not args.no_auto_compact,
    )

    async def run_tui_session() -> int:
        from zenagent.cli.tui import run as tui_run

        prepared = await prepare(
            options, assume_yes=args.yes, allow_missing_key=True
        )
        try:
            image_blocks = _read_images(prepared.runtime.agent.model, args.images)
            if image_blocks is None:
                return 1
            return await tui_run.run_tui_session(
                prepared,
                theme=args.theme,
                language=args.lang,
                images=image_blocks,
            )
        finally:
            await prepared.runtime.close()

    try:
        return asyncio.run(run_tui_session())
    except (RuntimeError, KeyError, ImportError) as exc:
        print(f"zenagent: cannot start the TUI: {exc}", file=sys.stderr)
        return 2


def _launch_repl(args, mode: str, *, app=None) -> int:
    missing = _missing_extra("rich", "prompt_toolkit")
    if missing:
        return _missing_extras("REPL", missing)

    from zenagent.cli.repl import repl

    try:
        return asyncio.run(
            repl(
                model_id=args.model,
                resume=args.resume,
                allow_dangerous=args.allow_dangerous,
                context_files=not args.no_context_files,
                completion=not args.no_completion,
                auto_compact=not args.no_auto_compact,
                trace=args.trace,
                mcp=not args.no_mcp,
                mcp_servers=args.mcp_servers,
                mcp_file=args.mcp_file,
                skills=not args.no_skills,
                memory=args.memory,
                extension_paths=args.extension_paths,
                read_only=args.read_only,
                assume_yes=args.yes,
                sandbox_mode=args.sandbox,
                allow_outside=args.allow_outside or [],
                allow_destructive=args.allow_destructive,
                allow_protected=args.allow_protected,
                mode=mode,
                theme=args.theme,
                lang=args.lang,
                templates=not args.no_templates,
                thinking=args.thinking,
                metrics=args.metrics,
                images=args.images,
                retries=args.retries,
                app=app,
            )
        )
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 1


def _dispatch_early_subcommand(raw: list[str], *, app=None) -> int | None:
    if not raw:
        return None
    head, rest = raw[0], raw[1:]
    if head == "acp":
        from zenagent.cli.acp.main import main as acp_main

        return acp_main(rest)
    if head == "rpc":
        from zenagent.cli.rpc import main as rpc_main

        return rpc_main(rest, app=app)
    if head == "sessions":
        from zenagent.cli.sessionscmd import main as sessions_main

        return sessions_main(rest)
    if head == "projects":
        from zenagent.cli.projectscmd import main as projects_main

        return projects_main(rest)
    if head == "prompts":
        from zenagent.cli.prompts_cmd import main as prompts_main

        return prompts_main(rest)
    if head == "daemon":
        from zenagent.cli.legacy_daemon import farewell

        return farewell()
    if head == "automations":
        from zenagent.cli.automationscmd import main as automations_main

        return automations_main(rest)
    if head == "bot":
        from zenagent.cli.bot_cmd import main as bot_main

        return bot_main(rest)
    if head == "ssh":
        from zenagent.cli.sshcmd import main as ssh_main

        return ssh_main(rest)
    if head == "evals":
        import importlib.util

        script = Path(__file__).resolve().parents[2] / "scripts" / "eval.py"
        spec = importlib.util.spec_from_file_location("zenagent_eval_script", script)
        if spec is None or spec.loader is None:
            print("zenagent: cannot load the eval runner", file=sys.stderr)
            return 2
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(spec.name, None)
            raise
        return module.main(rest)
    return None


def _resolve_cli_app(args, explicit_app):
    from zenagent import project
    from zenagent.app.runtime.app_spec import resolve_app_spec

    try:
        resolved = resolve_app_spec(explicit=explicit_app, cli_app=getattr(args, "app", None))
        if resolved is not None:
            project.configure_app_dirs(resolved.home_dir_name, resolved.project_dir_name)
    except (ValueError, LookupError, TypeError) as exc:
        print(f"zenagent: {exc}", file=sys.stderr)
        return None, 2
    return resolved, 0


def _safe_install_crash_hook() -> None:
    try:
        _install_crash_hook()
    except Exception:  # noqa: BLE001, S110 - crash reporting must never break startup
        pass


def _dispatch_mcp_cli(args: argparse.Namespace) -> int:
    if args.mcp_extra is not None:
        return run_mcp_command(args.session, args.mcp_server, args.mcp_extra)
    return run_mcp_command(args.session, args.mcp_server)


def main(argv: list[str] | None = None, *, app=None) -> int:
    _safe_install_crash_hook()
    early = _dispatch_early_subcommand(sys.argv[1:] if argv is None else list(argv), app=app)
    if early is not None:
        return early
    args = build_parser().parse_args(argv)
    resolved_app, err_code = _resolve_cli_app(args, app)
    if err_code:
        return err_code
    mode = resolve_mode(
        explicit=args.mode, assume_yes=args.yes, read_only=args.read_only
    )
    if args.cwd:
        target = Path(args.cwd).expanduser()
        if not target.is_dir():
            return _emit_headless_error(
                f"--cwd is not a directory: {target}",
                json_output=bool(args.prompt and args.json),
            )
        os.chdir(target.resolve())
    if args.command == "usage":
        return run_usage(args.since, args.json, days=args.days)
    if args.command == "export":
        return run_export(args.session, args.format, args.output)
    if args.command == "mcp":
        return _dispatch_mcp_cli(args)
    if args.command == "doctor":
        if args.report:
            from zenagent.cli.doctor import collect_report

            report = collect_report()
            if args.report_out:
                args.report_out.write_text(report, encoding="utf-8")
                print(f"zenagent: report written to {args.report_out}")
            else:
                print(report, end="")
            return 0
        return asyncio.run(run_doctor())
    if args.command is not None:
        print(f"zenagent: unknown command: {args.command} (try: doctor)", file=sys.stderr)
        return 1
    if args.list_sessions:
        if args.prompt:
            print(
                "zenagent: --list-sessions cannot be combined with -p/--prompt",
                file=sys.stderr,
            )
            return 1
        scope = "all" if args.all_projects else "project"
        infos = list_sessions(scope=scope)
        if not infos:
            print("no saved sessions")
            if scope == "project":
                print("hint: --all-projects lists every project")
            return 0
        for position, info in enumerate(infos, start=1):
            label = ""
            if scope == "all":
                label = f"[{info.project or 'legacy'}] "
            print(
                f"{position:2d}. {label}{info.title or '(empty)'} · "
                f"{info.messages} msgs · {info.path.name}"
            )
        return 0
    headless_requested = bool(args.prompt) or bool(args.goal)
    if not headless_requested:
        if args.json:
            print(
                "zenagent: --json is only meaningful with -p/--prompt",
                file=sys.stderr,
            )
            return 1
        if sys.stdout.isatty() and not args.no_tui:
            return _launch_tui(args, mode, app=resolved_app)
        return _launch_repl(args, mode, app=resolved_app)
    prompt_text, stdin_err = _resolve_headless_prompt(args.prompt)
    if stdin_err is not None:
        return _emit_headless_error(stdin_err, json_output=bool(args.json))
    if args.goal and not prompt_text and not args.resume:
        return _emit_headless_error(
            "--goal requires -p/--prompt or --resume",
            json_output=bool(args.json),
        )
    try:
        return asyncio.run(
            run_headless(
                prompt_text,
                model_id=args.model,
                assume_yes=args.yes,
                thinking=args.thinking,
                allow_dangerous=args.allow_dangerous,
                allow_outside=args.allow_outside or [],
                allow_destructive=args.allow_destructive,
                allow_protected=args.allow_protected,
                json_output=args.json,
                resume=args.resume,
                retries=args.retries,
                metrics=args.metrics,
                context_files=not args.no_context_files,
                auto_compact=not args.no_auto_compact,
                images=args.images,
                trace=args.trace,
                mcp=not args.no_mcp,
                mcp_servers=args.mcp_servers,
                mcp_file=args.mcp_file,
                skills=not args.no_skills,
                memory=args.memory,
                extension_paths=args.extension_paths,
                read_only=args.read_only,
                mode=mode,
                sandbox_mode=args.sandbox,
                lang=args.lang,
                goal_mode=bool(args.goal),
                goal_check=args.goal_check,
                app=resolved_app,
            )
        )
    except KeyboardInterrupt:
        print("\nzenagent: interrupted", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover - module entry point
    raise SystemExit(main())
