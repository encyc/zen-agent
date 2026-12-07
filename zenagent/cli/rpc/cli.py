"""The ``zen rpc`` command line: argparse (shared flags) and the stdio pump."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
import threading
from pathlib import Path

#: The terminal reader is a thread, so every wire frame shares this lock:
#: interleaved half-lines would corrupt the JSONL stream.
_stdout_lock = threading.Lock()


async def _stdin_line() -> str | None:
    line = await asyncio.to_thread(sys.stdin.readline)
    return None if line == "" else line


def _stdout_line(text: str) -> None:
    with _stdout_lock:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()


async def _run(args) -> int:
    from zenagent.app.agent_profile import AgentProfile
    from zenagent.app.bootstrap import prepare
    from zenagent.app.modes import resolve_mode
    from zenagent.app.runtime import RuntimeOptions
    from zenagent.cli.rpc.host import RpcHost, note_missing_key
    from zenagent.cli.rpc.slot import RuntimeSlot

    # Resolve the mode exactly like the other frontends: an explicit --mode
    # wins, then --read-only (plan), then --yes (auto). Passing the raw
    # ``args.mode`` (None when the flag is omitted) into the gate used to
    # raise "unknown mode: None" for every documented ``zen rpc`` invocation.
    mode = resolve_mode(
        explicit=args.mode, assume_yes=args.yes, read_only=args.read_only
    )
    options = RuntimeOptions(
        root=Path.cwd(),
        model_id=args.model,
        thinking=args.thinking,
        resume=args.resume,
        mcp_file=Path(args.mcp_file) if args.mcp_file else None,
        mcp_servers=args.mcp_servers,
        profile=AgentProfile(
            mcp=not args.no_mcp,
            skills=not args.no_skills,
            templates=not args.no_templates,
            context_files=not args.no_context_files,
        ),
        extension_paths=args.extension_paths or [],
        auto_compact=not args.no_auto_compact,
        read_only=args.read_only,
        allow_dangerous=args.allow_dangerous,
        allow_outside=args.allow_outside or [],
        allow_destructive=args.allow_destructive,
        allow_protected=args.allow_protected,
        sandbox_mode=args.sandbox,
        mode=mode,
        retries=args.retries,
        trace=args.trace,
        metrics=args.metrics,
        memory=args.memory,
        builtin_browser=bool(getattr(args, "builtin_browser", False)),
    )
    try:
        prepared = await prepare(
            options, assume_yes=args.yes, allow_missing_key=True
        )
    except KeyError as exc:
        print(f"zenagent: unknown model: {exc}", file=sys.stderr)
        return 2
    except (RuntimeError, LookupError) as exc:
        print(f"zenagent: {exc}", file=sys.stderr)
        return 2
    note_missing_key(prepared, options.model_id)
    for warning in prepared.runtime.warnings:
        print(f"zenagent: {warning}", file=sys.stderr)

    initial = RuntimeSlot.adopt(prepared, write_line=_stdout_line)
    host = RpcHost(
        initial=initial,
        options=options,
        read_line=_stdin_line,
        write_line=_stdout_line,
        assume_yes=args.yes,
        warn=lambda text: print(f"zenagent: {text}", file=sys.stderr),
    )
    watcher = None
    try:
        from zenagent.cli.rpc.automations import attach, detach
        from zenagent.cli.rpc.power_watch import PowerWatcher

        # The scheduler lives in THIS process on purpose (spec §7.4): when the
        # app closes, its schedules stop with it. ``attach`` takes the
        # machine-level lock, so a second `zen rpc` stays read-only.
        await attach(host, enabled=bool(getattr(args, "automations", False)))
        watcher = PowerWatcher(host)
        watch_task = asyncio.create_task(watcher.run())
        try:
            return await host.run()
        finally:
            watcher.cancel()
            watch_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watch_task
            await detach()
    finally:
        await host.close()


def _ensure_utf8_stdio() -> None:
    """Force UTF-8 on stdio streams so Windows cp936/cp1252 never breaks JSONL."""
    for stream, err_mode in (
        (sys.stdin, "strict"),
        (sys.stdout, "strict"),
        (sys.stderr, "replace"),
    ):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(OSError, ValueError):
                reconfigure(encoding="utf-8", errors=err_mode)


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdio()
    from zenagent.cli.flags import add_runtime_flags

    parser = argparse.ArgumentParser(
        prog="zenagent rpc", description=__doc__.splitlines()[0]
    )
    add_runtime_flags(parser)
    parser.add_argument(
        "--automations",
        action="store_true",
        help="run the automation scheduler in this process (off: this host "
        "still reads and edits task definitions, but never fires them)",
    )
    parser.add_argument(
        "--builtin-browser",
        action="store_true",
        help="claim a default Playwright MCP server and mirror its headless "
        "Chrome in the desktop right panel",
    )
    args = parser.parse_args(argv)
    if args.cwd:
        import os

        target = Path(args.cwd).expanduser()
        if not target.is_dir():
            print(f"zenagent: --cwd is not a directory: {target}", file=sys.stderr)
            return 1
        os.chdir(target.resolve())
    try:
        return asyncio.run(_run(args))
    except KeyboardInterrupt:
        return 130
    except ValueError as exc:
        # A bad programmatic value (e.g. an invalid mode supplied by an
        # embedder rather than through argparse choices) must be a clean
        # stderr line + exit 2, not a traceback.
        print(f"zenagent: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

