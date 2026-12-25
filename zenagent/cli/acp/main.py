"""``zen acp``: an Agent Client Protocol server over stdio.

stdout is the JSON-RPC transport; every other writer (bootstrap warnings,
extension prints, tracebacks) is redirected to stderr before the first frame.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import replace
from pathlib import Path

from zenagent.acp.connection import Connection
from zenagent.app.modes import resolve_mode
from zenagent.app.runtime.agent_profile import AgentProfile
from zenagent.app.runtime.bootstrap import prepare
from zenagent.app.runtime.core import RuntimeOptions
from zenagent.cli.acp.agent import AcpAgent
from zenagent.cli.flags import add_runtime_flags


def _options(args: argparse.Namespace) -> RuntimeOptions:
    mode = resolve_mode(
        explicit=args.mode, assume_yes=args.yes, read_only=args.read_only
    )
    return RuntimeOptions(
        model_id=args.model,
        thinking=args.thinking,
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
    )


async def _run(args: argparse.Namespace, protocol_out) -> int:
    base = _options(args)

    async def factory(cwd: Path, resume: Path | None = None):
        prepared = await prepare(
            replace(base, root=cwd, resume=resume),
            assume_yes=args.yes,
            allow_missing_key=True,
            background_wakeup=False,
        )
        for warning in prepared.runtime.warnings:
            print(f"zenagent: {warning}", file=sys.stderr)
        return prepared

    async def read_line() -> str | None:
        line = await asyncio.to_thread(sys.stdin.readline)
        return None if line == "" else line

    def write_line(line: str) -> None:
        try:
            protocol_out.write(line + "\n")
            protocol_out.flush()
        except OSError:
            # The editor closed the pipe; shutdown still has to finish.
            pass

    connection = Connection(
        read_line,
        write_line,
        on_request=lambda method, params: agent.handle_request(method, params),
        on_notification=lambda method, params: agent.handle_notification(
            method, params
        ),
    )
    agent = AcpAgent(connection, factory)
    try:
        await connection.run()
    finally:
        # Reject pending agent→client requests first (a permission dialog on a
        # dead pipe returns deny), then stop the runtimes that were waiting on
        # them.
        await connection.close()
        await agent.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="zenagent acp",
        description="Agent Client Protocol v1 server over stdio (for Zed).",
    )
    add_runtime_flags(parser)
    args = parser.parse_args(argv)
    if args.resume:
        print(
            "zenagent acp: ignoring CLI --resume; ACP clients resume sessions "
            "via session/load or session/resume",
            file=sys.stderr,
        )
    if args.cwd:
        target = Path(args.cwd).expanduser()
        if not target.is_dir():
            print(f"zenagent: --cwd is not a directory: {target}", file=sys.stderr)
            return 1
        import os

        os.chdir(target.resolve())

    protocol_out = sys.stdout
    sys.stdout = sys.stderr
    if sys.stdin.isatty():
        print(
            "zenagent acp: ACP server speaking JSON-RPC over stdio.\n"
            "This command is spawned by an ACP client (e.g. Zed's agent_servers); "
            "it is not meant to be run directly.",
            file=sys.stderr,
        )
    try:
        return asyncio.run(_run(args, protocol_out))
    except KeyboardInterrupt:
        return 130
    finally:
        sys.stdout = protocol_out


if __name__ == "__main__":
    raise SystemExit(main())
