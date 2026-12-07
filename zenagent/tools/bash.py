"""The bash tool: run a shell command, stream its output, never hang the agent.

Behaviour decisions (all from the plan):

* stdout and stderr are merged — the model wants one narrative, not two.
* output larger than :data:`MAX_OUTPUT_BYTES` keeps the head *and* the tail
  with a marker in between; the middle is what you can afford to lose.
* a non-zero exit code is **not** an error result: command failure is normal
  information, so it is reported in the content (``is_error`` stays False).
* a timeout or a user abort kills the whole process *group* (child processes
  included) and returns whatever output had arrived.
* while the command runs, partial output is pushed through ``on_update``
  (throttled by size and time) so the UI can show progress.
* ``async: true`` starts the command as a background job (:mod:`zenagent.tools.
  jobs`) and returns immediately with its id; the wait tool collects the
  result. Background jobs use the same shell, environment, cwd and output cap.

The shell itself is resolved by :mod:`zenagent.tools.shell`, so foreground and
background commands spawn through exactly the same ``(executable, argv)`` path.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Iterable
from pathlib import Path

from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.events import AbortToken
from zenagent.prompts import tool_description
from zenagent.tools._result import text_result
from zenagent.tools.jobs import (
    DEFAULT_JOB_TIMEOUT_S,
    MAX_JOB_TIMEOUT_S,
    MIN_JOB_TIMEOUT_S,
    JobStartError,
    get_job_manager,
)
from zenagent.tools.sandbox import (
    SandboxError,
    SandboxPolicy,
    SandboxSetting,
    is_sandbox_denial,
    resolve_active_policy,
)
from zenagent.tools.shell import (
    DRAIN_TIMEOUT_S,
    MAX_OUTPUT_BYTES,
    NON_INTERACTIVE_ENV,
    READ_CHUNK,
    OutputBuffer,
    ShellError,
    command_env,
    decode_output,
    kill_process_group,
    resolve_cwd,
    spawn_shell_process,
)
from zenagent.types import TextContent

__all__ = ["BASH", "MAX_OUTPUT_BYTES", "NON_INTERACTIVE_ENV"]

#: Minimum accumulated bytes between two progress updates.
_UPDATE_BYTES = 4096
#: Minimum seconds between two progress updates.
_UPDATE_INTERVAL_S = 0.5


async def _background(
    command: str,
    args: dict,
    cwd: Path,
    *,
    sandbox: SandboxPolicy | None = None,
) -> ToolResultAgent:
    """Start ``command`` as a background job and report its id immediately."""
    raw_timeout = args.get("timeout_s")
    try:
        timeout_s = DEFAULT_JOB_TIMEOUT_S if raw_timeout is None else float(raw_timeout)
    except (TypeError, ValueError):
        return text_result(
            f"timeout_s must be a number (got {raw_timeout!r})", is_error=True
        )
    timeout_s = min(max(timeout_s, MIN_JOB_TIMEOUT_S), MAX_JOB_TIMEOUT_S)
    try:
        job = await get_job_manager().start(
            command, cwd=cwd, timeout_s=timeout_s, sandbox=sandbox
        )
    except SandboxError as exc:
        return text_result(str(exc), is_error=True, error_kind="sandbox_error")
    except (ShellError, JobStartError) as exc:
        return text_result(str(exc), is_error=True)
    return text_result(
        f"started background job {job.id} (running): {command}",
        job_id=job.id,
        status="running",
        **{"async": True},
    )


async def _bash(
    tool_call_id: str,
    args: dict,
    abort: AbortToken | None,
    on_update=None,
    *,
    max_output_bytes: int = MAX_OUTPUT_BYTES,
    base_cwd: Path | None = None,
    sandbox_mode: SandboxSetting | None = None,
    extra_writable: Iterable[Path] = (),
) -> ToolResultAgent:
    command = args["command"]
    is_async = args.get("async", False)
    if is_async is None:
        is_async = False
    if not isinstance(is_async, bool):
        return text_result("async must be a boolean", is_error=True)
    cwd = resolve_cwd(args.get("cwd"), base_cwd)
    if isinstance(cwd, str):
        return text_result(cwd, is_error=True)
    # Anchor the sandbox workspace to ``base_cwd`` (or the process cwd when
    # ``base_cwd`` is unset) so model-supplied ``args["cwd"]`` can never widen
    # the writable roots.
    sandbox_root = base_cwd if base_cwd is not None else Path.cwd()
    try:
        policy = resolve_active_policy(
            sandbox_root,
            setting=sandbox_mode,
            extra_writable=extra_writable,
        )
    except SandboxError as exc:
        return text_result(str(exc), is_error=True, error_kind="sandbox_error")
    if is_async:
        return await _background(command, args, cwd, sandbox=policy)
    timeout_s = float(args.get("timeout_s") or 120.0)
    started = time.monotonic()

    try:
        proc = await spawn_shell_process(
            command, cwd=cwd, env=command_env(), sandbox=policy
        )
    except SandboxError as exc:
        return text_result(str(exc), is_error=True, error_kind="sandbox_error")
    except ShellError as exc:
        return text_result(str(exc), is_error=True)
    except OSError as exc:
        return text_result(f"cannot start command: {exc}", is_error=True)

    assert proc.stdout is not None
    buffer = OutputBuffer(max_output_bytes)
    last_update_at = 0.0
    last_update_bytes = 0

    def emit_progress(force: bool = False) -> None:
        nonlocal last_update_at, last_update_bytes
        if on_update is None:
            return
        now = time.monotonic()
        grew = buffer.total - last_update_bytes
        if (
            not force
            and grew < _UPDATE_BYTES
            and now - last_update_at < _UPDATE_INTERVAL_S
        ):
            return
        last_update_at, last_update_bytes = now, buffer.total
        on_update(
            ToolResultAgent(
                content=[
                    TextContent(
                        text=decode_output(bytes(buffer.head) + bytes(buffer.tail))
                    )
                ],
                details={"streaming": True, "bytes": buffer.total},
            )
        )

    async def pump() -> None:
        while True:
            chunk = await proc.stdout.read(READ_CHUNK)
            if not chunk:
                return
            buffer.add(chunk)
            emit_progress()

    read_task = asyncio.create_task(pump())
    abort_task = asyncio.create_task(abort.wait()) if abort is not None else None
    waiters = {read_task} | ({abort_task} if abort_task is not None else set())

    timed_out = aborted = False
    try:
        done, _ = await asyncio.wait(
            waiters, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED
        )
        if not done:
            timed_out = True
            await kill_process_group(proc)
        elif abort_task is not None and abort_task in done and not read_task.done():
            aborted = True
            await kill_process_group(proc)
        # Drain whatever the process managed to write.
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(read_task, timeout=DRAIN_TIMEOUT_S)
    finally:
        if abort_task is not None:
            abort_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await abort_task
        if not read_task.done():
            read_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await read_task
        if proc.returncode is None:
            await kill_process_group(proc)

    emit_progress(force=True)
    duration_ms = round((time.monotonic() - started) * 1000)
    exit_code = proc.returncode
    body = buffer.text()

    sandbox_denied = (
        policy.mode != "off"
        and not timed_out
        and not aborted
        and is_sandbox_denial(exit_code, body)
    )
    notes: list[str] = []
    if timed_out:
        notes.append(f"timed out after {timeout_s:g}s; process group killed")
    if aborted:
        notes.append("aborted; process group killed")
    if sandbox_denied:
        notes.append(f"sandbox ({policy.mode}) blocked this operation")
    header = f"exit code: {exit_code}"
    text = header + ("\n" + body if body else "")
    if notes:
        text += "\n[" + "; ".join(notes) + "]"

    extra_details: dict[str, object] = {}
    if policy.mode != "off":
        extra_details["sandbox_mode"] = policy.mode
        if sandbox_denied:
            extra_details["sandbox_denied"] = True

    return text_result(
        text,
        error_kind="sandbox_denied" if sandbox_denied else "",
        exit_code=exit_code,
        timed_out=timed_out,
        aborted=aborted,
        truncated=buffer.truncated,
        duration_ms=duration_ms,
        cwd=str(cwd),
        **extra_details,
    )


def build_bash_tool(
    max_output_bytes: int | None = None,
    *,
    cwd: Path | None = None,
    sandbox_mode: SandboxSetting | None = None,
    extra_writable: Iterable[Path] = (),
) -> AgentTool:
    """The ``bash`` tool with its own output budget and default directory.

    The budget comes from ``[limits.tools].shell_max_output_bytes``, so the
    tool is built per Runtime; ``BASH`` stays the default instance every
    existing caller (and test) uses.
    """
    budget = MAX_OUTPUT_BYTES if max_output_bytes is None else max_output_bytes
    extra_roots = tuple(extra_writable)

    async def execute(
        tool_call_id: str, args: dict, abort: AbortToken | None, on_update=None
    ) -> ToolResultAgent:
        return await _bash(
            tool_call_id,
            args,
            abort,
            on_update,
            max_output_bytes=budget,
            base_cwd=cwd,
            sandbox_mode=sandbox_mode,
            extra_writable=extra_roots,
        )

    return AgentTool(
        name="bash",
        description=tool_description("bash"),
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to run."},
                "timeout_s": {
                    "type": "number",
                    "description": (
                        "Kill the command after this many seconds (default 120; "
                        "background jobs default to 600, clamped to 1-3600)."
                    ),
                },
                "cwd": {
                    "type": "string",
                    "description": (
                        "Directory to run in (absolute, or relative to the current "
                        "working directory; default: the agent's cwd)."
                    ),
                },
                "async": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Start the command in the background and return a job id "
                        "immediately; use the wait tool to collect its output."
                    ),
                },
            },
            "required": ["command"],
        },
        execute=execute,
        approval="exec",
    )


#: The default instance: 30 KB of output, the value ``[limits]`` starts from.
BASH = build_bash_tool()
