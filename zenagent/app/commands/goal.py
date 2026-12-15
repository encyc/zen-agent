"""The `/goal` command body.

``commands/registry.py`` keeps the registry wrapper; parsing, status formatting and
lifecycle dispatch live here so the command table stays a table.
"""

from __future__ import annotations

from collections.abc import Callable

from zenagent.app.goal.state import GoalController, parse_goal_args
from zenagent.app.views import GoalView
from zenagent.i18n import t

__all__ = ["run_goal_command"]


def run_goal_command(
    argument: str,
    controller: GoalController,
    *,
    start_goal: Callable[..., str],
    resume_goal: Callable[[], None],
) -> str:
    try:
        args = parse_goal_args(argument)
    except ValueError as exc:
        return t("cmdmsg.goal_usage", error=exc)

    if args.action == "status":
        return _goal_status(controller.snapshot())
    if args.action == "pause":
        state = controller.pause()
        if state is None:
            return t("cmdmsg.goal_no_active")
        return t("cmdmsg.goal_paused")
    if args.action == "resume":
        state = controller.resume()
        if state is None:
            return t("cmdmsg.goal_no_resume")
        resume_goal()
        return t("cmdmsg.goal_resumed")
    if args.action == "clear":
        controller.clear()
        return t("cmdmsg.goal_cleared")

    assert args.objective is not None
    return start_goal(
        args.objective, check=args.check
    )


def _goal_status(view: GoalView | None) -> str:
    if view is None:
        return t("cmdmsg.goal_none")
    turns = (
        f"{view.turns_used}/{view.max_turns}" if view.max_turns > 0 else view.turns_used
    )
    tokens = (
        f"{view.tokens_used}/{view.max_tokens}"
        if view.max_tokens > 0
        else view.tokens_used
    )
    wall = (
        f"{int(view.wall_seconds)}/{int(view.max_wall_seconds)}"
        if view.max_wall_seconds > 0
        else int(view.wall_seconds)
    )
    return t(
        "cmdmsg.goal_status",
        objective=view.objective,
        status=view.status,
        check=view.check or "-",
        turns=turns,
        tokens=tokens,
        wall=wall,
        last=f"{view.last_verdict or 'none'} — {view.last_reason or 'no verdict yet'}",
    )
