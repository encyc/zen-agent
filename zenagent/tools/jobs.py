"""Background jobs shared by the async bash tool and the wait tool.

A :class:`Job` is one command started through
:func:`zenagent.tools.shell.spawn_shell_process` in its own process group; a
:class:`JobManager` owns the live jobs of one event loop.

Design notes:

* no polling: every job has a completion ``asyncio.Event`` set exactly once by
  its monitor task, and :meth:`JobManager.wait` waits on that event with a
  timeout (plus the job's own deadline race);
* one monitor task per job owns the pipe, the deadline and the final status, so
  a timeout or a cancellation can never leave an orphan process or a reader
  task behind;
* status lifecycle: ``running`` → ``ok`` (exit 0) | ``failed`` (non-zero exit
  or spawn/pump error) | ``timed_out`` (the deadline killed the group);
* ``cleanup-on-wait``: once :meth:`JobManager.wait` hands back a *finished*
  job, it is removed from the manager. A still-running snapshot (wait timeout)
  keeps the job so the model can wait again.
"""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import itertools
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from zenagent.agent.background_result import (
    BackgroundResultItem,
    BackgroundResultSource,
    register_source,
)
from zenagent.tools.sandbox import SandboxError, SandboxPolicy
from zenagent.tools.shell import (
    DRAIN_TIMEOUT_S,
    READ_CHUNK,
    OutputBuffer,
    ShellError,
    command_env,
    kill_process_group,
    resolve_cwd,
    spawn_shell_process,
)

__all__ = [
    "DEFAULT_JOB_TIMEOUT_S",
    "MAX_JOB_TIMEOUT_S",
    "MIN_JOB_TIMEOUT_S",
    "Job",
    "JobManager",
    "JobStartError",
    "JobStatus",
    "UnknownJobError",
    "acquire_job_manager",
    "close_job_manager",
    "get_job_manager",
    "release_job_manager",
]

JobStatus = Literal["running", "ok", "failed", "timed_out"]

#: Default deadline for a background bash job.
DEFAULT_JOB_TIMEOUT_S = 600.0
#: Bounds the bash tool clamps a model-supplied background deadline to.
MIN_JOB_TIMEOUT_S = 1.0
MAX_JOB_TIMEOUT_S = 3600.0
#: Finished jobs kept without being waited; older ones are reaped first.
MAX_RETAINED_JOBS = 32


class JobStartError(RuntimeError):
    """A background job could not be started (bad cwd, spawn failure, ...)."""


class UnknownJobError(KeyError):
    """A wait named a job id the manager does not know."""

    def __init__(self, job_id: str, known: list[str]) -> None:
        super().__init__(job_id)
        self.job_id = job_id
        #: Ids still known to the manager, in start order.
        self.known = known

    def __str__(self) -> str:
        return f"unknown job id {self.job_id!r}"


@dataclass
class Job:
    """One background command and the state the wait tool reports."""

    id: str
    command: str
    status: JobStatus = "running"
    exit_code: int | None = None
    timeout_s: float = DEFAULT_JOB_TIMEOUT_S
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    timed_out: bool = False
    duration_ms: int | None = None
    error: str = ""
    #: True once this result reached the transcript — injected by the
    #: controller or collected by a wait. Guards against delivering the same
    #: output twice when a run is woken after a result already arrived.
    delivered: bool = False
    #: Spawn directory; scopes the sidebar's job view to one project.
    cwd: str = ""
    #: Owning run (``active_run``), so one session never collects another's
    #: result: the manager is process-wide, sessions are not.
    run_id: str = ""
    _buffer: OutputBuffer = field(default_factory=OutputBuffer, repr=False)
    _proc: asyncio.subprocess.Process | None = field(default=None, repr=False)
    _task: asyncio.Task | None = field(default=None, repr=False)
    _done: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    @property
    def output(self) -> str:
        """Bounded head+tail output captured so far (also while running)."""
        return self._buffer.text()

    @property
    def truncated(self) -> bool:
        return self._buffer.truncated

    @property
    def running(self) -> bool:
        return self.status == "running"


class JobManager:
    """Own the background jobs of one event loop."""

    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._counter = itertools.count(1)
        self._loop: asyncio.AbstractEventLoop | None = None
        #: Called once per finished job, so a host can wake an idle session
        #: whose background work nobody is waiting on.
        self._finish_hooks: list[Callable[[Job], None]] = []
        self._spawn_counts: dict[str, int] = {}

    # -- introspection ----------------------------------------------------

    def snapshot(self, job_id: str) -> Job | None:
        """The job with ``job_id`` (finished jobs survive until waited)."""
        return self._jobs.get(job_id)

    def list(self, owner_id: str | None = None) -> list[Job]:
        """Known jobs in start order, optionally scoped to one owning run."""
        jobs = list(self._jobs.values())
        if owner_id:
            jobs = [job for job in jobs if job.run_id == owner_id]
        return jobs

    def ids(self, owner_id: str | None = None) -> list[str]:
        """Known job ids in start order, optionally scoped to one owning run."""
        return [job.id for job in self.list(owner_id)]

    def add_finish_hook(self, hook: Callable[[Job], None]) -> Callable[[], None]:
        """Register a callback fired once per finished job; returns a remover."""
        self._finish_hooks.append(hook)

        def unsubscribe() -> None:
            if hook in self._finish_hooks:
                self._finish_hooks.remove(hook)

        return unsubscribe

    def _announce_finished(self, job: Job) -> None:
        """Tell every hook a job reached a terminal state; isolate failures."""
        for hook in list(self._finish_hooks):
            # A bad hook must not kill the job that just finished.
            with contextlib.suppress(Exception):
                hook(job)

    def undelivered(self, run_id: str | None = None) -> builtins.list[Job]:
        """Finished jobs whose output has not reached the transcript yet.

        Start order, so a run woken after a burst delivers the results in the
        order they were launched rather than the order they happened to exit.
        With ``run_id``, only that run's jobs (plus untagged ones) are
        returned: the manager is process-wide, so a second live session must
        not collect the first one's output.
        """
        return sorted(
            (
                job
                for job in self._jobs.values()
                if not job.running
                and not job.delivered
                and (run_id is None or job.run_id in (run_id, ""))
            ),
            key=lambda job: (job.started_at, job.id),
        )

    def mark_delivered(self, job_id: str) -> None:
        """Record that a result reached the transcript; unknown ids are ignored."""
        job = self._jobs.get(str(job_id))
        if job is not None:
            job.delivered = True

    def drain_undelivered(self, owner_id: str) -> builtins.list[BackgroundResultItem]:
        """Return and mark delivered all finished jobs for ``owner_id``."""
        items: builtins.list[BackgroundResultItem] = []
        for job in self.undelivered(owner_id):
            self.mark_delivered(job.id)
            items.append(
                BackgroundResultItem(
                    job_id=job.id,
                    status=job.status,
                    body=job.output,
                    exit_code=job.exit_code,
                    duration_ms=job.duration_ms,
                )
            )
        return items

    def spawn_count(self, owner_id: str) -> int:
        """Monotonic count of jobs spawned for ``owner_id``."""
        return self._spawn_counts.get(owner_id, 0)

    # -- lifecycle --------------------------------------------------------

    async def start(
        self,
        command: str,
        *,
        cwd: str | Path | None = None,
        timeout_s: float = DEFAULT_JOB_TIMEOUT_S,
        sandbox: SandboxPolicy | None = None,
    ) -> Job:
        """Start ``command`` in the background and return its ``Job``.

        The process is spawned (not merely scheduled) before returning, so a
        bad cwd or an unknown shell fails this call instead of a later wait.
        Raises :class:`ShellError`, :class:`SandboxError`, :class:`JobStartError`.
        """
        self._loop = asyncio.get_running_loop()
        target = resolve_cwd(cwd)
        if isinstance(target, str):
            raise JobStartError(target)
        from zenagent.agent.active_run import current_id

        job = Job(
            id=f"bg_{next(self._counter)}",
            command=command,
            timeout_s=timeout_s,
            cwd=str(target),
            run_id=current_id(),
        )
        try:
            proc = await spawn_shell_process(
                command, cwd=target, env=command_env(), sandbox=sandbox
            )
        except (ShellError, SandboxError):
            raise
        except OSError as exc:
            raise JobStartError(f"cannot start command: {exc}") from exc
        job._proc = proc
        self._jobs[job.id] = job
        self._spawn_counts[job.run_id] = self._spawn_counts.get(job.run_id, 0) + 1
        self._reap_retained()
        job._task = asyncio.create_task(self._monitor(job, proc, timeout_s))
        return job

    async def wait(
        self,
        job_id: str | None = None,
        timeout_s: float = 120.0,
        *,
        owner_id: str | None = None,
    ) -> Job | None:
        """Wait for ``job_id`` (or any job) and return its snapshot.

        Returns ``None`` when no job is known at all. A finished job is
        returned immediately and removed from the manager (cleanup-on-wait); a
        wait that times out returns the still-running job without killing it.
        Raises :class:`UnknownJobError` for an unknown explicit ``job_id``.
        A non-empty ``owner_id`` restricts selection (and the ids named in an
        unknown-job error) to jobs started by that run.
        """
        self._loop = asyncio.get_running_loop()
        job = self._select(job_id, owner_id=owner_id)
        if job is None:
            return None
        if not job.running:
            self._retire(job)
            return job
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(
                job._done.wait(), timeout=max(float(timeout_s), 0.0)
            )
        if not job.running:
            self._retire(job)
        return job

    async def kill(self, job_id: str) -> Job:
        """Cancel one job: kill its process group and mark it failed.

        Used by ``/jobs kill``; finished jobs are left alone (their result is
        what ``wait`` reports). Raises :class:`UnknownJobError` for a bad id.
        """
        job = self._jobs.get(job_id)
        if job is None:
            raise UnknownJobError(job_id, self.ids())
        if job.running:
            if job._task is not None:
                job._task.cancel()
            if job._proc is not None:
                import contextlib

                with contextlib.suppress(Exception):
                    await kill_process_group(job._proc)
            job.status = "failed"
            job.error = job.error or "killed by /jobs"
            job.finished_at = job.finished_at or time.time()
            job._done.set()
            self._announce_finished(job)
        return job

    async def close(self) -> None:
        """Cancel every job, kill its process group and drop it.

        Used on shutdown and by tests; idempotent. Jobs are killed first so a
        cancelled monitor cannot be stuck waiting on a live child.
        """
        jobs = list(self._jobs.values())
        self._jobs.clear()
        for job in jobs:
            if job._task is not None and not job._task.done():
                job._task.cancel()
        for job in jobs:
            if job._task is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await job._task
            if job._proc is not None and job._proc.returncode is None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await kill_process_group(job._proc)

    # -- internals --------------------------------------------------------

    def _select(
        self, job_id: str | None, *, owner_id: str | None = None
    ) -> Job | None:
        """Pick the job to wait for; None when the manager is empty."""
        jobs = self.list(owner_id)
        if job_id is not None:
            job = next((job for job in jobs if job.id == str(job_id)), None)
            if job is None:
                raise UnknownJobError(str(job_id), self.ids(owner_id))
            return job
        running = [job for job in jobs if job.running]
        if running:
            return min(running, key=lambda job: (job.started_at, job.id))
        finished = [job for job in jobs if not job.running]
        if finished:
            return max(
                finished, key=lambda job: (job.finished_at or 0.0, job.id)
            )
        return None

    def _retire(self, job: Job) -> None:
        """Drop a finished job (cleanup-on-wait)."""
        self._jobs.pop(job.id, None)

    def _reap_retained(self) -> None:
        """Bound memory: retire the oldest finished jobs beyond the cap.

        A model that starts background work and never waits must not leak one
        Job (plus its output buffer) per call for the process lifetime.
        """
        if len(self._jobs) <= MAX_RETAINED_JOBS:
            return
        finished = sorted(
            (job for job in self._jobs.values() if not job.running),
            key=lambda job: (job.finished_at or job.started_at, job.id),
        )
        excess = len(self._jobs) - MAX_RETAINED_JOBS
        for job in finished[:excess]:
            self._jobs.pop(job.id, None)

    def _abandon(self) -> None:
        """Drop every job without awaiting: used when the loop changed."""
        jobs = list(self._jobs.values())
        self._jobs.clear()
        for job in jobs:
            if job._task is not None and not job._task.done():
                job._task.cancel()
            if job._proc is not None and job._proc.returncode is None:
                with contextlib.suppress(OSError, ProcessLookupError):
                    job._proc.kill()

    async def _pump(self, job: Job, proc: asyncio.subprocess.Process) -> None:
        """Read the merged output pipe until EOF; never raises."""
        assert proc.stdout is not None
        while True:
            try:
                chunk = await proc.stdout.read(READ_CHUNK)
            except OSError:
                return
            if not chunk:
                return
            job._buffer.add(chunk)

    async def _monitor(
        self,
        job: Job,
        proc: asyncio.subprocess.Process,
        timeout_s: float,
    ) -> None:
        """Own one job from spawn to final status (the only waiter on it)."""
        read_task = asyncio.create_task(self._pump(job, proc))
        started = time.monotonic()
        try:
            await self._watch(job, proc, read_task, timeout_s, started)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a job must never die silently
            job.error = f"{type(exc).__name__}: {exc}"
        finally:
            await self._finish(job, proc, read_task, started)

    async def _watch(
        self,
        job: Job,
        proc: asyncio.subprocess.Process,
        read_task: asyncio.Task,
        timeout_s: float,
        started: float,
    ) -> None:
        """Race the output reader against the job's deadline."""
        done, _ = await asyncio.wait({read_task}, timeout=timeout_s)
        if not done:
            # The deadline fired. If the process happened to exit in the same
            # instant this is a normal completion, not a timeout.
            if proc.returncode is None:
                job.timed_out = True
                await kill_process_group(proc)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(read_task, timeout=DRAIN_TIMEOUT_S)
            return
        # stdout hit EOF: the process normally exited. Give it the remainder
        # of its budget to be reaped, then take the group down.
        if proc.returncode is None:
            remaining = max(
                timeout_s - (time.monotonic() - started), 0.0
            )
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(proc.wait(), timeout=remaining)
        if proc.returncode is None:
            job.timed_out = True
            await kill_process_group(proc)

    async def _finish(
        self,
        job: Job,
        proc: asyncio.subprocess.Process,
        read_task: asyncio.Task,
        started: float,
    ) -> None:
        """Cancel the reader, make sure the process is dead, publish status."""
        try:
            if not read_task.done():
                read_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await read_task
        finally:
            try:
                if proc.returncode is None:
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await kill_process_group(proc)
            finally:
                job.exit_code = proc.returncode
                if job.running:
                    if job.timed_out:
                        job.status = "timed_out"
                    elif job.error or job.exit_code != 0:
                        job.status = "failed"
                    else:
                        job.status = "ok"
                job.finished_at = time.time()
                job.duration_ms = round(
                    (time.monotonic() - started) * 1000
                )
                job._done.set()
                self._announce_finished(job)


_manager: JobManager | None = None
_refs = 0


def acquire_job_manager() -> JobManager:
    """Acquire the shared manager for one Runtime (paired with release)."""
    global _refs
    manager = get_job_manager()
    _refs += 1
    return manager


async def release_job_manager() -> None:
    """Release one Runtime's claim; the last release closes the manager."""
    global _manager, _refs
    if _refs > 0:
        _refs -= 1
    if _refs > 0 or _manager is None:
        return
    manager, _manager = _manager, None
    await manager.close()


def get_job_manager() -> JobManager:
    """Process-wide job manager bound to the current event loop.

    A new manager is created when there is none or when the running loop
    changed: jobs belong to the loop that spawned them, and a closed test/app
    loop must not leak tasks into the next one. The old manager's jobs are
    abandoned (tasks cancelled, processes killed best-effort), never awaited.
    """
    global _manager
    loop = asyncio.get_running_loop()
    if _manager is None or _manager._loop is not loop:
        if _manager is not None:
            _manager._abandon()
        _manager = JobManager()
        _manager._loop = loop
    return _manager


async def close_job_manager() -> None:
    """Force-close and forget the process-wide manager (hard shutdown)."""
    global _manager, _refs
    _refs = 0
    manager, _manager = _manager, None
    if manager is not None:
        await manager.close()


def _current_job_manager() -> BackgroundResultSource | None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return None
    return get_job_manager()


register_source("jobs", _current_job_manager)
