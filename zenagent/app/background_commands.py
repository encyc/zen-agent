"""The ``/jobs`` command body: background bash jobs *and* subagent tasks.

Lives beside ``zenagent/app/commands.py`` instead of inside it — that module is
at its architecture budget, and the note on its allowlist entry already called
for splitting the job subcommands out.

One command for both families because they are one concept to the user: work
that keeps running after the turn that started it. The ids say which family a
row belongs to — ``bg_N`` is a bash job (killed by process group), ``task_N`` is
a background subagent (killed cooperatively, then hard). ``/jobs kill`` takes
either; before this, a runaway child had no user-facing stop at all.
"""

from __future__ import annotations

from zenagent.agent.task_registry import UnknownTaskError, get_task_manager
from zenagent.i18n import t
from zenagent.tools.jobs import UnknownJobError, get_job_manager

__all__ = ["run_jobs_command"]


async def run_jobs_command(argument: str) -> str:
    """List what is still running, or ``kill <id>`` one of them."""
    raw = argument.strip()
    jobs = get_job_manager()
    tasks = get_task_manager()

    if raw.startswith("kill"):
        target = raw[len("kill") :].strip()
        if not target:
            return t("cmdmsg.jobs_usage")
        if target.startswith("task_"):
            try:
                run = await tasks.kill(target)
            except UnknownTaskError as exc:
                return str(exc)
            return t("cmdmsg.job_killed", id=run.task_id)
        try:
            job = await jobs.kill(target)
        except UnknownJobError as exc:
            return str(exc)
        return t("cmdmsg.job_killed", id=job.id)

    rows = [
        t("cmdmsg.jobs_row", id=job.id, status=job.status, command=job.command[:70])
        for job in jobs.list()
    ]
    # Only *running* tasks: a finished child's envelope is the parent agent's
    # to collect, and retention keeps up to 32 of them — listing those would
    # bury the one line the user came for.
    rows += [
        t("cmdmsg.jobs_row", id=run.task_id, status=run.status, command=run.name)
        for run in tasks.list()
        if run.status == "running"
    ]
    if not rows:
        return t("cmdmsg.no_jobs")
    return "\n".join(rows)
