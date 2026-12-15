"""The ``/jobs`` command body: background bash jobs.

Lives beside ``zenagent/app/commands/registry.py`` instead of inside it — that module is
at its architecture budget, and the note on its allowlist entry already called
for splitting the job subcommands out.
"""

from __future__ import annotations

from zenagent.i18n import t
from zenagent.tools.jobs import UnknownJobError, get_job_manager

__all__ = ["run_jobs_command"]


async def run_jobs_command(argument: str) -> str:
    """List background bash jobs, or ``kill <id>`` one of them."""
    raw = argument.strip()
    jobs = get_job_manager()

    if raw.startswith("kill"):
        target = raw[len("kill") :].strip()
        if not target:
            return t("cmdmsg.jobs_usage")
        try:
            job = await jobs.kill(target)
        except UnknownJobError as exc:
            return str(exc)
        return t("cmdmsg.job_killed", id=job.id)

    rows = [
        t("cmdmsg.jobs_row", id=job.id, status=job.status, command=job.command[:70])
        for job in jobs.list()
    ]
    if not rows:
        return t("cmdmsg.no_jobs")
    return "\n".join(rows)
